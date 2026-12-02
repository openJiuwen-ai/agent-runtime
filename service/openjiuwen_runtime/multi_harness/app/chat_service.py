"""对外 HTTP 服务：三个端点，纯文字对话竖切。

端点与线格式**全部按既有 AgentServer 的实际实现对齐**（已核对源码），这样上层
gateway 不用改一行就能调：

====================================  ========================================
``GET  /api/v1/health``                返 200。探针依据。
``GET  /api/v1/events/stream``         SSE 推送通道，**首帧必须是
                                       ``{"event_type": "gateway.push_ready"}``**，
                                       gateway 收到它才认为通道就绪。
``POST /api/v1/chat``                  ``is_stream`` 为真则返 SSE 事件流。
====================================  ========================================

SSE 帧编码：``data: <json>\\n\\n``。帧体形状
``{"request_id", "channel_id", "payload", "is_complete", "metadata", "sequence"}``，
``payload.event_type`` 是前端分支依据。

本模块刻意**不依赖**服务框架的 App——用标准 ASGI 写，这样框架核心仍然零外部依赖，
接入哪个 web 栈由部署方决定。生产部署可以把这些处理器挂到服务框架的 ``App`` 上，
从而拿到审计、断连检测与分布式锁。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, AsyncIterator, Callable, Mapping

from ..contract.errors import HarnessError
from ..contract.protocol import DeliveryMode, HarnessInput
from ..contract.state import HarnessState
from ..wire.chat_events import PUSH_READY, ChatFrame, error_frame, project_event
from ..host.sessions import SessionCapacityError, SessionRegistry

__all__ = ["ChatService", "API_PREFIX"]

API_PREFIX = "/api/v1"
logger = logging.getLogger(__name__)


def sse_frame(payload: Mapping[str, Any]) -> bytes:
    """按 SSE 编码一帧（已核对既有实现）。"""
    return ("data: " + json.dumps(dict(payload), ensure_ascii=False) + "\n\n").encode("utf-8")


class ChatService:
    """把会话层接成对外的三个端点。

    Args:
        registry: 会话注册表。
        mask: 外发文本的脱敏函数。**必须有**——错误消息可能来自子进程 stderr，
            那里会回显环境变量里的凭据。默认实现只做兜底截断，部署方应当换成
            自己的脱敏器。
    """

    def __init__(
        self,
        registry: SessionRegistry,
        *,
        mask: Callable[[str], str] | None = None,
    ) -> None:
        self._registry = registry
        self._mask = mask or _default_mask
        self._push_queues: set[asyncio.Queue[dict[str, Any]]] = set()

    # ---------- 端点一：健康 ----------

    def health(self) -> dict[str, Any]:
        """探针依据。顺带把容量如实报出去，便于编排层对齐闸门。"""
        return {"ok": True, "capacity": self._registry.capacity()}

    # ---------- 端点二：推送通道 ----------

    async def events_stream(self) -> AsyncIterator[bytes]:
        """服务端推送通道。

        首帧必须是 ``gateway.push_ready``——不发它，gateway 会一直卡在等待就绪。
        后续是本进程主动推给 gateway 的事件（竖切阶段只有心跳）。
        """
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._push_queues.add(queue)
        try:
            yield sse_frame(PUSH_READY)
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    # 保活：长时间没数据时让中间层不要断连。
                    yield b": keepalive\n\n"
                    continue
                yield sse_frame(item)
        finally:
            self._push_queues.discard(queue)

    def push(self, payload: Mapping[str, Any]) -> None:
        """向所有已连接的 gateway 推一条。队列满时丢弃，不阻塞调用方。"""
        for queue in list(self._push_queues):
            try:
                queue.put_nowait(dict(payload))
            except asyncio.QueueFull:
                continue

    # ---------- 端点三：对话 ----------

    async def chat_stream(
        self,
        body: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> AsyncIterator[bytes]:
        """一轮流式对话。

        **身份走请求头，请求体是纯业务参数。** 这是 gateway 侧组装器的约定（已核对
        其源码：``信封 → REST/SSE；body 保持纯 params，上下文通过内部 header 映射``），
        不是我们自己定的。头缺失时回落到请求体里的同名键，这样直接用 curl 调试也能用。

        无论中途发生什么，**这个生成器都保证以一个 ``is_complete`` 的帧收尾**——
        否则浏览器会一直转圈，而且前端无从判断该不该解锁输入框。
        """
        head = {k.lower(): v for k, v in (headers or {}).items()}

        def pick(header_name: str, body_key: str, default: str = "") -> str:
            value = str(head.get(header_name) or "").strip()
            if value:
                return value
            return str(body.get(body_key) or "").strip() or default

        request_id = pick("x-request-id", "request_id", "req-unknown")
        channel_id = pick("x-channel-id", "channel_id", "http")
        session_id = pick("x-session-id", "session_id")
        # 请求体即业务参数；同时容忍嵌套的 params（本仓另一条非 runtime 路径是那个形状）。
        nested = body.get("params") if isinstance(body.get("params"), Mapping) else {}
        text = _extract_text(body, nested)

        sequence = 0

        def encode(frame: ChatFrame) -> bytes:
            nonlocal sequence
            sequence += 1
            return sse_frame(
                frame.to_wire(
                    request_id=request_id,
                    channel_id=channel_id,
                    sequence=sequence,
                    metadata={"session_id": session_id},
                )
            )

        if not session_id:
            yield encode(error_frame(message="session_id is required", category="invalid_request"))
            return

        try:
            entry = await self._registry.acquire(session_id)
        except SessionCapacityError as exc:
            # 容量拒绝要可重试——上层编排会换一个副本。
            yield encode(error_frame(message=str(exc), category="rate_limited"))
            return
        except Exception as exc:  # noqa: BLE001 - 边界必须收敛
            logger.exception("session acquire failed for %s", session_id)
            yield encode(
                error_frame(message=self._mask(str(exc)), category="provider_crash")
            )
            return

        # 同一会话串行：两条输入抢同一个 harness 会让轮次交错。
        async with entry.lock:
            entry.touch()
            try:
                async for chunk in self._run_turn(entry.harness, text, encode):
                    yield chunk
            except Exception as exc:  # noqa: BLE001 - 边界必须收敛
                logger.exception("turn failed for session %s", session_id)
                yield encode(
                    error_frame(message=self._mask(str(exc)), category="provider_crash")
                )
            finally:
                entry.touch()

    async def _run_turn(
        self,
        harness: Any,
        text: str,
        encode: Callable[[ChatFrame], bytes],
    ) -> AsyncIterator[bytes]:
        """跑一轮并投影事件。"""
        if harness.state is HarnessState.TERMINATED:
            yield encode(
                error_frame(message="session is terminated; start a new one", category="provider_crash")
            )
            return

        try:
            await harness.send(HarnessInput(text=text), mode=DeliveryMode.AUTO)
        except HarnessError as exc:
            yield encode(error_frame(message=self._mask(str(exc)), category="invalid_request"))
            return

        cursor = harness.events()
        completed = False
        try:
            async for event in cursor:
                frame = project_event(event)
                if frame is None:
                    continue
                yield encode(frame)
                if frame.is_complete:
                    completed = True
                    break
        finally:
            await cursor.aclose()

        if not completed:
            # 事件流在终态之前断了（子进程死了、实例被回收）。必须补一个收尾帧。
            yield encode(
                error_frame(
                    message="event stream ended before the turn completed",
                    category="provider_crash",
                )
            )


def _extract_text(body: Mapping[str, Any], params: Mapping[str, Any]) -> str:
    """从请求体里取用户文本。

    几个键都试一遍：不同渠道的归一化结果不完全一致，取不到就当空串，让大厨自己
    决定怎么应对，而不是在这里报错。
    """
    for source in (params, body):
        for key in ("query", "text", "content", "message", "prompt"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def _default_mask(text: str) -> str:
    """兜底脱敏：只截断。

    **这不是真正的脱敏**，部署方必须换成自己的实现。保留它是为了让竖切能跑，
    而不是因为它够用。
    """
    return text[:500]
