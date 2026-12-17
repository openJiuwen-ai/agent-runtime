# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Tick 锁：SET NX EX；持有期间可续期；释放时校验 token。

renew/release 的 owner 校验在真 Redis 上走原子 Lua；EVAL 被禁
（rename-command / ACL）的环境经 :mod:`redis_compat` 惰性降级为
WATCH/MULTI/EXEC 的 owner-token 校验式 CAS，语义等价。

2026-12（僵尸锁）：放锁路径若对续期任务裸 ``await``，Redis 抖动时
``cancel`` 打不穿进行中的 ``renew_once``，而 ``_renew_loop`` 又是无条件
``while True`` 且不看 token——引用被清空后孤儿续期无限 ``EXPIRE``，锁永不过期。
加固：续期循环以 ``_renew_token == token`` 为条件并设最大持锁时长；放锁等待
续期退出与删锁均带短超时，超时后仍继续删锁（续期已停信号，TTL 可自愈）。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Optional
from uuid import uuid4

from openjiuwen_runtime.foundation.log import get_logger

from ..redis_compat import eval_or_watch, watch_cas

logger = get_logger(__name__)

_RELEASE_IF_OWNER_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

_RENEW_IF_OWNER_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

# 放锁时等待续期协程退出的上限；超时后放弃等待并继续删锁。
_STOP_RENEW_WAIT_SEC = 2.0
# 删锁 Redis 调用上限；超时则放弃（续期已停，锁将在 TTL 后过期）。
_RELEASE_DELETE_WAIT_SEC = 3.0
# max_hold = tick_timeout + 本余量；覆盖合法长 tick，堵住孤儿无限续命。
_MAX_HOLD_SLACK_SEC = 5.0


def max_hold_from_tick_timeout(tick_timeout_sec: float | None) -> float | None:
    """由单拍上限推导续期硬上限；无 tick 超时时不设硬上限（仍靠 token 退出）。"""
    if tick_timeout_sec is None:
        return None
    return max(float(tick_timeout_sec), 0.0) + _MAX_HOLD_SLACK_SEC


class TickLock:
    """执行权短锁；支持后台自动续期（lease）。"""

    def __init__(
        self,
        redis: Any,
        *,
        lock_key: str,
        lock_ttl_sec: int,
        token_prefix: str,
        instance_id: str,
        renew_interval_sec: Optional[float] = None,
        max_hold_sec: Optional[float] = None,
    ) -> None:
        self._redis = redis
        self._lock_key = lock_key
        self._lock_ttl_sec = max(int(lock_ttl_sec), 1)
        self._token_prefix = token_prefix
        self._instance_id = instance_id
        # 默认约 TTL/3 续一次，保证业务跑久一点也不会丢锁
        self._renew_interval_sec = (
            float(renew_interval_sec)
            if renew_interval_sec is not None
            else max(0.2, self._lock_ttl_sec / 3.0)
        )
        self._max_hold_sec = (
            None if max_hold_sec is None else max(float(max_hold_sec), 0.001)
        )
        self._renew_task: Optional[asyncio.Task[Any]] = None
        self._renew_token: Optional[str] = None
        self._renew_deadline: Optional[float] = None
        self._lost = False
        # 失锁时 set，供 Runner 中断 on_tick；抢到锁 / 开始续期时 clear
        self._lost_event = asyncio.Event()

    @property
    def lock_key(self) -> str:
        return self._lock_key

    @property
    def lost(self) -> bool:
        return self._lost

    @property
    def lost_event(self) -> asyncio.Event:
        return self._lost_event

    @property
    def max_hold_sec(self) -> Optional[float]:
        """单次持锁续期硬上限（秒）；``None`` 表示不设时间上限。"""
        return self._max_hold_sec

    @property
    def renew_active(self) -> bool:
        """后台续期任务是否仍在运行。"""
        return self._renew_task is not None and not self._renew_task.done()

    def new_token(self) -> str:
        return f"{self._token_prefix}:{self._instance_id}:{uuid4()}"

    def _mark_lost(self, reason: str, token: str) -> None:
        self._lost = True
        self._lost_event.set()
        logger.warning(
            "tick lock lost: key=%s token=%s reason=%s",
            self._lock_key,
            token,
            reason,
        )

    async def try_acquire(self, token: Optional[str] = None) -> Optional[str]:
        """抢锁成功返回 token，失败返回 None。"""
        tok = token or self.new_token()
        try:
            ok = await self._redis.set(self._lock_key, tok, nx=True, ex=self._lock_ttl_sec)
        except asyncio.CancelledError:
            # SET 可能已经成功，await 却因取消没拿到结果：按 token 尽力删掉，避免锁漏到 TTL
            try:
                await self.release_if_owner(tok)
            except Exception:
                logger.exception(
                    "tick lock rollback after cancel failed: key=%s token=%s",
                    self._lock_key,
                    tok,
                )
            raise
        if ok:
            self._lost = False
            self._lost_event.clear()
            # 常态降 DEBUG（1Hz 任务每拍一条会刷屏）；失锁/续期失败仍走 WARNING
            logger.debug("tick lock acquired: key=%s token=%s", self._lock_key, tok)
            return tok
        logger.debug("tick lock miss: key=%s", self._lock_key)
        return None

    async def renew_once(self, token: str) -> bool:
        """仍是 owner 则续 TTL，返回 True；失锁返回 False。"""
        result = await eval_or_watch(
            self._redis,
            lambda: self._redis.eval(
                _RENEW_IF_OWNER_LUA,
                1,
                self._lock_key,
                token,
                str(self._lock_ttl_sec),
            ),
            lambda: self._renew_watch(token),
            op=f"tick_renew:{self._lock_key}",
        )
        return int(result or 0) == 1

    async def _renew_watch(self, token: str) -> int:
        """renew 的 WATCH 版：GET==token 则 EXPIRE（Lua 等价物）。"""

        def queue(pipe: Any) -> None:
            pipe.expire(self._lock_key, self._lock_ttl_sec)

        resp = await watch_cas(self._redis, self._lock_key, token, queue)
        return int(resp[0]) if resp else 0

    def start_renew(self, token: str) -> None:
        """启动后台续期；同一把锁只跑一个续期任务。"""
        self.stop_renew()
        self._renew_token = token
        self._renew_deadline = (
            time.monotonic() + self._max_hold_sec
            if self._max_hold_sec is not None
            else None
        )
        self._lost = False
        self._lost_event.clear()
        self._renew_task = asyncio.create_task(
            self._renew_loop(token),
            name=f"tick-lock-renew-{self._lock_key}",
        )

    def stop_renew(self) -> None:
        """停止后台续期（不放锁）。"""
        task = self._renew_task
        self._renew_task = None
        self._renew_token = None
        self._renew_deadline = None
        if task is not None and not task.done():
            task.cancel()

    def detach_renew_refs(self) -> Optional[asyncio.Task[Any]]:
        """清空续期引用与 token，但不 ``cancel`` 续期任务。

        用于复现「放锁已丢引用、cancel 未终止」的孤儿续期；生产放锁请走
        :meth:`release_if_owner`。返回仍在跑的续期任务（若有），便于等待其
        因 token 不匹配而自行退出。
        """
        task = self._renew_task
        self._renew_task = None
        self._renew_token = None
        self._renew_deadline = None
        if task is not None and not task.done():
            return task
        return None

    async def join_renew(self, timeout: float = 1.0) -> None:
        """等待当前续期任务结束（若仍挂着）。"""
        task = self._renew_task
        if task is not None and not task.done():
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)

    def _hit_max_hold(self, token: str) -> bool:
        """若已超过持锁硬上限则标失锁并返回 True。"""
        if (
            self._renew_deadline is None
            or time.monotonic() < self._renew_deadline
        ):
            return False
        logger.warning(
            "tick lock renew hit max hold: key=%s token=%s max_hold_sec=%s",
            self._lock_key,
            token,
            self._max_hold_sec,
        )
        self._mark_lost("renew_max_hold", token)
        return True

    @staticmethod
    def _consume_task_exception(task: asyncio.Task[Any], *, op: str, key: str) -> None:
        """回收脱离等待的后台 task 异常，避免 'exception was never retrieved'。"""
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except asyncio.CancelledError:
            return
        if exc is not None:
            logger.warning(
                "tick lock %s task failed after abandon: key=%s err=%s",
                op,
                key,
                exc,
            )

    async def _renew_loop(self, token: str) -> None:
        """后台续期：固定节拍（不随续期往返耗时漂移），瞬时错误重试一次。

        2026-11：原实现 ``sleep(interval)`` 是「间隔 + 续期耗时」的漂移节拍，
        且单次异常即判失锁 → 高延迟 Redis 上一次抖动就把正在跑的那一拍
        abort（无 Lua 模式的 CAS 续期要 3~4 个往返，更容易撞上）。现在：
        节拍按单调时钟对齐（续期慢则下一次立刻再续），异常先重试一次，
        仍失败才判失锁；``not owner`` 是确定性结论，不重试。

        2026-12：循环条件改为 ``_renew_token == token``，放锁/stop 清空 token
        后即使 ``cancel`` 未打断进行中的 Redis 调用，返回后也会自行退出；
        ``max_hold_sec`` 堵住引用丢失后的无限续命；sleep 前后都查 deadline，
        避免越限后再续一次。
        """
        try:
            next_at = time.monotonic()
            while self._renew_token == token:
                if self._hit_max_hold(token):
                    return
                next_at += self._renew_interval_sec
                await asyncio.sleep(max(0.0, next_at - time.monotonic()))
                if self._renew_token != token:
                    return
                # sleep 后再查一次，避免刚过 deadline 仍 renew_once 一次
                if self._hit_max_hold(token):
                    return
                ok: Optional[bool] = None
                for attempt in (0, 1):
                    try:
                        ok = await self.renew_once(token)
                        break
                    except asyncio.CancelledError:
                        logger.debug(
                            "tick lock renew cancelled: key=%s token=%s",
                            self._lock_key,
                            token,
                        )
                        raise
                    except Exception:
                        if attempt == 0:
                            logger.warning(
                                "tick lock renew error, retrying once: "
                                "key=%s token=%s",
                                self._lock_key,
                                token,
                                exc_info=True,
                            )
                            continue
                        # 连续失败：视为失锁，避免续期挂掉后业务还以为握着锁
                        logger.exception(
                            "tick lock renew error: key=%s token=%s",
                            self._lock_key,
                            token,
                        )
                        self._mark_lost("renew_error", token)
                        return
                if self._renew_token != token:
                    return
                if not ok:
                    self._mark_lost("renew_not_owner", token)
                    return
                logger.debug("tick lock renewed: key=%s", self._lock_key)
        except asyncio.CancelledError:
            return

    async def release_if_owner(self, token: str) -> bool:
        """先停续期（带超时），再仅当仍是自己的 token 时删除锁（带超时）。

        删锁不用裸 ``wait_for(coro)``：Redis 卡死吞取消时那类写法超时不返回。
        与停续期一致，用 ``wait_for(shield(task))`` 让超时作用在等待者上。
        """
        task = self._renew_task
        self._renew_task = None
        self._renew_token = None
        self._renew_deadline = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.shield(task), timeout=_STOP_RENEW_WAIT_SEC
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "tick lock renew stop timed out, proceeding to delete: "
                    "key=%s token=%s wait_sec=%s",
                    self._lock_key,
                    token,
                    _STOP_RENEW_WAIT_SEC,
                )
            except asyncio.CancelledError:
                # 外层看门狗取消时仍继续删锁，避免 orphan 续期把锁续住。
                pass
        delete_task = asyncio.create_task(
            eval_or_watch(
                self._redis,
                lambda: self._redis.eval(
                    _RELEASE_IF_OWNER_LUA, 1, self._lock_key, token
                ),
                lambda: self._release_watch(token),
                op=f"tick_release:{self._lock_key}",
            ),
            name=f"tick-lock-delete-{self._lock_key}",
        )
        try:
            result = await asyncio.wait_for(
                asyncio.shield(delete_task), timeout=_RELEASE_DELETE_WAIT_SEC
            )
        except asyncio.TimeoutError:
            delete_task.add_done_callback(
                lambda t: self._consume_task_exception(
                    t, op="delete", key=self._lock_key
                )
            )
            logger.warning(
                "tick lock delete timed out: key=%s token=%s wait_sec=%s "
                "(renew stopped; lock should expire via TTL)",
                self._lock_key,
                token,
                _RELEASE_DELETE_WAIT_SEC,
            )
            return False
        released = int(result or 0) == 1
        if released:
            logger.debug("tick lock released: key=%s token=%s", self._lock_key, token)
        else:
            logger.debug(
                "tick lock not released (not owner or gone): key=%s token=%s",
                self._lock_key,
                token,
            )
        return released

    async def _release_watch(self, token: str) -> int:
        """release 的 WATCH 版：GET==token 则 DEL（Lua 等价物）。"""

        def queue(pipe: Any) -> None:
            pipe.delete(self._lock_key)

        resp = await watch_cas(self._redis, self._lock_key, token, queue)
        return int(resp[0]) if resp else 0
