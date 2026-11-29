# coding: utf-8
"""PeriodicRefresher 判定逻辑：到点 / 幂等标记 / 忙重试 / 超窗放弃 / 多时刻 / 禁用。

ConfigStore 用桩替代（只关心调用次数与异常形态）；时间经 now_fn 注入固定
时刻，不依赖真实时钟；「今日已执行」标记走 fakeredis（sm_state fixture，
跨实例共享 = 跨重启/选主漂移语义）。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fakeredis.aioredis import FakeRedis
from openjiuwen_runtime.foundation.db import SQLiteHandler
from openjiuwen_runtime.service.config import ServiceConfig

from agent_runtime.config import AgentRuntimeConfig
from agent_runtime.errors import ConfigSyncBusy
from agent_runtime.main import OrchestratorSystemContext
from agent_runtime.resource_manager.k8s import FakeK8sPodClient
from agent_runtime.session_manager.periodic_refresh import (
    PERIODIC_REFRESH_MAX_DELAY_SEC,
    PeriodicRefresher,
    resolve_tz,
)


class _StubStore:
    """ConfigStore 桩：记录调用次数；exc 非空则抛（忙/失败形态）。"""

    def __init__(self, exc: Exception | None = None) -> None:
        self.calls = 0
        self.exc = exc

    async def config_refresh(self, rawdata=None) -> dict:
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return {"ok": True, "scopes_refreshed": 3, "pods_sunset": 5}


def _make(sm_state, store, *, now, trigger="00:00", tz="local"):
    return PeriodicRefresher(
        store, sm_state, trigger=trigger, tz_name=tz, now_fn=lambda: now)


def _slot(h: int, m: int) -> tuple[int, int]:
    return (h, m)


# ---------------------------------------------------------------- 到点与幂等


async def test_not_yet_due_no_call(sm_state):
    """触发时刻之前：即使整拍都在跑也绝不调用（守卫 now < fire_at 真正
    执行——时刻未到时走「前一日归属」判定，前一日已超窗 → 零调用）。"""
    store = _StubStore()
    refresher = _make(sm_state, store, now=datetime(2026, 11, 28, 23, 58, 30),
                      trigger="23:59")
    await refresher.refresh_once()
    assert store.calls == 0


# ---------------------------------------------------------------- 跨零点窗口


async def test_cross_midnight_retry_window_continues(sm_state):
    """23:45 触发失败跨零点：00:10 仍在 1h 窗口内 → 重试成功且标记归属
    前一日；当日 23:45 自己的触发不被前一日标记误拦（不隔天漏跑）。"""
    store = _StubStore(exc=ConfigSyncBusy("draining"))
    night = _make(sm_state, store, now=datetime(2026, 11, 28, 23, 45, 10),
                  trigger="23:45")
    await night.refresh_once()          # 当拍忙失败，不落标记
    assert store.calls == 1

    store.exc = None
    after = _make(sm_state, store, now=datetime(2026, 11, 29, 0, 10, 0),
                  trigger="23:45")
    await after.refresh_once()          # 跨零点仍在窗口内 → 重试成功
    assert store.calls == 2
    assert await after._ran_slot(
        _slot(23, 45), datetime(2026, 11, 28).date()) is True   # 归属前一日
    assert await after._ran_slot(
        _slot(23, 45), datetime(2026, 11, 29).date()) is False  # 当日未误标

    evening = _make(sm_state, store, now=datetime(2026, 11, 29, 23, 45, 30),
                    trigger="23:45")
    await evening.refresh_once()        # 当日自己的 23:45 照常触发
    assert store.calls == 3
    assert await evening._ran_slot(
        _slot(23, 45), datetime(2026, 11, 29).date()) is True


async def test_cross_midnight_window_expired_warns_previous_day(
        sm_state, caplog):
    """23:45 失败且跨零点后超窗（00:50 > 00:45）：零调用 + 一条归属前一日的
    WARNING——静默漏跑零告警的回归锚点。"""
    store = _StubStore()
    r = _make(sm_state, store, now=datetime(2026, 11, 29, 0, 50, 0),
              trigger="23:45")
    with caplog.at_level("WARNING"):
        await r.refresh_once()
        await r.refresh_once()
    assert store.calls == 0
    warns = [x for x in caplog.records if "window" in x.message]
    assert len(warns) == 1
    assert "slot 23:45" in warns[0].message
    assert "2026-11-28" in warns[0].message   # 归属前一日


async def test_fires_once_then_marker_blocks_same_day(sm_state):
    """到点触发一次；同日后续拍被 Redis 标记拦住（幂等）。"""
    store = _StubStore()
    refresher = _make(sm_state, store, now=datetime(2026, 11, 28, 0, 0, 30))
    await refresher.refresh_once()
    assert store.calls == 1
    await refresher.refresh_once()
    await refresher.refresh_once()
    assert store.calls == 1


async def test_marker_shared_across_instances(sm_state):
    """标记在 Redis：换一个实例（= 选主漂移到别副本 / 进程重启）同日不重跑。"""
    store = _StubStore()
    first = _make(sm_state, store, now=datetime(2026, 11, 28, 0, 0, 30))
    await first.refresh_once()
    assert store.calls == 1
    second = _make(sm_state, store, now=datetime(2026, 11, 28, 0, 30))
    await second.refresh_once()
    assert store.calls == 1


async def test_next_day_fires_again(sm_state):
    """每日一次：换日（含触发时刻前的拍）后正常再次触发。"""
    store = _StubStore()
    day1 = _make(sm_state, store, now=datetime(2026, 11, 28, 0, 5))
    await day1.refresh_once()
    day2 = _make(sm_state, store, now=datetime(2026, 11, 29, 0, 5))
    await day2.refresh_once()
    assert store.calls == 2


# ---------------------------------------------------------------- 多时刻


async def test_multiple_slots_each_fire_independently(sm_state):
    """多时刻各自独立触发：01:00 与 13:00 各自落标记、互不替代。"""
    store = _StubStore()
    morning = _make(sm_state, store, now=datetime(2026, 11, 28, 1, 0, 30),
                    trigger="01:00,13:00")
    await morning.refresh_once()
    assert store.calls == 1
    # 上午的另一拍：13:00 未到，且 01:00 已标记 → 不再调用
    await morning.refresh_once()
    assert store.calls == 1
    # 下午 13:00 到点：独立触发
    afternoon = _make(sm_state, store, now=datetime(2026, 11, 28, 13, 0, 30),
                      trigger="01:00,13:00")
    await afternoon.refresh_once()
    assert store.calls == 2


async def test_two_slots_due_same_tick_fires_only_first(sm_state):
    """两时刻同拍都在窗口内（时刻相隔 < 窗口）：单拍至多执行一次（升序
    首个），另一时刻下一拍补上（每时刻独立标记）。"""
    store = _StubStore()
    refresher = _make(sm_state, store, now=datetime(2026, 11, 28, 12, 40),
                      trigger="12:00,12:30")
    await refresher.refresh_once()
    assert store.calls == 1  # 只触发 12:00（升序首个）
    assert await refresher._ran_slot(
        _slot(12, 0), datetime(2026, 11, 28).date()) is True
    assert await refresher._ran_slot(
        _slot(12, 30), datetime(2026, 11, 28).date()) is False
    # 换新实例（新拍）：12:00 已标记 → 12:30 触发
    next_tick = _make(sm_state, store, now=datetime(2026, 11, 28, 12, 41),
                      trigger="12:00,12:30")
    await next_tick.refresh_once()
    assert store.calls == 2


async def test_slot_labels_isolated_in_marker(sm_state):
    """标记按时刻隔离：01:00 已执行不影响 13:00 的未执行判定。"""
    store = _StubStore()
    r = _make(sm_state, store, now=datetime(2026, 11, 28, 1, 30),
              trigger="01:00,13:00")
    await r.refresh_once()
    assert await r._ran_slot(_slot(1, 0), datetime(2026, 11, 28).date()) is True
    assert await r._ran_slot(_slot(13, 0), datetime(2026, 11, 28).date()) is False


# ---------------------------------------------------------------- 忙重试


async def test_busy_keeps_marker_clear_and_retries(sm_state, caplog):
    """409 忙不落标记 → 窗口内下一拍重试；恢复后成功并落标记。"""
    store = _StubStore(exc=ConfigSyncBusy("a previous config_sync is in progress"))
    refresher = _make(sm_state, store, now=datetime(2026, 11, 28, 0, 0, 30))
    with caplog.at_level("WARNING"):
        await refresher.refresh_once()
    assert store.calls == 1
    assert any("periodic refresh busy" in r.message for r in caplog.records)
    # 未落标记：busy 当拍不标记，之后窗口内重试
    assert await refresher._ran_slot(
        _slot(0, 0), datetime(2026, 11, 28).date()) is False
    store.exc = None
    await refresher.refresh_once()
    assert store.calls == 2
    assert await refresher._ran_slot(
        _slot(0, 0), datetime(2026, 11, 28).date()) is True


async def test_generic_failure_keeps_marker_clear(sm_state):
    """非忙异常同样不落标记，下一拍重试。"""
    store = _StubStore(exc=RuntimeError("db down"))
    refresher = _make(sm_state, store, now=datetime(2026, 11, 28, 0, 0, 30))
    await refresher.refresh_once()
    store.exc = None
    await refresher.refresh_once()
    assert store.calls == 2


# ---------------------------------------------------------------- 窗口放弃


async def test_window_expired_gives_up_for_today(sm_state, caplog):
    """超窗（触发 + 窗口）且当日未执行：放弃当次并留痕，不再调用。"""
    store = _StubStore()
    late = datetime(2026, 11, 28, 0, 0) + timedelta(
        seconds=PERIODIC_REFRESH_MAX_DELAY_SEC + 60)
    refresher = _make(sm_state, store, now=late)
    with caplog.at_level("WARNING"):
        await refresher.refresh_once()
        await refresher.refresh_once()
    assert store.calls == 0
    missed = [r for r in caplog.records if "window" in r.message]
    assert len(missed) == 1  # 每 (日期, 时刻) 至多一条
    # 次日到点恢复触发
    next_day = _make(sm_state, store, now=datetime(2026, 11, 29, 0, 0, 30))
    await next_day.refresh_once()
    assert store.calls == 1


async def test_multi_slot_window_expired_one_slot_still_fires(sm_state, caplog):
    """01:00 超窗放弃，13:00 仍在窗口内 → 后者照常触发（窗口按时刻算）。"""
    store = _StubStore()
    r = _make(sm_state, store, now=datetime(2026, 11, 28, 13, 30),
              trigger="01:00,13:00")
    with caplog.at_level("WARNING"):
        await r.refresh_once()
    # 01:00 已超窗（跳过留痕），13:00 窗口内 → 触发的是 13:00
    assert store.calls == 1
    assert await r._ran_slot(_slot(13, 0), datetime(2026, 11, 28).date()) is True
    assert any("slot 01:00" in r.message for r in caplog.records)


async def test_window_expired_after_success_no_warning(sm_state, caplog):
    """当日已成功执行后超窗：静默返回（放弃告警只针对未执行）。"""
    store = _StubStore()
    refresher = _make(sm_state, store, now=datetime(2026, 11, 28, 0, 0, 30))
    await refresher.refresh_once()
    late = _make(
        sm_state, store,
        now=datetime(2026, 11, 28, 0, 0)
        + timedelta(seconds=PERIODIC_REFRESH_MAX_DELAY_SEC + 60))
    with caplog.at_level("WARNING"):
        await late.refresh_once()
    assert store.calls == 1
    assert not [r for r in caplog.records if "window" in r.message]


# ---------------------------------------------------------------- 禁用


async def test_disabled_trigger_never_fires(sm_state):
    """trigger 空串（禁用）：任何时刻都不调用（main 也不会注册 job）。"""
    store = _StubStore()
    refresher = _make(sm_state, store, now=datetime(2026, 11, 28, 0, 0, 30),
                      trigger="")
    await refresher.refresh_once()
    assert store.calls == 0


# ---------------------------------------------------------------- 时区解析


def test_resolve_tz_local_is_none():
    assert resolve_tz("local") is None
    assert resolve_tz("") is None


def test_resolve_tz_utc_zero_dep():
    assert resolve_tz("UTC") is not None
    assert resolve_tz("UTC").utcoffset(None) == timedelta(0)


def test_resolve_tz_default_shanghai_equivalent_utc8():
    """默认时区无论走 ZoneInfo（镜像有 tzdata）还是缺 tzdata 的固定 +8
    兜底，冬夏两个采样点偏移都必须是 +8（该时区无夏令时，二者等价）。"""
    tz = resolve_tz("Asia/Shanghai")
    winter = datetime(2026, 1, 15)
    summer = datetime(2026, 7, 15)
    assert tz.utcoffset(winter) == timedelta(hours=8)
    assert tz.utcoffset(summer) == timedelta(hours=8)


def test_resolve_tz_unknown_zone_raises():
    with pytest.raises(RuntimeError):
        resolve_tz("Mars/Olympus")


# ---------------------------------------------------------------- main 装配


async def test_main_wiring_registers_job_only_when_enabled(tmp_path):
    """main 装配回归：默认禁用不注册 job（存量部署零变化）；配置触发
    时刻后注册（单 leader job 形态，tick 级选主）。"""
    def _make_ctx(arc):
        return OrchestratorSystemContext(
            redis_client=FakeRedis(),
            db=SQLiteHandler(str(tmp_path / f"periodic-{arc.periodic_refresh_time or 'off'}.db")),
            k8s=FakeK8sPodClient(),
            settings=ServiceConfig.from_env(),
            arc=arc,
            instance_id="periodic-1",
        )

    disabled = _make_ctx(AgentRuntimeConfig(mode="local"))
    try:
        assert "periodic_refresh" not in [j.name for j in disabled._build_jobs()]
    finally:
        await disabled.stop()

    enabled = _make_ctx(AgentRuntimeConfig(
        mode="local", periodic_refresh_time="01:00,13:00"))
    try:
        names = [j.name for j in enabled._build_jobs()]
        assert "periodic_refresh" in names
    finally:
        await enabled.stop()
