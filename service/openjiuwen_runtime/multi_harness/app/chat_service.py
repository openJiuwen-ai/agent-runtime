"""对外 HTTP 服务面：把会话层接成 gateway 能直接调的端点。

端点与线格式**全部按 gateway 的实际代码对齐**（逐个核对其路由表、响应解析和等待
条件），这样上层不用改一行就能调。

=========================================  ====================================================
``POST /chat/completions``                 对话，返 SSE
``POST /chat/{id}/actions/interrupt``      停止，返一帧 SSE（``chat.interrupt_result``）
``GET  /sessions/{id}/history[/stream]``   历史，JSON 或 SSE（``history.message``）
``POST /sessions``                         建会话；gateway 在第一次对话之前先调它
``GET  /sessions``、``GET|DELETE /sessions/{id}``、``POST …/actions/switch``
``GET  /projects``、``GET /projects/{id}/sessions`` 任务列表用的项目/会话列表
``GET  /events/stream``                    推送通道，首帧 ``gateway.push_ready``
=========================================  ====================================================

三条硬规矩，都来自 gateway 的实现：

- 一元响应必须是 ``{request_id, ok, data|error}`` 信封；``ok`` 缺省算失败。
- **不返回 5xx / 429**：gateway 见到就判定"这个副本坏了"并换一个重来。出错也回 200
  加失败信封（信封的拼装在 :mod:`..wire.envelope`，端点的包装在 :mod:`.server`）。
- 流式请求无论中途发生什么都要以一个 ``is_complete`` 的帧收尾，否则页面会一直转圈。

涉及会话的端点都按租户隔离：调用方（:mod:`.server`）先从请求头认出租户，再把
:class:`~.tenancy.Tenant` 传进来。会话表、等答复的审批、等接棒的插话和历史都按"租户加
会话 id"认，所以同一个会话 id 出现在两个租户下是两个互不相干的会话。

对话端点同时承担"插话"：请求体带 ``input_mode: "steer"`` 时，这句话并进正在执行的那
一轮，回执与通知的形状见 :func:`..wire.chat_events.runtime_accepted_frame`。

SSE 帧是 ``data: <json>\\n\\n``，帧体形状见 :mod:`..wire.chat_events`。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping, NamedTuple

from ..contract.card import Capability
from ..contract.errors import HarnessError, HarnessStateError
from ..contract.interactions import ApprovalDecision, ToolApprovalRequest
from ..contract.protocol import DeliveryMode, HarnessInput
from ..contract.state import HarnessState
from ..host.journal import InMemoryJournal, Journal
from ..host.sessions import SessionCapacityError, SessionRegistry
from ..wire.chat_events import (
    PUSH_READY,
    ChatFrame,
    ask_user_question_frame,
    assistant_record,
    error_frame,
    history_done_frame,
    history_message_frame,
    interrupt_result_frame,
    project_event,
    queued_frame,
    runtime_accepted_frame,
    user_record,
)
from .interaction_bridge import PendingInteraction, SessionInteractionBridge
from .redaction import SecretRedactor
from .tenancy import Tenant

__all__ = ["ChatService", "Identity", "API_PREFIX", "sse_frame", "identity_from"]

API_PREFIX = "/api/v1"
logger = logging.getLogger(__name__)

#: 推送通道里多久没数据就发一条保活注释。
KEEPALIVE_SECONDS = 15.0


def _finalize_frame(
    answer: str | None,
    *,
    phase_id: str,
    displayed_prefix: str = "",
    interrupted: bool | None = None,
) -> ChatFrame:
    """构建带 output_phase_id 的 chat.final，并剥离已显示前缀。

    三处产出 chat.final 的路径共用——正常终态、接棒队列被清空、事件流早断——
    保证边界路径与新契约一致：带 phase_id 归属，前缀不重发。``interrupted``
    为 None 时不写该字段（正常终态），非 None 时写出（中断补发）。
    """
    content = str(answer or "")
    if displayed_prefix and content.startswith(displayed_prefix):
        content = content[len(displayed_prefix):]
    payload: dict[str, Any] = {
        "content": content,
        "output_phase_id": phase_id,
        "reason": None,
    }
    if interrupted is not None:
        payload["interrupted"] = interrupted
    return ChatFrame("chat.final", payload, is_complete=True)

#: 一次最多回放多少条历史。
HISTORY_LIMIT = 200

#: 前端任务列表认的虚拟默认项目：不需要登记，所有会话都归到它名下。
DEFAULT_PROJECT_ID = "default"
DEFAULT_CODE_PROJECT_ID = "default_code"
DEFAULT_PROJECT_IDS = frozenset({DEFAULT_PROJECT_ID, DEFAULT_CODE_PROJECT_ID})
SUPPORTED_WORK_MODES = frozenset({"work", "code", "design"})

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


class _SessionRef(NamedTuple):
    """进程内认一个会话：租户加会话 id。对外的帧里只出现 ``session_id``。"""

    tenant: Tenant
    session_id: str


@dataclass
class _TurnOutcome:
    """一轮跑到哪了。``answer`` 是这一轮的完整回答，``None`` 表示没有可回放的回答。"""

    answer: str | None = None
    #: 终态帧是否已经发出去。为假时对方就断了的话，这一轮还在跑。
    finished: bool = False
    #: 因等待交互审批而挂起，当前 SSE 正常结束但不中止 harness 轮次。
    suspended: bool = False
    #: 这一轮的 turn_id（``_run_turn`` 拿到 receipt 后设）。客户端断开时
    #: ``chat_stream`` 的 finally 用它判断"还在跑的 turn 是不是我这条流的"，
    #: 避免误 abort 已经开始的新 turn。
    turn_id: str | None = None


@dataclass(slots=True)
class _SuspendedTurn:
    """因等待用户审批而暂挂的轮次流，等待下一次请求接管续流。"""

    turn_id: str
    stream: AsyncIterator[Any]
    event_task: asyncio.Task[Any]
    on_answer: Callable[[str], Awaitable[None]]
    pending: PendingInteraction
    #: Answer deltas already displayed on earlier approval-delimited streams.
    displayed_prefix: str = ""


def _epoch_seconds(value: Any) -> float | None:
    """ISO 8601 时间字符串 → Unix 秒；拿不到合法时间返回 ``None``。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _default_git_payload() -> dict[str, Any]:
    return {
        "enabled": False,
        "repo_root": "",
        "initialized_by_jiuwenswarm": False,
        "detected_at": 0,
        "status": "disabled",
        "branch": "",
        "error": "",
        "error_code": "",
        "hint": "",
        "is_dirty": False,
    }


def _default_project_payload(
    project_id: str, stats: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """默认项目信息，字段对齐 agentserver 的 ``project_info_payload``。"""
    stats = stats or {}
    return {
        "project_id": project_id,
        "name": "默认项目",
        "project_dir": "",
        "directories": [],
        "pinned": False,
        "pin_order": 0,
        "is_default": True,
        "hidden": False,
        "lifecycle_operation": None,
        "execution_blocked": False,
        "stop_pending": False,
        "work_mode": "code" if project_id == DEFAULT_CODE_PROJECT_ID else "work",
        "git": _default_git_payload(),
        "session_count": int(stats.get("session_count") or 0),
        "last_message_at": stats.get("last_message_at"),
        "last_user_message_at": stats.get("last_user_message_at"),
        "created_at": 0,
        "updated_at": 0,
    }


def _project_session_info(
    summary: Mapping[str, Any], *, cron_id: str = ""
) -> dict[str, Any]:
    """journal 会话摘要 → 前端任务列表认的 Session 字段（对齐 agentserver）。"""
    updated_at = _epoch_seconds(summary.get("updated_at"))
    return {
        "session_id": str(summary.get("session_id") or ""),
        "title": str(summary.get("title") or ""),
        "created_at": summary.get("created_at") or "",
        "updated_at": summary.get("updated_at") or "",
        "last_message_at": updated_at,
        "last_user_message_at": updated_at,
        "message_count": int(summary.get("messages") or 0),
        "mode": "agent",
        "type": "chat",
        "team_name": "",
        "agent_group_name": "",
        "pinned": False,
        "pin_order": 0,
        "project_dir": "",
        "project_id": DEFAULT_PROJECT_ID,
        "cron_id": cron_id,
        "model": "",
        "model_selection": None,
        "work_mode": "work",
        "history_path": "",
        "lifecycle_operation": None,
        "execution_blocked": False,
        "stop_pending": False,
        "last_turn_error": None,
        "metadata_corrupted": False,
    }


class ChatService:
    """把会话层接成对外的各个端点。

    Args:
        registry: 会话注册表。
        journal: 会话时间线，历史接口的数据来源。省略时用进程内的（重启即失）。
        mask: 外发文本的脱敏函数。错误信息可能来自子进程 stderr，那里会回显环境
            变量里的凭据，所以**每一帧**外发的文字都要过它。默认按本进程环境变量里
            像是凭据的值做替换。
        agent_id: 本进程服务的逻辑智能体。gateway 拿会话元数据里的这个字段当智能体身份
            的兜底，所以回报的是它本身，不是带租户键的那一个。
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
        self._bridges: dict[_SessionRef, SessionInteractionBridge] = {}
        self._suspended: dict[_SessionRef, _SuspendedTurn] = {}
        #: 伪插话（steer_merged=False）的待回落轮次：插话文本按到达顺序排队，由
        #: **正在跑那一轮的请求**（父请求）在自己那条流上接棒提交。正文必须出在父流
        #: ——前端只渲染父流，插话请求自己的流它不画（线上缺陷实测）。
        self._steer_followups: dict[_SessionRef, asyncio.Queue[str]] = {}
        #: cron 会话的 job_id。session.create 时存入，session_metadata /
        #: session_list 回显——网关 /sessions/{id}/live 靠 data.cron_id
        #: 判定是否走 cron_live_bus，前端靠它决定是否订阅实时流。
        self._cron_ids: dict[_SessionRef, str] = {}

    @property
    def journal(self) -> Journal:
        return self._journal

    def interaction_handler_for(self, tenant: Tenant, session_id: str) -> SessionInteractionBridge:
        key = _SessionRef(tenant, session_id)
        bridge = self._bridges.get(key)
        if bridge is None:
            bridge = SessionInteractionBridge()
            self._bridges[key] = bridge
        return bridge

    async def close(self) -> None:
        """关闭服务前清理所有挂起的审批与事件流。"""
        for key in list(self._suspended):
            await self._discard_suspended(key, reason="service_shutdown")
        for bridge in list(self._bridges.values()):
            bridge.abort_pending("service_shutdown")
        self._bridges.clear()
        self._steer_followups.clear()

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
        tenant: Tenant,
    ) -> AsyncIterator[bytes]:
        """一轮流式对话。

        同一会话的输入是串行的：前一轮还在跑时，这次请求排队等它结束。等待期间
        先告诉页面"已排队"，并定时发保活——中间层对"多久没收到数据"有上限。

        Args:
            tenant: 这次调用属于哪个租户，由调用方从请求头认出来。
        """
        ident = identity_from(headers, body)
        encode = self._encoder(ident)

        if not ident.session_id:
            yield encode(error_frame(message="session_id is required", category="invalid_request"))
            return
        ref = _SessionRef(tenant, ident.session_id)

        text = _extract_text(body)
        is_answer = _is_permission_answer(body, text)
        wants_steer = _wants_steer(body)
        # 预写用户消息：harness 初始化要几秒，前端在那之前就拉了 history，
        # 拿不到用户消息 → 用户输入气泡不显示。不是审批答复、也不是插话的消息，
        # 在 acquire 之前先落盘。
        prewritten_user_record = not is_answer and not wants_steer
        if prewritten_user_record:
            await self._record(ref, user_record(self._mask(text)))

        try:
            entry = await self._registry.acquire(ref.session_id, scope=ref.tenant)
        except SessionCapacityError as exc:
            # 容量拒绝要可重试——上层编排会换一个副本。
            yield encode(error_frame(message=str(exc), category="rate_limited"))
            return
        except Exception as exc:  # noqa: BLE001 - 边界必须收敛
            logger.exception("session acquire failed for %s", ref.session_id)
            yield encode(error_frame(message=self._error(exc), category="provider_crash"))
            return

        # 明确要求插话、harness 又支持：并进正在执行的那一轮，不排队。其余情形
        # （会话空闲、这一轮刚好结束、harness 不支持）都按普通新消息走下面的路，
        # 与 agentserver 一致：排到下一轮，照常得到回答。审批答复永远不算插话。
        # 一轮挂起等待审批时会话锁是放开的，这时的插话请求同样走下面的路：按上游的
        # 规则，新消息取代挂起的那一轮。
        if not is_answer and wants_steer and entry.harness.card.supports(Capability.STEER):
            steered = False
            merged = True
            if entry.lock.locked():
                try:
                    entry.touch()
                    receipt = await entry.harness.send(
                        HarnessInput(text=text, request_id=ident.request_id),
                        mode=DeliveryMode.STEER,
                    )
                    steered = True
                    merged = receipt.steer_merged
                except HarnessStateError:
                    pass  # 这一轮在 provider 接手之前结束了
                except Exception as exc:  # noqa: BLE001 - 边界必须收敛，流必须收尾
                    logger.warning("steer failed for session %s", ref.session_id, exc_info=True)
                    yield encode(error_frame(message=self._error(exc), category="provider_crash"))
                    return
            if steered:
                # 两种插话对前端的形状完全一致（契约见 :func:`runtime_accepted_frame`）：
                # 本请求只回一帧回执，**正文一律由正在跑的那条流（父请求）输出**——
                # 前端只渲染父流的正文，插话请求自己的流它不画。
                # - 真插话（codex）：这句话已并进当前轮的模型上文，历史在这里落账，
                #   回复随当前轮的终态出在父流上。
                # - 伪插话（claudecode）：provider 打断了当前轮、没收下这句话（回执
                #   steer_merged=False）。把它登记为父请求的**待回落轮次**：父请求在
                #   当前轮终态后接棒提交（见下面的链式循环），回复仍出在父流上。若让
                #   插话请求自己跑回落轮，回复会发到一条前端不渲染的流上——线上实测
                #   用户完全看不到任何输出。
                if merged:
                    await self._record(ref, user_record(self._mask(text)))
                else:
                    self._steer_followups.setdefault(ref, asyncio.Queue()).put_nowait(text)
                yield encode(runtime_accepted_frame(request_id=ident.request_id))
                return

        outcome = _TurnOutcome()
        if entry.lock.locked():
            yield encode(queued_frame())
        async for keepalive in self._wait_turn_lock(entry.lock):
            yield keepalive

        async def on_answer(answer: str) -> None:
            await self._record(ref, assistant_record(self._mask(answer)))

        bridge = self.interaction_handler_for(ref.tenant, ref.session_id)
        try:
            entry.touch()
            if is_answer:
                async for chunk in self._resume_approval(
                    ref, entry.harness, body, bridge, encode, outcome
                ):
                    yield chunk
            else:
                if ref in self._suspended:
                    await self._discard_suspended(ref, reason="superseded by new query")
                    await self._abort_quietly(entry.harness)
                # 先记用户的话：这一轮哪怕崩了，历史上也看得到当时问了什么。
                # （非插话、非审批的消息已在 acquire 之前预写，这里不重复。）
                if not prewritten_user_record:
                    await self._record(ref, user_record(self._mask(text)))
                try:
                    # 链式回落：伪插话把话登记进待回落队列（见上面的 steer 分支）。
                    # 每一轮跑到终态时若队列里还有插话，_drive_turn 会吞掉这一轮的
                    # 终态帧，由 _chain_followups 接着把插话提交为新轮——回复连续地
                    # 出在同一条流上，直到队列空了才以最后一轮的终态帧收尾。
                    async for chunk in self._run_turn(
                        ref, entry.harness, text, bridge, encode, on_answer, outcome
                    ):
                        yield chunk
                    async for chunk in self._chain_followups(
                        ref, entry.harness, bridge, encode, on_answer, outcome,
                    ):
                        yield chunk
                except Exception as exc:  # noqa: BLE001 - 边界必须收敛，流必须收尾
                    logger.exception("turn failed for session %s", ref.session_id)
                    outcome.finished = True
                    yield encode(error_frame(message=self._error(exc), category="provider_crash"))
            entry.touch()
        finally:
            # 对方中途断开时这一轮还在跑。挂起等审批时不能停掉它。
            if not outcome.finished and not outcome.suspended:
                bridge.abort_pending("client_disconnected")
                dropped = self._drop_followups(ref)
                if dropped:
                    logger.warning(
                        "dropped %d steer followup(s) for session %s: client disconnected",
                        dropped,
                        ref.session_id,
                    )
                await self._abort_quietly(entry.harness, outcome.turn_id)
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
        ref: _SessionRef,
        harness: Any,
        text: str,
        bridge: SessionInteractionBridge,
        encode: Callable[[ChatFrame], bytes],
        on_answer: Callable[[str], Awaitable[None]],
        outcome: _TurnOutcome,
        *,
        displayed_prefix: str = "",
    ) -> AsyncIterator[bytes]:
        """跑一轮并投影事件，直到终态或因交互审批挂起。

        只读**这一轮**的事件：更早的轮次里没人看到底的残留事件不归这次请求。中途
        并进来的插话也在这条流里通知出去，所以要带上会话。
        """
        if harness.state is HarnessState.TERMINATED:
            outcome.finished = True
            yield encode(
                error_frame(message="session is terminated; start a new one", category="provider_crash")
            )
            return

        try:
            receipt = await harness.send(HarnessInput(text=text), mode=DeliveryMode.AUTO)
            outcome.turn_id = receipt.turn_id
        except HarnessError as exc:
            outcome.finished = True
            yield encode(error_frame(message=str(exc), category="invalid_request"))
            return

        stream = harness.turn_events(receipt.turn_id)
        async for chunk in self._drive_turn(
            ref, receipt.turn_id, stream, bridge, encode, on_answer, outcome,
            displayed_prefix=displayed_prefix,
        ):
            yield chunk

    async def _resume_approval(
        self,
        ref: _SessionRef,
        harness: Any,
        body: Mapping[str, Any],
        bridge: SessionInteractionBridge,
        encode: Callable[[ChatFrame], bytes],
        outcome: _TurnOutcome,
    ) -> AsyncIterator[bytes]:
        suspended = self._suspended.pop(ref, None)
        if suspended is None:
            outcome.finished = True
            yield encode(
                error_frame(message="no pending approval for this session", category="invalid_request")
            )
            return

        req_id, card_id, decision, reason = _parse_approval_answer(body)
        if not bridge.resolve(
            request_id=req_id, card_id=card_id, decision=decision, reason=reason
        ):
            self._suspended[ref] = suspended
            outcome.suspended = True
            yield encode(
                error_frame(
                    message="approval request_id/card_id mismatch", category="invalid_request"
                )
            )
            return

        try:
            async for chunk in self._drive_turn(
                ref,
                suspended.turn_id,
                suspended.stream,
                bridge,
                encode,
                suspended.on_answer,
                outcome,
                initial_event_task=suspended.event_task,
                displayed_prefix=suspended.displayed_prefix,
            ):
                yield chunk
        except Exception as exc:  # noqa: BLE001 - 边界必须收敛，流必须收尾
            logger.exception("resumed turn failed for session %s", ref.session_id)
            outcome.finished = True
            yield encode(error_frame(message=self._error(exc), category="provider_crash"))
            return
        # 挂起的轮次收尾后，同样要接棒待回落插话（与 chat_stream 的链式回落一致）：
        # 插话可能在恢复驱动的期间登记进来，其回答继续出在本请求这条流上。
        async for chunk in self._chain_followups(
            ref, harness, bridge, encode, suspended.on_answer, outcome,
            displayed_prefix=suspended.displayed_prefix,
        ):
            yield chunk

    def _peek_followup(self, ref: _SessionRef) -> bool:
        """是否还有待回落插话等着接棒（只看不取）。"""
        queue = self._steer_followups.get(ref)
        return queue is not None and not queue.empty()

    async def _take_followup(self, ref: _SessionRef) -> str | None:
        """取一条待回落插话；没有了返回 ``None``。"""
        queue = self._steer_followups.get(ref)
        if queue is None or queue.empty():
            return None
        return await queue.get()

    def _drop_followups(self, ref: _SessionRef) -> int:
        """清空某会话的待回落插话（轮次已中止，插话无处接棒），返回丢弃条数。"""
        queue = self._steer_followups.pop(ref, None)
        if queue is None:
            return 0
        return queue.qsize()

    async def _chain_followups(
        self,
        ref: _SessionRef,
        harness: Any,
        bridge: SessionInteractionBridge,
        encode: Callable[[ChatFrame], bytes],
        on_answer: Callable[[str], Awaitable[None]],
        outcome: _TurnOutcome,
        *,
        displayed_prefix: str = "",
    ) -> AsyncIterator[bytes]:
        """接棒提交待回落插话，直到队列空或再次挂起。

        前一轮的终态帧已被 :meth:`_drive_turn` 吞掉（见其中的 ``swallowed`` 分支），
        这里把插话逐条提交成新轮，回复继续出在**调用方那条流**上。最后以最后一轮
        的终态帧收尾；队列被并发清空（如用户按了停止）时补一帧"已中断"收尾。

        每轮各自持有 phase_id 与 displayed_prefix：接棒的新轮回复归到新阶段，
        已显示前缀不重发。被并发清空时用累积前缀剥离后补发终态帧。
        """
        prefix = displayed_prefix
        while not outcome.finished and not outcome.suspended:
            followup = await self._take_followup(ref)
            if followup is None:
                outcome.finished = True
                yield encode(_finalize_frame(
                    outcome.answer,
                    phase_id=f"phase-{uuid.uuid4().hex}",
                    displayed_prefix=prefix,
                    interrupted=True,
                ))
                return
            await self._record(ref, user_record(self._mask(followup)))
            entry = self._registry.get(ref.session_id, scope=ref.tenant)
            if entry is not None:
                entry.touch()
            try:
                async for chunk in self._run_turn(
                    ref, harness, followup, bridge, encode, on_answer, outcome,
                    displayed_prefix=prefix,
                ):
                    yield chunk
            except Exception as exc:  # noqa: BLE001 - 边界必须收敛，流必须收尾
                logger.exception("follow-up turn failed for session %s", ref.session_id)
                outcome.finished = True
                yield encode(error_frame(message=self._error(exc), category="provider_crash"))
                return
            # 下一轮接棒时把本轮完整回答累积进前缀，避免重发。
            if outcome.answer:
                prefix = prefix + outcome.answer

    async def _drive_turn(
        self,
        ref: _SessionRef,
        turn_id: str,
        stream: AsyncIterator[Any],
        bridge: SessionInteractionBridge,
        encode: Callable[[ChatFrame], bytes],
        on_answer: Callable[[str], Awaitable[None]],
        outcome: _TurnOutcome,
        *,
        initial_event_task: asyncio.Task[Any] | None = None,
        displayed_prefix: str = "",
    ) -> AsyncIterator[bytes]:
        """驱动事件流与交互桥接竞速，直到终态或挂起等待审批。"""
        completed = False
        swallowed = False
        segment_answer = ""
        phase_id = f"phase-{uuid.uuid4().hex}"
        phase_pending = True
        applied_input_ids: list[str] = []
        prompt_task: asyncio.Task[PendingInteraction] = asyncio.create_task(bridge.next_prompt())
        event_task: asyncio.Task[Any] | None = initial_event_task
        try:
            while True:
                if event_task is None:
                    event_task = asyncio.create_task(anext(stream))
                done, _ = await asyncio.wait(
                    {event_task, prompt_task},
                    timeout=KEEPALIVE_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    yield b": keepalive\n\n"
                    continue

                if event_task in done:
                    try:
                        event = event_task.result()
                    except StopAsyncIteration:
                        event_task = None
                        break
                    finally:
                        event_task = None
                    frame = project_event(event, session_id=ref.session_id)
                    if frame is None:
                        continue
                    if frame.event_type == "chat.input_received":
                        applied_input_ids.append(str(frame.payload["input_request_id"]))
                        phase_id = f"phase-{uuid.uuid4().hex}"
                        phase_pending = True
                    else:
                        if phase_pending:
                            yield encode(ChatFrame("chat.output_phase", {
                                "session_id": ref.session_id,
                                "output_phase_id": phase_id,
                                "applied_input_ids": applied_input_ids,
                                "timestamp": int(time.time() * 1000),
                            }))
                            phase_pending = False
                            applied_input_ids = []
                        frame = ChatFrame(frame.event_type,
                                          {**frame.payload, "output_phase_id": phase_id},
                                          is_complete=frame.is_complete)
                    if frame.event_type == "chat.delta":
                        segment_answer += str(frame.payload.get("content") or "")
                    if frame.is_complete and frame.event_type == "chat.final":
                        outcome.answer = str(frame.payload.get("content") or "")
                        # 先写历史，再发收尾帧。对方一收到收尾帧就会关连接，写在它后面的
                        # 代码不会执行——历史里助手那一半就永远缺着。
                        await on_answer(outcome.answer)
                        # 保留原 frame 字段（含 interrupted 等中断标记），只剥离已显示
                        # 前缀。output_phase_id 已由上面的分支附上。
                        if displayed_prefix and outcome.answer.startswith(displayed_prefix):
                            frame = ChatFrame(
                                frame.event_type,
                                {**frame.payload, "content": outcome.answer[len(displayed_prefix):]},
                                is_complete=frame.is_complete,
                            )
                    if frame.is_complete and self._peek_followup(ref):
                        # 伪插话接棒（claudecode）：这一轮被打断收尾了，但用户已插话要
                        # 另起一轮。吞掉本轮终态帧（不发 is_complete，本流不收尾），
                        # 由调用方的链式循环把插话提交为下一轮，回复继续出在本流上。
                        outcome.finished = False
                        swallowed = True
                        break
                    outcome.finished = frame.is_complete
                    yield encode(frame)
                    completed = frame.is_complete
                    if completed:
                        break
                    continue

                if prompt_task in done:
                    pending = prompt_task.result()
                    if pending.future.done():
                        # 已被取消/已答复过的交互又从队列里冒出来（cancel 与取队的
                        # 竞态）。它的 future 永远等不到新答复，挂上去就是死卡——跳过，
                        # 继续等真正的下一个交互。
                        prompt_task = asyncio.create_task(bridge.next_prompt())
                        continue
                    if isinstance(pending.request, ToolApprovalRequest):
                        self._suspended[ref] = _SuspendedTurn(
                            turn_id=turn_id,
                            stream=stream,
                            event_task=event_task,
                            on_answer=on_answer,
                            pending=pending,
                            displayed_prefix=displayed_prefix + segment_answer,
                        )
                        outcome.suspended = True
                        yield encode(
                            ask_user_question_frame(
                                pending.request,
                                interrupt_id=pending.interrupt_id,
                                card_id=pending.card_id,
                            )
                        )
                        return
                    prompt_task = asyncio.create_task(bridge.next_prompt())
        finally:
            if not prompt_task.done():
                prompt_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await prompt_task
            if not outcome.suspended:
                if event_task is not None and not event_task.done():
                    event_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                        await event_task
                await stream.aclose()

        if not completed and not outcome.suspended:
            if self._peek_followup(ref):
                # 终态帧已被吞（伪插话接棒），或流在终态前结束且插话还在排队。
                # 不在这里收尾——调用方的链式循环会接着提交插话。
                return
            outcome.finished = True
            if swallowed:
                # 吞了终态之后接棒队列被并发清空了（如用户按了停止）：这轮的终态
                # 还得补上，本流必须以 is_complete 收尾。phase_id 与前缀剥离
                # 与正常终态分支一致。
                yield encode(_finalize_frame(
                    outcome.answer,
                    phase_id=phase_id,
                    displayed_prefix=displayed_prefix,
                    interrupted=True,
                ))
                return
            # 事件流在终态之前断了（实例被回收）。必须补一个收尾帧。
            yield encode(
                error_frame(
                    message="event stream ended before the turn completed",
                    category="provider_crash",
                )
            )

    async def _discard_suspended(self, ref: _SessionRef, *, reason: str) -> None:
        suspended = self._suspended.pop(ref, None)
        bridge = self._bridges.get(ref)
        if bridge is not None:
            bridge.abort_pending(reason)
        if suspended is not None:
            if not suspended.event_task.done():
                suspended.event_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                    await suspended.event_task
            with contextlib.suppress(Exception):
                await suspended.stream.aclose()

    @staticmethod
    async def _abort_quietly(harness: Any, turn_id: str | None = None) -> None:
        try:
            if harness.state is HarnessState.RUNNING:
                # 客户端断开时只应停掉"这条流的 turn"。async generator 的 finally
                # 可能在 turn 已结束、新 turn 已开始后才跑（GeneratorExit 延迟注入），
                # 此时 ``abort()`` 中断的是新 turn——用 turn_id 比对挡掉。
                if turn_id is not None:
                    active_id_getter = getattr(harness, "active_turn_id", None)
                    if callable(active_id_getter) and active_id_getter() != turn_id:
                        return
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
        tenant: Tenant,
    ) -> AsyncIterator[bytes]:
        """停止当前这一轮。

        gateway 开着一条流等 ``chat.interrupt_result``，等到才算这次停止有了结果，
        所以哪怕无事可做也要回一帧。
        """
        ident = identity_from(headers, {**(body or {}), "session_id": session_id})
        encode = self._encoder(ident)
        ref = _SessionRef(tenant, session_id)

        await self._discard_suspended(ref, reason="turn_aborted")
        entry = self._registry.get(session_id, scope=tenant)
        if entry is None or entry.harness.state is HarnessState.TERMINATED:
            self._drop_followups(ref)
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
        # 用户按了停止：排队等接棒的插话也一并作废，否则停止后还会跑出插话的回答。
        dropped = self._drop_followups(ref)
        if dropped:
            logger.warning("dropped %d steer followup(s) for session %s: turn aborted", dropped, session_id)
        yield encode(interrupt_result_frame(session_id, success=True))

    # ---------- 历史 ----------


    async def interrupt_data(
        self,
        session_id: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: Mapping[str, Any] | None = None,
        tenant: Tenant,
    ) -> dict[str, Any]:
        """停止当前这一轮，按 JSON 返回。

        与 :meth:`interrupt_stream` 做的是同一件事，只是把结果收成一个 dict：gateway
        用 ``use_sse=False`` 调用时等的是 ``{request_id, ok, data}`` 信封（由 ``server.py``
        包），``data`` 的形状与 agentserver 的一致——gateway 据此判断这次停止是否成功::

            {"event_type": "chat.interrupt_result", "session_id": ..., "success": ..., "todos": []}
        """
        entry = self._registry.get(session_id, scope=tenant)
        if entry is None or entry.harness.state is HarnessState.TERMINATED:
            self._drop_followups(_SessionRef(tenant, session_id))
            return {
                "event_type": "chat.interrupt_result",
                "session_id": session_id,
                "success": True,
                "todos": [],
            }
        try:
            await entry.harness.abort()
        except Exception as exc:  # noqa: BLE001 - 边界必须收敛
            logger.warning("abort failed for session %s", session_id, exc_info=True)
            return {
                "event_type": "chat.interrupt_result",
                "session_id": session_id,
                "success": False,
                "todos": [],
                "error": self._error(exc),
            }
        # 与 interrupt_stream 一致：停止时作废排队中的待回落插话。
        self._drop_followups(_SessionRef(tenant, session_id))
        return {
            "event_type": "chat.interrupt_result",
            "session_id": session_id,
            "success": True,
            "todos": [],
        }

    async def history_stream(
        self,
        session_id: str,
        *,
        headers: Mapping[str, str] | None = None,
        cursor: str | None = None,
        tenant: Tenant,
    ) -> AsyncIterator[bytes]:
        """按 SSE 回放历史：每条记录一帧，最后一条是结束帧。

        ``cursor`` 原样回显在每帧里：Web 前端按请求游标过滤帧，首页发 null。
        本运行时一次返回全部记录，不分页。
        """
        ident = identity_from(headers, {"session_id": session_id})
        encode = self._encoder(ident)
        try:
            records = await self._journal.read(
                session_id, agent_id=tenant.agent_id, limit=HISTORY_LIMIT
            )
        except Exception as exc:  # noqa: BLE001 - 边界必须收敛
            logger.warning("history read failed for session %s", session_id, exc_info=True)
            yield encode(error_frame(message="history is unavailable", category="provider_crash"))
            return
        for record in records:
            yield encode(history_message_frame(record, session_id=session_id, cursor=cursor))
        yield encode(history_done_frame(session_id=session_id, cursor=cursor))

    async def history_data(self, session_id: str, *, tenant: Tenant) -> dict[str, Any]:
        """按 JSON 回放历史。形状与 gateway 聚合 SSE 帧之后给出的一致。"""
        records = await self._journal.read(
            session_id, agent_id=tenant.agent_id, limit=HISTORY_LIMIT
        )
        return {
            "session_id": session_id,
            "messages": records,
            "total_pages": 1,
            "page_idx": 1,
        }

    # ---------- 会话管理 ----------

    def remember_cron_id(self, session_id: str, cron_id: str, *, tenant: Tenant) -> None:
        """记录 cron 会话的 job_id，供 session_metadata / session_list 回显。"""
        if cron_id:
            self._cron_ids[_SessionRef(tenant, session_id)] = cron_id

    async def session_metadata(self, session_id: str, *, tenant: Tenant) -> dict[str, Any]:
        """会话元数据。只报确实知道的字段——本运行时不支持的特性不返回假值。"""
        summary = await self._journal.summary(session_id, agent_id=tenant.agent_id)
        entry = self._registry.get(session_id, scope=tenant)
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
        cron_id = self._cron_ids.get(_SessionRef(tenant, session_id))
        if cron_id:
            data["cron_id"] = cron_id
        return data

    async def session_list(
        self, *, limit: int = 20, offset: int = 0, tenant: Tenant
    ) -> dict[str, Any]:
        """本租户在这个运行时里的会话。"""
        sessions = await self._journal.sessions(agent_id=tenant.agent_id, limit=limit, offset=offset)
        for session in sessions:
            cron_id = self._cron_ids.get(_SessionRef(tenant, session.get("session_id", "")))
            if cron_id:
                session["cron_id"] = cron_id
        return {
            "sessions": sessions,
            "total": await self._journal.count(agent_id=tenant.agent_id),
            "limit": limit,
            "offset": offset,
        }

    async def _all_session_summaries(self, tenant: Tenant) -> list[dict[str, Any]]:
        """本租户的全部会话摘要，最近有记录的在最前。分页拉取，避免一次取太多。"""
        summaries: list[dict[str, Any]] = []
        page_size = 200
        offset = 0
        while True:
            batch = await self._journal.sessions(
                agent_id=tenant.agent_id, limit=page_size, offset=offset
            )
            if not batch:
                break
            summaries.extend(batch)
            if len(batch) < page_size:
                break
            offset += len(batch)
        return summaries

    async def project_list(
        self,
        *,
        filter_value: str = "all",
        work_mode: str | None = None,
        tenant: Tenant,
    ) -> dict[str, Any]:
        """前端任务列表用的项目列表。

        本运行时没有用户自建项目，只返回按 ``work_mode`` 生成的虚拟默认项目
        （``work`` -> ``default``，``code`` -> ``default_code``）；字段形状与
        agentserver 的 ``project.list`` 保持一致，前端不用区分运行时。
        """
        if filter_value == "pinned":
            return {"projects": []}

        summaries = await self._all_session_summaries(tenant)
        stats: dict[str, Any] = {
            "session_count": 0,
            "last_message_at": None,
            "last_user_message_at": None,
        }
        for summary in summaries:
            session_id = str(summary.get("session_id") or "")
            if self._cron_ids.get(_SessionRef(tenant, session_id)):
                continue
            stats["session_count"] += 1
            updated_at = _epoch_seconds(summary.get("updated_at"))
            if updated_at is not None:
                for key in ("last_message_at", "last_user_message_at"):
                    previous = stats[key]
                    if previous is None or updated_at > previous:
                        stats[key] = updated_at

        default_ids: list[str] = []
        # 本运行时没有 design 会话；design 模式返回空项目列表，由前端合成空默认项目，
        # 避免出现「项目有会话数、点进去却是空列表」的矛盾（与 project_sessions 一致）。
        if work_mode in (None, "work"):
            default_ids.append(DEFAULT_PROJECT_ID)
        if work_mode in (None, "code"):
            default_ids.append(DEFAULT_CODE_PROJECT_ID)
        return {
            "projects": [
                _default_project_payload(
                    project_id, stats if project_id == DEFAULT_PROJECT_ID else None
                )
                for project_id in default_ids
            ]
        }

    async def project_sessions(
        self,
        *,
        project_id: str,
        limit: int | None = None,
        offset: int = 0,
        work_mode: str | None = None,
        tenant: Tenant,
    ) -> dict[str, Any]:
        """默认项目下的普通会话（不含 cron 会话），最近更新的在前。"""
        if project_id != DEFAULT_PROJECT_ID:
            # 本运行时所有会话都按工作模式默认项目归类，code 默认项目下没有会话。
            return {"sessions": [], "total": 0}
        if work_mode is not None and work_mode != "work":
            # 所有会话的 work_mode 固定为 work；code/design 下没有会话。
            return {"sessions": [], "total": 0}

        summaries = await self._all_session_summaries(tenant)
        matched = [
            summary
            for summary in summaries
            if not self._cron_ids.get(
                _SessionRef(tenant, str(summary.get("session_id") or ""))
            )
        ]
        matched.sort(
            key=lambda item: (
                _epoch_seconds(item.get("updated_at")) or 0.0,
                str(item.get("session_id") or ""),
            ),
            reverse=True,
        )
        total = len(matched)
        page = matched[offset: offset + limit] if limit is not None else matched[offset:]
        return {
            "sessions": [_project_session_info(summary) for summary in page],
            "total": total,
        }

    def pinned_sessions(self) -> dict[str, Any]:
        """本运行时不支持会话置顶，置顶区返回空列表。"""
        return {"sessions": []}

    async def project_cron_sessions(
        self,
        *,
        project_id: str,
        cron_id: str = "",
        limit: int | None = None,
        offset: int = 0,
        tenant: Tenant,
    ) -> dict[str, Any]:
        """某个定时任务触发过的会话；按 session.create 时记下的 cron_id 归属。"""
        matched: list[tuple[dict[str, Any], str]] = []
        if project_id == DEFAULT_PROJECT_ID:
            # 先对共享字典做快照，避免后续 await 期间其它请求增删 cron 会话时
            # 触发 dictionary changed size during iteration。
            wanted = {
                ref.session_id: remembered
                for ref, remembered in list(self._cron_ids.items())
                if ref.tenant == tenant and (not cron_id or remembered == cron_id)
            }
            if wanted:
                # 一次分页取回本租户会话摘要，避免按 cron 会话逐个 N+1 查询。
                for summary in await self._all_session_summaries(tenant):
                    session_id = str(summary.get("session_id") or "")
                    remembered = wanted.get(session_id)
                    if remembered is not None:
                        matched.append((summary, remembered))
        matched.sort(
            key=lambda item: (
                _epoch_seconds(item[0].get("updated_at")) or 0.0,
                str(item[0].get("session_id") or ""),
            ),
            reverse=True,
        )
        total = len(matched)
        page = matched[offset: offset + limit] if limit is not None else matched[offset:]
        return {
            "sessions": [
                _project_session_info(summary, cron_id=remembered)
                for summary, remembered in page
            ],
            "total": total,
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

    async def delete_session(self, session_id: str, *, tenant: Tenant) -> dict[str, Any]:
        """删除会话：放掉它占的子进程，并清掉它的历史。"""
        ref = _SessionRef(tenant, session_id)
        await self._discard_suspended(ref, reason="session_deleted")
        self._bridges.pop(ref, None)
        self._steer_followups.pop(ref, None)
        self._cron_ids.pop(ref, None)
        await self._registry.release(session_id, scope=tenant)
        await self._journal.clear(session_id, agent_id=tenant.agent_id)
        return {"session_id": session_id, "deleted": True}

    # ---------- 内部 ----------

    def _encoder(self, ident: Identity) -> Callable[[ChatFrame], bytes]:
        sequence = 0

        def encode(frame: ChatFrame) -> bytes:
            nonlocal sequence
            sequence += 1
            if frame.event_type.startswith("chat."):
                frame = ChatFrame(
                    frame.event_type,
                    {**frame.payload, "output_order": {
                        "request_id": ident.request_id, "sequence": sequence,
                    }},
                    is_complete=frame.is_complete,
                )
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
        if isinstance(payload.get("questions"), list):
            masked_questions = []
            for item in payload["questions"]:
                if not isinstance(item, Mapping):
                    masked_questions.append(item)
                    continue
                q = dict(item)
                for qkey in ("header", "question"):
                    if isinstance(q.get(qkey), str):
                        q[qkey] = self._mask(q[qkey])
                if isinstance(q.get("tool_args"), Mapping):
                    q["tool_args"] = self._mask_value(q["tool_args"])
                masked_questions.append(q)
            payload["questions"] = masked_questions
        return ChatFrame(frame.event_type, payload, frame.is_complete)

    def _mask_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._mask(value)
        if isinstance(value, Mapping):
            return {k: self._mask_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._mask_value(v) for v in value]
        return value

    def _error(self, exc: BaseException) -> str:
        return self._mask(f"{exc}")[:_ERROR_CHARS]

    async def _record(self, ref: _SessionRef, record: Mapping[str, Any]) -> None:
        """记一条时间线。失败只告警：历史回放是附属功能，不能反过来让这一轮失败。"""
        try:
            await self._journal.append(ref.session_id, record, agent_id=ref.tenant.agent_id)
        except Exception as exc:  # noqa: BLE001 - 附属功能的故障不外溢
            logger.warning(
                "journal append failed for session %s: %s",
                ref.session_id,
                exc.__class__.__name__,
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


def _is_permission_answer(body: Mapping[str, Any], text: str) -> bool:
    params = body.get("params") if isinstance(body.get("params"), Mapping) else {}
    source = str(params.get("source") or body.get("source") or "").strip()
    if source == "permission_interrupt":
        return True
    answers = params.get("answers") if isinstance(params.get("answers"), list) else body.get("answers")
    return not text and isinstance(answers, list) and len(answers) > 0


def _parse_approval_answer(
    body: Mapping[str, Any],
) -> tuple[str | None, str | None, ApprovalDecision, str | None]:
    params = body.get("params") if isinstance(body.get("params"), Mapping) else {}
    req_id = (
        str(
            params.get("interrupt_id")
            or body.get("interrupt_id")
            or params.get("request_id")
            or body.get("request_id")
            or ""
        ).strip()
        or None
    )
    raw_answers = (
        params.get("answers") if isinstance(params.get("answers"), list) else body.get("answers")
    )
    first = raw_answers[0] if isinstance(raw_answers, list) and raw_answers and isinstance(raw_answers[0], Mapping) else {}
    selected = first.get("selected_options")
    choice = ""
    if isinstance(selected, list) and selected:
        choice = str(selected[0] or "").strip().lower()
    custom_input = str(first.get("custom_input") or "").strip()
    card_id = str(first.get("card_id") or "").strip() or None

    if choice in ("allow_once", "allow-once", "allow"):
        decision = ApprovalDecision.ALLOW
        reason = custom_input or None
    elif choice in ("session_allow", "allow_always", "allow-always", "allow_for_session"):
        decision = ApprovalDecision.ALLOW_FOR_SESSION
        reason = custom_input or None
    else:
        decision = ApprovalDecision.DENY
        reason = custom_input or "denied by user"
    return req_id, card_id, decision, reason


def _wants_steer(body: Mapping[str, Any]) -> bool:
    """这次请求是不是要把话插进正在执行的那一轮。

    gateway 把归一化后的 ``input_mode`` 放在请求体里（``"steer"`` / ``"follow_up"``）；
    没带就是普通发送。``runtime_mode`` 是它的旧名，gateway 那边两个都认。
    """
    params = body.get("params") if isinstance(body.get("params"), Mapping) else {}
    for source in (params, body):
        mode = source.get("input_mode") or source.get("runtime_mode")
        if mode:
            return str(mode).strip().lower() == "steer"
    return False
