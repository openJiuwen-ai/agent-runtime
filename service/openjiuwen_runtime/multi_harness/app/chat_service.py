"""对外 HTTP 服务面：把会话层接成 gateway 能直接调的端点。

端点与线格式**全部按 gateway 的实际代码对齐**（逐个核对其路由表、响应解析和等待
条件），这样上层不用改一行就能调。

=========================================  ====================================================
``POST /chat/completions``                 对话，返 SSE
``POST /chat/{id}/actions/interrupt``      停止，返一帧 SSE（``chat.interrupt_result``）
``GET  /sessions/{id}/history[/stream]``   历史，JSON 或 SSE（``history.message``）
``POST /sessions``                         建会话；gateway 在第一次对话之前先调它
``GET  /sessions``、``GET|DELETE /sessions/{id}``、``POST …/actions/switch``
``GET  /events/stream``                    推送通道，首帧 ``gateway.push_ready``
=========================================  ====================================================

三条硬规矩，都来自 gateway 的实现：

- 一元响应必须是 ``{request_id, ok, data|error}`` 信封；``ok`` 缺省算失败。
- **不返回 5xx / 429**：gateway 见到就判定"这个副本坏了"并换一个重来。出错也回 200
  加失败信封（信封的拼装在 :mod:`..wire.envelope`，端点的包装在 :mod:`.server`）。
- 流式请求无论中途发生什么都要以一个 ``is_complete`` 的帧收尾，否则页面会一直转圈。

SSE 帧是 ``data: <json>\\n\\n``，帧体形状见 :mod:`..wire.chat_events`。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping

from ..contract.errors import HarnessError
from ..contract.protocol import DeliveryMode, HarnessInput
from ..contract.state import HarnessState
from ..host.journal import InMemoryJournal, Journal
from ..host.sessions import SessionCapacityError, SessionRegistry
from ..wire.chat_events import (
    PUSH_READY,
    ChatFrame,
    assistant_record,
    error_frame,
    history_done_frame,
    history_message_frame,
    interrupt_result_frame,
    project_event,
    queued_frame,
    user_record,
)
from .redaction import SecretRedactor

__all__ = ["ChatService", "Identity", "API_PREFIX", "sse_frame", "identity_from"]

API_PREFIX = "/api/v1"
logger = logging.getLogger(__name__)

#: 推送通道里多久没数据就发一条保活注释。
KEEPALIVE_SECONDS = 15.0

#: 一次最多回放多少条历史。
HISTORY_LIMIT = 200

#: 错误信息的长度上限。
_ERROR_CHARS = 600


def sse_frame(payload: Mapping[str, Any]) -> bytes:
    """按 SSE 编码一帧（已核对既有实现）。"""
    return ("data: " + json.dumps(dict(payload), ensure_ascii=False) + "\n\n").encode("utf-8")


@dataclass(frozen=True, slots=True)
class Identity:
    """一次调用是谁发的、发给哪个会话。"""

    request_id: str
    channel_id: str = "web"
    session_id: str = ""


def identity_from(
    headers: Mapping[str, str] | None, body: Mapping[str, Any] | None = None
) -> Identity:
    """从请求里取身份。

    **身份走请求头，请求体是纯业务参数。** 这是 gateway 侧组装器的约定（已核对
    其源码），不是我们自己定的。头缺失时回落到请求体里的同名键，curl 调试也能用。
    """
    head = {k.lower(): v for k, v in (headers or {}).items()}
    body = body or {}

    def pick(header_name: str, body_key: str, default: str = "") -> str:
        value = str(head.get(header_name) or "").strip()
        if value:
            return value
        return str(body.get(body_key) or "").strip() or default

    return Identity(
        request_id=pick("x-request-id", "request_id", "req-unknown"),
        channel_id=pick("x-channel-id", "channel_id", "web"),
        session_id=pick("x-session-id", "session_id"),
    )


@dataclass
class _TurnOutcome:
    """一轮跑到哪了。``answer`` 是这一轮的完整回答，``None`` 表示没有可回放的回答。"""

    answer: str | None = None
    #: 终态帧是否已经发出去。为假时对方就断了的话，这一轮还在跑。
    finished: bool = False


class ChatService:
    """把会话层接成对外的各个端点。

    Args:
        registry: 会话注册表。
        journal: 会话时间线，历史接口的数据来源。省略时用进程内的（重启即失）。
        mask: 外发文本的脱敏函数。错误信息可能来自子进程 stderr，那里会回显环境
            变量里的凭据，所以**每一帧**外发的文字都要过它。默认按本进程环境变量里
            像是凭据的值做替换。
        agent_id: 本进程服务的逻辑智能体，时间线按它分作用域。
    """

    def __init__(
        self,
        registry: SessionRegistry,
        *,
        journal: Journal | None = None,
        mask: Callable[[str], str] | None = None,
        agent_id: str = "multi-harness",
    ) -> None:
        self._registry = registry
        self._journal: Journal = journal if journal is not None else InMemoryJournal()
        self._mask = mask if mask is not None else SecretRedactor.from_environ()
        self._agent_id = agent_id
        self._push_queues: set[asyncio.Queue[dict[str, Any]]] = set()

    @property
    def journal(self) -> Journal:
        return self._journal

    # ---------- 健康 ----------

    def health(self) -> dict[str, Any]:
        """探针依据。``ok`` 必须为真：gateway 连接时就看这个字段。顺带把容量如实
        报出去，便于编排层对齐闸门。"""
        return {"ok": True, "capacity": self._registry.capacity()}

    # ---------- 推送通道 ----------

    async def events_stream(self) -> AsyncIterator[bytes]:
        """服务端推送通道。

        首帧必须是 ``gateway.push_ready``——不发它，gateway 会一直卡在等待就绪。
        """
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._push_queues.add(queue)
        try:
            yield sse_frame(PUSH_READY)
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_SECONDS)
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

    # ---------- 对话 ----------

    async def chat_stream(
        self,
        body: Mapping[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> AsyncIterator[bytes]:
        """一轮流式对话。

        同一会话的输入是串行的：前一轮还在跑时，这次请求排队等它结束。等待期间
        先告诉页面"已排队"，并定时发保活——中间层对"多久没收到数据"有上限。
        """
        ident = identity_from(headers, body)
        encode = self._encoder(ident)

        if not ident.session_id:
            yield encode(error_frame(message="session_id is required", category="invalid_request"))
            return

        try:
            entry = await self._registry.acquire(ident.session_id)
        except SessionCapacityError as exc:
            # 容量拒绝要可重试——上层编排会换一个副本。
            yield encode(error_frame(message=str(exc), category="rate_limited"))
            return
        except Exception as exc:  # noqa: BLE001 - 边界必须收敛
            logger.exception("session acquire failed for %s", ident.session_id)
            yield encode(error_frame(message=self._error(exc), category="provider_crash"))
            return

        text = _extract_text(body)
        outcome = _TurnOutcome()
        if entry.lock.locked():
            yield encode(queued_frame())
        async for keepalive in self._wait_turn_lock(entry.lock):
            yield keepalive

        async def on_answer(answer: str) -> None:
            await self._record(ident.session_id, assistant_record(self._mask(answer)))

        try:
            entry.touch()
            # 先记用户的话：这一轮哪怕崩了，历史上也看得到当时问了什么。
            await self._record(ident.session_id, user_record(self._mask(text)))
            try:
                async for chunk in self._run_turn(
                    entry.harness, text, encode, on_answer, outcome
                ):
                    yield chunk
            except Exception as exc:  # noqa: BLE001 - 边界必须收敛，流必须收尾
                logger.exception("turn failed for session %s", ident.session_id)
                yield encode(error_frame(message=self._error(exc), category="provider_crash"))
            entry.touch()
        finally:
            # 对方中途断开时这一轮还在跑。已经没人听它了，不停掉的话它会占着会话和
            # 子进程继续生成，下一句话还得排在它后面。
            if not outcome.finished:
                await self._abort_quietly(entry.harness)
            entry.lock.release()

    async def _wait_turn_lock(self, lock: asyncio.Lock) -> AsyncIterator[bytes]:
        """排队等锁，期间定时吐保活。"""
        waiter = asyncio.ensure_future(lock.acquire())
        try:
            while True:
                done, _ = await asyncio.wait({waiter}, timeout=KEEPALIVE_SECONDS)
                if done:
                    return
                yield b": keepalive\n\n"
        finally:
            if not waiter.done():
                # 调用方不等了（客户端断开）。必须撤回排队，否则它会替一个已经没人
                # 等的请求占住锁。
                waiter.cancel()

    async def _run_turn(
        self,
        harness: Any,
        text: str,
        encode: Callable[[ChatFrame], bytes],
        on_answer: Callable[[str], Awaitable[None]],
        outcome: _TurnOutcome,
    ) -> AsyncIterator[bytes]:
        """跑一轮并投影事件，直到终态。

        只读**这一轮**的事件：更早的轮次里没人看到底的残留事件不归这次请求。
        """
        if harness.state is HarnessState.TERMINATED:
            outcome.finished = True
            yield encode(
                error_frame(message="session is terminated; start a new one", category="provider_crash")
            )
            return

        try:
            receipt = await harness.send(HarnessInput(text=text), mode=DeliveryMode.AUTO)
        except HarnessError as exc:
            outcome.finished = True
            yield encode(error_frame(message=str(exc), category="invalid_request"))
            return

        stream = harness.turn_events(receipt.turn_id)
        completed = False
        try:
            async for event in stream:
                frame = project_event(event)
                if frame is None:
                    continue
                if frame.is_complete and frame.event_type == "chat.final":
                    outcome.answer = str(frame.payload.get("content") or "")
                    # 先写历史，再发收尾帧。对方一收到收尾帧就会关连接，写在它后面的
                    # 代码不会执行——历史里助手那一半就永远缺着。
                    await on_answer(outcome.answer)
                outcome.finished = frame.is_complete
                yield encode(frame)
                completed = frame.is_complete
                if completed:
                    break
        finally:
            await stream.aclose()

        if not completed:
            outcome.finished = True
            # 事件流在终态之前断了（实例被回收）。必须补一个收尾帧。
            yield encode(
                error_frame(
                    message="event stream ended before the turn completed",
                    category="provider_crash",
                )
            )

    @staticmethod
    async def _abort_quietly(harness: Any) -> None:
        try:
            if harness.state is HarnessState.RUNNING:
                await harness.abort()
        except Exception as exc:  # noqa: BLE001 - 清理路径不因失败中断
            logger.warning("abort after disconnect failed: %s", exc.__class__.__name__)

    # ---------- 停止 ----------

    async def interrupt_stream(
        self,
        session_id: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[bytes]:
        """停止当前这一轮。

        gateway 开着一条流等 ``chat.interrupt_result``，等到才算这次停止有了结果，
        所以哪怕无事可做也要回一帧。
        """
        ident = identity_from(headers, {**(body or {}), "session_id": session_id})
        encode = self._encoder(ident)

        entry = self._registry.get(session_id)
        if entry is None or entry.harness.state is HarnessState.TERMINATED:
            yield encode(interrupt_result_frame(session_id, success=True))
            return

        try:
            await entry.harness.abort()
        except Exception as exc:  # noqa: BLE001 - 边界必须收敛
            logger.warning("abort failed for session %s", session_id, exc_info=True)
            yield encode(
                interrupt_result_frame(session_id, success=False, error=self._error(exc))
            )
            return
        yield encode(interrupt_result_frame(session_id, success=True))

    # ---------- 历史 ----------

    async def history_stream(
        self,
        session_id: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> AsyncIterator[bytes]:
        """按 SSE 回放历史：每条记录一帧，最后一条是结束帧。"""
        ident = identity_from(headers, {"session_id": session_id})
        encode = self._encoder(ident)
        try:
            records = await self._journal.read(session_id, limit=HISTORY_LIMIT)
        except Exception as exc:  # noqa: BLE001 - 边界必须收敛
            logger.warning("history read failed for session %s", session_id, exc_info=True)
            yield encode(error_frame(message="history is unavailable", category="provider_crash"))
            return
        for record in records:
            yield encode(history_message_frame(record, session_id=session_id))
        yield encode(history_done_frame(session_id=session_id))

    async def history_data(self, session_id: str) -> dict[str, Any]:
        """按 JSON 回放历史。形状与 gateway 聚合 SSE 帧之后给出的一致。"""
        records = await self._journal.read(session_id, limit=HISTORY_LIMIT)
        return {
            "session_id": session_id,
            "messages": records,
            "total_pages": 1,
            "page_idx": 1,
        }

    # ---------- 会话管理 ----------

    async def session_metadata(self, session_id: str) -> dict[str, Any]:
        """会话元数据。只报确实知道的字段——本运行时不支持的特性不返回假值。"""
        summary = await self._journal.summary(session_id)
        entry = self._registry.get(session_id)
        data: dict[str, Any] = {
            "session_id": session_id,
            "work_mode": "work",
            "persist_session": True,
            "agent_id": self._agent_id,
            "in_memory": entry is not None,
        }
        if summary is not None:
            data.update(
                created_at=summary["created_at"],
                updated_at=summary["updated_at"],
                title=summary["title"],
                messages=summary["messages"],
            )
        return data

    async def session_list(self, *, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        """本运行时记得的会话。"""
        sessions = await self._journal.sessions(limit=limit, offset=offset)
        return {
            "sessions": sessions,
            "total": await self._journal.count(),
            "limit": limit,
            "offset": offset,
        }

    @staticmethod
    def session_switch_data(session_id: str, body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """切换会话。这里没有需要"切过去"的运行时状态，回一个确认即可。"""
        return {
            "session_id": session_id,
            "mode": str((body or {}).get("mode") or "work"),
            "switched": True,
            "moa_enabled": False,
        }

    async def delete_session(self, session_id: str) -> dict[str, Any]:
        """删除会话：放掉它占的子进程，并清掉它的历史。"""
        await self._registry.release(session_id)
        await self._journal.clear(session_id)
        return {"session_id": session_id, "deleted": True}

    # ---------- 内部 ----------

    def _encoder(self, ident: Identity) -> Callable[[ChatFrame], bytes]:
        sequence = 0

        def encode(frame: ChatFrame) -> bytes:
            nonlocal sequence
            sequence += 1
            return sse_frame(
                self._mask_frame(frame).to_wire(
                    request_id=ident.request_id,
                    channel_id=ident.channel_id,
                    sequence=sequence,
                    metadata={"session_id": ident.session_id} if ident.session_id else None,
                )
            )

        return encode

    def _mask_frame(self, frame: ChatFrame) -> ChatFrame:
        payload = dict(frame.payload)
        for key in ("content", "error", "current_task"):
            if isinstance(payload.get(key), str):
                payload[key] = self._mask(payload[key])
        return ChatFrame(frame.event_type, payload, frame.is_complete)

    def _error(self, exc: BaseException) -> str:
        return self._mask(f"{exc}")[:_ERROR_CHARS]

    async def _record(self, session_id: str, record: Mapping[str, Any]) -> None:
        """记一条时间线。失败只告警：历史回放是附属功能，不能反过来让这一轮失败。"""
        try:
            await self._journal.append(session_id, record)
        except Exception as exc:  # noqa: BLE001 - 附属功能的故障不外溢
            logger.warning(
                "journal append failed for session %s: %s", session_id, exc.__class__.__name__
            )


def _extract_text(body: Mapping[str, Any]) -> str:
    """从请求体里取用户文本。

    几个键都试一遍：不同渠道的归一化结果不完全一致，取不到就当空串，让大厨自己
    决定怎么应对，而不是在这里报错。
    """
    params = body.get("params") if isinstance(body.get("params"), Mapping) else {}
    for source in (params, body):
        for key in ("query", "text", "content", "message", "prompt"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""
