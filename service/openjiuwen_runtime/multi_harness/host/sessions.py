"""会话层：一个进程里管 N 个会话。

**这一层必须在框架里，不能留给每个宿主各写一套。** 职责：

1. 注册表与按会话加锁（同一会话的请求必须串行，否则两条输入会抢同一个 harness）
2. 空闲回收（会话不会自己说"我结束了"，只能靠 TTL）
3. **资源闸门**（下面单说）
4. 崩溃隔离（一个 harness 挂掉不能带走同进程的其它会话）

关于资源闸门——这是本层最要紧的一条，也是最容易被漏掉的：

外挂 CLI 型大厨**每个会话拖一个厂商子进程**。100 个并发会话就是 100 个 node 进程，
内存、文件描述符、CPU 都是真金白银。而上层编排的并发上限管的是**会话数**，它并不
知道一个会话背后是几个进程。所以闸门必须按**资源**计量，依据是 harness 卡片里申报
的资源画像，而不是拍一个会话数。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Generic, Mapping, TypeVar

from ..contract.card import HarnessCard
from ..contract.errors import HarnessError, HarnessStateError
from ..contract.protocol import Harness, HarnessContext
from ..contract.state import HarnessState

__all__ = ["SessionLimits", "SessionEntry", "SessionCapacityError", "SessionRegistry"]

#: 空闲回收的下限。允许调大，但不允许关掉——一次失误的配置不该让回收整个失效，
#: 那会表现为"内存只涨不落"，而且要到很久以后才暴露。
MIN_IDLE_TTL_SECONDS = 60.0


class SessionCapacityError(HarnessError):
    """进程已满，当前不能再开新会话。

    调用方应当把它翻成一个可重试的拒绝（上层编排会换一个副本），而不是内部错误。
    """


@dataclass(frozen=True, slots=True)
class SessionLimits:
    """进程级容量上限。

    Attributes:
        max_sessions: 会话数硬上限，兜底用。
        max_subprocesses: 子进程总数上限。**这是外挂 CLI 型大厨的真实约束。**
        max_rss_mb: 估算常驻内存上限。
        idle_ttl_seconds: 空闲多久回收。
    """

    max_sessions: int = 64
    max_subprocesses: int = 64
    max_rss_mb: int = 24 * 1024
    idle_ttl_seconds: float = 30 * 60.0

    def __post_init__(self) -> None:
        for name in ("max_sessions", "max_subprocesses", "max_rss_mb"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be > 0")
        if self.idle_ttl_seconds < MIN_IDLE_TTL_SECONDS:
            raise ValueError(
                f"idle_ttl_seconds must be >= {MIN_IDLE_TTL_SECONDS:g}; "
                "idle reclamation cannot be disabled"
            )


@dataclass
class SessionEntry:
    """注册表里的一条。"""

    session_id: str
    harness: Harness
    card: HarnessCard
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    created_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)

    def touch(self) -> None:
        self.last_used_at = time.time()

    @property
    def idle_seconds(self) -> float:
        return time.time() - self.last_used_at


#: 会话的作用域。由宿主定义，本层不解释它，只拿来认会话。
Scope = TypeVar("Scope")

#: 工厂：给定会话的作用域和会话 id，产出一个还没 start 的 harness 和它的启动上下文。
SessionFactory = Callable[[Scope, str], Awaitable[tuple[Harness, HarnessContext]]]


class SessionRegistry(Generic[Scope]):
    """进程内的会话表。

    会话按"作用域加会话 id"认：同一个会话 id 出现在两个作用域下是两个互不相干的会话。
    资源闸门不管作用域，算的是整个进程。
    """

    def __init__(
        self,
        factory: SessionFactory[Scope],
        *,
        limits: SessionLimits | None = None,
    ) -> None:
        self._factory = factory
        self._limits = limits or SessionLimits()
        self._entries: dict[tuple[Scope, str], SessionEntry] = {}
        self._guard = asyncio.Lock()

    @property
    def limits(self) -> SessionLimits:
        return self._limits

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, session_id: str, *, scope: Scope) -> SessionEntry | None:
        return self._entries.get((scope, session_id))

    def capacity(self) -> dict[str, Any]:
        """当前占用与上限。

        这组数字应当如实上报给上层编排，让两层闸门对齐而不是各算一套——否则编排层
        按会话数放行，进程层按资源拒绝，表现为"明明没满却一直被拒"。
        """
        subprocesses = sum(e.card.resource_profile.subprocesses for e in self._entries.values())
        rss = sum(e.card.resource_profile.rss_mb for e in self._entries.values())
        return {
            "sessions": len(self._entries),
            "max_sessions": self._limits.max_sessions,
            "subprocesses": subprocesses,
            "max_subprocesses": self._limits.max_subprocesses,
            "rss_mb": rss,
            "max_rss_mb": self._limits.max_rss_mb,
        }

    async def acquire(self, session_id: str, *, scope: Scope) -> SessionEntry:
        """取出会话；不存在就新建并启动。

        Raises:
            SessionCapacityError: 资源闸门拦住了新建。
        """
        if not session_id or not session_id.strip():
            raise HarnessStateError("session_id must be non-empty")

        entry = self._entries.get((scope, session_id))
        if entry is not None and entry.harness.state is not HarnessState.TERMINATED:
            entry.touch()
            return entry

        async with self._guard:
            # 双检：等锁期间别人可能已经建好了。
            entry = self._entries.get((scope, session_id))
            if entry is not None:
                if entry.harness.state is not HarnessState.TERMINATED:
                    entry.touch()
                    return entry
                # 已终止的实例不能复用——状态机里它是吸收态。
                self._entries.pop((scope, session_id), None)

            await self._reclaim_idle_locked()

            harness, context = await self._factory(scope, session_id)
            self._check_capacity_locked(harness.card)

            try:
                await harness.start(context)
            except Exception:
                # 启动失败不留残骸，否则下次 acquire 会拿到一个半死的实例。
                await _safe_stop(harness)
                raise

            entry = SessionEntry(session_id=session_id, harness=harness, card=harness.card)
            self._entries[(scope, session_id)] = entry
            return entry

    async def release(self, session_id: str, *, scope: Scope) -> None:
        """显式关闭一个会话。幂等。"""
        async with self._guard:
            entry = self._entries.pop((scope, session_id), None)
        if entry is not None:
            await _safe_stop(entry.harness)

    async def reclaim_idle(self) -> int:
        """回收超过空闲 TTL 的会话，返回回收数量。"""
        async with self._guard:
            return await self._reclaim_idle_locked()

    async def close(self) -> None:
        """关掉全部会话。"""
        async with self._guard:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            await _safe_stop(entry.harness)

    # ---------- 内部 ----------

    def _check_capacity_locked(self, card: HarnessCard) -> None:
        current = self.capacity()
        profile = card.resource_profile

        if current["sessions"] + 1 > self._limits.max_sessions:
            raise SessionCapacityError(
                f"session limit reached ({current['sessions']}/{self._limits.max_sessions})"
            )
        if current["subprocesses"] + profile.subprocesses > self._limits.max_subprocesses:
            raise SessionCapacityError(
                f"subprocess limit reached "
                f"({current['subprocesses']}+{profile.subprocesses}"
                f"/{self._limits.max_subprocesses})"
            )
        if current["rss_mb"] + profile.rss_mb > self._limits.max_rss_mb:
            raise SessionCapacityError(
                f"memory budget reached "
                f"({current['rss_mb']}+{profile.rss_mb}/{self._limits.max_rss_mb} MiB)"
            )

    async def _reclaim_idle_locked(self) -> int:
        ttl = self._limits.idle_ttl_seconds
        stale = [
            (key, entry)
            for key, entry in self._entries.items()
            if entry.idle_seconds > ttl or entry.harness.state is HarnessState.TERMINATED
        ]
        for key, _ in stale:
            self._entries.pop(key, None)
        for _, entry in stale:
            await _safe_stop(entry.harness)
        return len(stale)


async def _safe_stop(harness: Harness) -> None:
    """停一个 harness，吞掉异常。

    清理路径不能因为单个失败而中断——否则一个坏实例会把整张注册表卡住。
    """
    try:
        await harness.stop()
    except Exception:  # noqa: BLE001 - 清理路径刻意兜底
        return
