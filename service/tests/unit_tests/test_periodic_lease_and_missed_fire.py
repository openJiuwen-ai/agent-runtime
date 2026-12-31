# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""周期任务的租约与开火判据回归（2026-11 现网事故）。

事故形态（公用高延迟 Redis + 无 Lua 模式）：
- 执行锁 TTL 恒等于调度间隔 → 1s 间隔任务拿 1s 租约、0.33s 续一次，一次续期
  往返超过 1s 即失锁，正在跑的那一拍被 abort（日志：renew_not_owner +
  on_tick aborted，而该拍本身允许跑 370s）；
- 醒来后那次 Redis ``TIME`` 对表的往返耗时被算进「睡过头」判据 → RTT 超过
  集合窗口（80ms）时 1Hz 任务每拍必被判 missed fire 整拍丢弃。
"""
import asyncio
import logging

import fakeredis.aioredis
import pytest

from openjiuwen_runtime.service.context.periodic.coordinator import single_leader
from openjiuwen_runtime.service.context.periodic.coordinator.single_leader import (
    SingleLeaderCoordinator,
)
from openjiuwen_runtime.service.context.periodic.factory import (
    _LOCK_TTL_FLOOR_SEC,
    create_single_leader_job,
)
from openjiuwen_runtime.service.context.periodic.lock import (
    TickLock,
    _MAX_HOLD_SLACK_SEC,
    _RELEASE_DELETE_WAIT_SEC,
    _STOP_RENEW_WAIT_SEC,
    max_hold_from_tick_timeout,
)
from openjiuwen_runtime.service.context.periodic.runner import JobRunner
from openjiuwen_runtime.service.context.periodic.schedule.interval import (
    IntervalSchedule,
)


class _Ctx:
    """SystemContext 的最小替身（factory 只用 require_redis / instance_id）。"""

    def __init__(self, redis):
        self._redis = redis
        self.instance_id = "inst-1"

    def require_redis(self):
        return self._redis


@pytest.mark.unit
async def test_lock_busy_warnings_are_limited_per_coordinator(monkeypatch, caplog):
    redis = fakeredis.aioredis.FakeRedis()
    key = "lock:busy"
    first, second = [
        SingleLeaderCoordinator(redis, lock_key=key, instance_id=iid, gather_window_sec=0)
        for iid in ("first", "second")
    ]
    elapsed = 0.0
    monkeypatch.setattr(single_leader, "monotonic", lambda: elapsed)
    caplog.set_level(logging.DEBUG, logger=single_leader.logger.name)
    await redis.set(key, "other-holder")

    assert await first.try_claim(now=1, instance_id="first") is None
    elapsed = 59.9
    assert await first.try_claim(now=2, instance_id="first") is None
    assert await second.try_claim(now=3, instance_id="second") is None

    await redis.delete(key)
    token = await first.try_claim(now=4, instance_id="first")
    assert token is not None
    await first.release(token)
    await redis.set(key, "other-holder")
    assert await first.try_claim(now=5, instance_id="first") is None
    elapsed = 60.0
    assert await first.try_claim(now=6, instance_id="first") is None

    busy = [record for record in caplog.records if "elected but lock busy" in record.getMessage()]
    assert [record.levelno for record in busy] == [
        logging.WARNING, logging.DEBUG, logging.WARNING, logging.DEBUG, logging.WARNING,
    ]


def _runner(interval: int = 1) -> JobRunner:
    redis = fakeredis.aioredis.FakeRedis()

    async def _noop() -> None:
        return None

    return JobRunner(
        name="j",
        schedule=IntervalSchedule(interval),
        coordinator=object(),      # _missed_fire 不碰协调器
        on_tick=_noop,
        instance_id="inst-1",
        redis=redis,
    )


# ---------------------------------------------------------------- 租约下限


@pytest.mark.unit
def test_lock_ttl_floors_above_schedule_interval():
    """1s 间隔任务不再拿 1s 租约（续期赶不上过期 → 跑着的一拍被 abort）。"""
    job = create_single_leader_job(
        _Ctx(fakeredis.aioredis.FakeRedis()),
        name="j1",
        on_tick=lambda: asyncio.sleep(0),
        interval_sec=1,
        tick_timeout_sec=370,
    )
    assert job._coordinator._lock._lock_ttl_sec == _LOCK_TTL_FLOOR_SEC
    # 续期节拍仍是 TTL/3，于是从 0.33s 放宽到 3.3s——够盖住无 Lua 的多往返 CAS
    assert job._coordinator._lock._renew_interval_sec == pytest.approx(
        _LOCK_TTL_FLOOR_SEC / 3.0)


@pytest.mark.unit
def test_lock_ttl_follows_long_interval_and_explicit_override():
    """间隔大于下限时仍跟间隔；显式入参优先（调用方比框架更懂自己的拍长）。"""
    ctx = _Ctx(fakeredis.aioredis.FakeRedis())
    long_job = create_single_leader_job(
        ctx, name="j2", on_tick=lambda: asyncio.sleep(0), interval_sec=30)
    assert long_job._coordinator._lock._lock_ttl_sec == 30
    pinned = create_single_leader_job(
        ctx, name="j3", on_tick=lambda: asyncio.sleep(0),
        interval_sec=1, lock_ttl_sec=380)
    assert pinned._coordinator._lock._lock_ttl_sec == 380


# ---------------------------------------------------------------- 续期韧性


@pytest.mark.unit
async def test_renew_retries_once_before_declaring_lock_lost():
    """单次续期抖动不判失锁（重试一次成功 → 本拍继续）。"""
    redis = fakeredis.aioredis.FakeRedis()
    lock = TickLock(redis, lock_key="k", lock_ttl_sec=2,
                    token_prefix="j", instance_id="inst-1",
                    renew_interval_sec=0.01)
    token = await lock.try_acquire()
    assert token is not None

    calls = {"n": 0}
    real = lock.renew_once

    async def flaky(tok: str) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("redis hiccup")
        return await real(tok)

    lock.renew_once = flaky          # type: ignore[assignment]
    lock.start_renew(token)
    await asyncio.sleep(0.08)
    assert calls["n"] >= 2
    assert not lock.lost              # 抖动后重试成功 → 仍持有
    lock.stop_renew()


@pytest.mark.unit
async def test_renew_marks_lost_after_consecutive_failures():
    """连续失败仍判失锁（续期挂了不能让业务以为还握着锁）。"""
    redis = fakeredis.aioredis.FakeRedis()
    lock = TickLock(redis, lock_key="k", lock_ttl_sec=2,
                    token_prefix="j", instance_id="inst-1",
                    renew_interval_sec=0.01)
    token = await lock.try_acquire()

    async def always_fail(tok: str) -> bool:
        raise ConnectionError("redis down")

    lock.renew_once = always_fail     # type: ignore[assignment]
    lock.start_renew(token)
    await asyncio.wait_for(lock.lost_event.wait(), timeout=2)
    assert lock.lost


@pytest.mark.unit
def test_max_hold_derived_from_tick_timeout():
    """续期硬上限 = tick_timeout + slack；无 tick 上限则不设硬上限。"""
    assert max_hold_from_tick_timeout(None) is None
    assert max_hold_from_tick_timeout(30) == pytest.approx(30 + _MAX_HOLD_SLACK_SEC)
    # 与 factory 相同的装配路径：max_hold 经 Coordinator 注入 TickLock
    coord = SingleLeaderCoordinator(
        fakeredis.aioredis.FakeRedis(),
        lock_key="lock:j-hold",
        instance_id="inst-1",
        max_hold_sec=max_hold_from_tick_timeout(30),
    )
    assert coord.tick_lock.max_hold_sec == pytest.approx(30 + _MAX_HOLD_SLACK_SEC)


@pytest.mark.unit
async def test_renew_stops_when_token_cleared_without_cancel():
    """放锁清空 token 后，续期循环即使 cancel 未生效也会自行退出。"""
    redis = fakeredis.aioredis.FakeRedis()
    lock = TickLock(
        redis, lock_key="k", lock_ttl_sec=5,
        token_prefix="j", instance_id="inst-1",
        renew_interval_sec=0.02,
    )
    token = await lock.try_acquire()
    assert token is not None
    entered = asyncio.Event()
    release_hang = asyncio.Event()

    async def hung_renew(tok: str) -> bool:
        entered.set()
        await release_hang.wait()
        return True

    lock.renew_once = hung_renew  # type: ignore[assignment]
    lock.start_renew(token)
    await asyncio.wait_for(entered.wait(), timeout=1)
    assert lock.renew_active

    # 模拟「引用已丢、cancel 打不穿」：只清 token，不 cancel
    renew_task = lock.detach_renew_refs()
    assert renew_task is not None
    release_hang.set()
    await asyncio.wait_for(renew_task, timeout=1)
    assert renew_task.done()
    assert await redis.get("k") is not None  # 未走删锁，key 仍在


@pytest.mark.unit
async def test_release_times_out_hung_renew_and_still_deletes():
    """续期卡在 renew_once 时，放锁等待超时后仍删除锁（防僵尸锁）。"""
    redis = fakeredis.aioredis.FakeRedis()
    lock = TickLock(
        redis, lock_key="k", lock_ttl_sec=5,
        token_prefix="j", instance_id="inst-1",
        renew_interval_sec=0.02,
    )
    token = await lock.try_acquire()
    assert token is not None
    entered = asyncio.Event()
    hang = asyncio.Event()

    async def hung_renew(tok: str) -> bool:
        entered.set()
        try:
            await hang.wait()
        except asyncio.CancelledError:
            # 模拟 redis-py 抖动：取消信号到了也不退出
            await hang.wait()
            raise
        return True

    lock.renew_once = hung_renew  # type: ignore[assignment]
    lock.start_renew(token)
    await asyncio.wait_for(entered.wait(), timeout=1)

    t0 = asyncio.get_running_loop().time()
    released = await asyncio.wait_for(lock.release_if_owner(token), timeout=5)
    elapsed = asyncio.get_running_loop().time() - t0
    assert released is True
    assert await redis.get("k") is None
    # 应在 stop-renew 超时附近返回，而不是永久挂起
    assert elapsed >= _STOP_RENEW_WAIT_SEC * 0.5
    assert elapsed < _STOP_RENEW_WAIT_SEC + 1.5
    hang.set()


@pytest.mark.unit
async def test_renew_marks_lost_after_max_hold():
    """超过 max_hold 后强制停续期并标失锁，杜绝孤儿无限续命。"""
    redis = fakeredis.aioredis.FakeRedis()
    lock = TickLock(
        redis, lock_key="k", lock_ttl_sec=5,
        token_prefix="j", instance_id="inst-1",
        renew_interval_sec=0.02,
        max_hold_sec=0.05,
    )
    token = await lock.try_acquire()
    assert token is not None
    lock.start_renew(token)
    await asyncio.wait_for(lock.lost_event.wait(), timeout=2)
    assert lock.lost
    await lock.join_renew(timeout=1)
    assert not lock.renew_active


@pytest.mark.unit
async def test_renew_does_not_fire_after_sleep_past_max_hold():
    """sleep 跨越 deadline 后不得再 renew_once（P3：硬上限非软边界）。"""
    redis = fakeredis.aioredis.FakeRedis()
    lock = TickLock(
        redis, lock_key="k", lock_ttl_sec=5,
        token_prefix="j", instance_id="inst-1",
        renew_interval_sec=0.2,
        max_hold_sec=0.05,
    )
    token = await lock.try_acquire()
    assert token is not None
    calls = {"n": 0}

    async def counting_renew(tok: str) -> bool:
        calls["n"] += 1
        return True

    lock.renew_once = counting_renew  # type: ignore[assignment]
    lock.start_renew(token)
    await asyncio.wait_for(lock.lost_event.wait(), timeout=2)
    await lock.join_renew(timeout=1)
    # 首圈 sleep(0.2) 已过 0.05s deadline，sleep 后应直接退出，0 次续期
    assert calls["n"] == 0


@pytest.mark.unit
async def test_release_times_out_when_delete_ignores_cancel():
    """删锁 Redis 调用吞取消时，shield 超时仍须让 release 返回（P2）。"""
    redis = fakeredis.aioredis.FakeRedis()
    lock = TickLock(
        redis, lock_key="k", lock_ttl_sec=5,
        token_prefix="j", instance_id="inst-1",
    )
    token = await lock.try_acquire()
    assert token is not None
    entered = asyncio.Event()
    hang = asyncio.Event()
    orig_eval = redis.eval

    async def hung_eval(*a, **kw):
        entered.set()
        try:
            await hang.wait()
        except asyncio.CancelledError:
            await hang.wait()
            raise
        return 1

    redis.eval = hung_eval  # type: ignore[method-assign]
    try:
        t0 = asyncio.get_running_loop().time()
        released = await asyncio.wait_for(lock.release_if_owner(token), timeout=8)
        elapsed = asyncio.get_running_loop().time() - t0
        assert released is False
        assert elapsed >= _RELEASE_DELETE_WAIT_SEC * 0.5
        assert elapsed < _RELEASE_DELETE_WAIT_SEC + 1.5
        await asyncio.wait_for(entered.wait(), timeout=1)
    finally:
        hang.set()
        redis.eval = orig_eval  # type: ignore[method-assign]


# ---------------------------------------------------------------- 开火判据


@pytest.mark.unit
def test_clock_sync_cost_is_not_oversleep():
    """醒来后的对表往返不算睡过头：RTT 0.3s > 集合窗口 0.08s 仍照常开火。"""
    runner = _runner(interval=1)
    planned = 1000.0
    wake_at = planned - 0.08          # 集合窗口内提前醒
    # 对表返回的时刻已越过开火点，但其中 0.3s 全花在这次 TIME 往返上
    assert runner._missed_fire(
        planned + 0.3, planned_fire=planned, wake_at=wake_at, slack=0.3) is False
    # 不扣除就会被误判（改前的行为，回归锚）
    assert runner._missed_fire(
        planned + 0.3, planned_fire=planned, wake_at=wake_at, slack=0.0) is True


@pytest.mark.unit
def test_real_oversleep_still_skips_tick():
    """真的睡过头照旧跳拍：扣掉对表耗时后仍进入下一拍。"""
    runner = _runner(interval=1)
    planned = 1000.0
    assert runner._missed_fire(
        planned + 1.5, planned_fire=planned, wake_at=planned - 0.08,
        slack=0.1) is True
