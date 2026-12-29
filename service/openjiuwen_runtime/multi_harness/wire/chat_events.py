"""协议事件 → 对外 chat 事件。

**这是竖切里唯一必须对齐外部词表的地方。** 框架内部的事件模型是中立的，但 Web 前端
按一组固定的 ``chat.*`` 名字分支渲染，不在它认识的名单里的事件会在接入层被降级成
一句话、静默消失——排查起来非常难受。所以这一层的职责就是：**把中立事件翻成前端
认的名字，一个不漏、一个不多。**

本模块只做对话所需的最小集：

=====================  ========================================
协议事件                对外事件
=====================  ========================================
OutputEvent(answer)   ``chat.delta``
OutputEvent(reason)   ``chat.reasoning``
ItemEvent(工具)        ``chat.processing_status``（"正在做什么"）
TurnEvent(终态)        ``chat.final`` / ``chat.error``
DiagnosticEvent        ``chat.processing_status``（仅 warning 及以上）
InputEvent             ``chat.input_received``
=====================  ========================================

"发消息，但不打断模型运行"要两帧配合，形状都是对着前端源码核过的：

- 插话请求自己的响应流回一帧 ``runtime.accepted``（:func:`runtime_accepted_frame`）。
- 插话并入了哪一轮，"已并入"的通知（``chat.input_received``）就出现在那一轮的流里。

工具的完整卡片（``chat.tool_call`` / ``chat.tool_result``）、待办、子任务**先不映射**：
那几个形状字段多、前端分支细，宁可先少显示，不能映射错。

三个形状细节都是对着消费方源码核实过的：

- ``chat.final`` 默认会**整体替换**本轮正在流式显示的气泡，所以它的正文必须是这一轮
  的完整回答，不能只是最后一段。
- ``chat.processing_status`` 要带 ``is_processing``。一轮结束时的"停止处理"不用发：
  gateway 在流结束时会自己补。
- 对外帧是 ``{"request_id", "channel_id", "payload", "is_complete", "metadata", "sequence"}``，
  ``payload.event_type`` 就是上表右列的名字。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from ..contract.events import (
    DiagnosticEvent,
    DiagnosticLevel,
    HarnessEvent,
    InputEvent,
    ItemEvent,
    ItemPhase,
    OutputChannel,
    OutputEvent,
    TurnEvent,
    TurnPhase,
)
from ..contract.interactions import ToolApprovalRequest
from ..contract.results import TurnStatus

__all__ = [
    "ChatFrame",
    "project_event",
    "ask_user_question_frame",
    "final_frame",
    "error_frame",
    "interrupt_result_frame",
    "runtime_accepted_frame",
    "queued_frame",
    "history_message_frame",
    "history_done_frame",
    "user_record",
    "assistant_record",
    "task_label",
    "PUSH_READY",
]

#: SSE 推送通道的首帧。gateway 收到它才认为通道就绪，不发它会卡在连接阶段。
PUSH_READY = {"event_type": "gateway.push_ready"}

#: "正在思考"的固定说法，与既有实现一致。
THINKING = "thinking"

#: 这条输入排在了前一轮后面。
QUEUED = "queued"

#: 工具入参里适合当"正在做什么"的字段，按顺序取第一个非空的。
_TASK_HINT_KEYS = ("description", "command", "file_path", "path", "pattern", "query", "url")

#: "正在做什么"一行的长度上限。
_TASK_LABEL_CHARS = 80


@dataclass(frozen=True, slots=True)
class ChatFrame:
    """一条对外事件。

    ``is_complete`` 为真表示这一轮结束，接入层据此关闭 SSE 流。
    """

    event_type: str
    payload: dict[str, Any]
    is_complete: bool = False

    def to_wire(
        self,
        *,
        request_id: str,
        channel_id: str,
        sequence: int,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """按 gateway 约定的形状编码。"""
        body = {"event_type": self.event_type, **self.payload}
        return {
            "request_id": request_id,
            "channel_id": channel_id,
            "payload": body,
            "is_complete": self.is_complete,
            "metadata": dict(metadata or {}),
            "sequence": sequence,
        }


def project_event(event: HarnessEvent, *, session_id: str = "") -> ChatFrame | None:
    """把一个协议事件翻成对外事件；不需要外发的返回 ``None``。

    返回 ``None`` 是正常路径而不是错误：状态迁移、用量更新这些是给宿主看的，
    不该推给浏览器。

    ``session_id`` 只有用在 ``chat.input_received`` 上：前端靠它找到该画的那个会话。
    """
    payload = event.payload

    if isinstance(payload, OutputEvent):
        return _project_output(payload)

    if isinstance(payload, TurnEvent):
        return _project_turn(payload)

    if isinstance(payload, InputEvent):
        return input_received_frame(payload, session_id=session_id, at=event.timestamp)

    if isinstance(payload, ItemEvent) and (
        payload.phase is ItemPhase.STARTED or
        (payload.item_type == 'provider:dsh-tool-input' and payload.phase is ItemPhase.UPDATED)
    ):
        return ChatFrame(
            "chat.processing_status",
            {"is_processing": True, "current_task": task_label(payload)},
        )

    if isinstance(payload, DiagnosticEvent):
        # 只外发 warning 及以上。debug/info 是给运维看的，推给用户只会制造噪音。
        if payload.level in (DiagnosticLevel.WARNING, DiagnosticLevel.ERROR):
            return ChatFrame(
                "chat.processing_status",
                {"is_processing": True, "current_task": payload.message, "level": payload.level.value},
            )
        return None

    return None


def task_label(payload: ItemEvent) -> str:
    """"正在做什么"的一行字：工具名加一句要点，例如 ``Bash: run tests``。"""
    data = payload.data
    name = str(data.get("name") or "tool")
    hint = ""
    arguments = data.get("arguments")
    if isinstance(arguments, Mapping):
        for key in _TASK_HINT_KEYS:
            value = arguments.get(key)
            if isinstance(value, str) and value.strip():
                hint = f"{name}: {value.strip()}"
                break
    return (hint or name)[:_TASK_LABEL_CHARS]


def _project_output(payload: OutputEvent) -> ChatFrame | None:
    if payload.channel is OutputChannel.REASONING:
        return ChatFrame("chat.reasoning", {"content": payload.text})

    # 增量、快照与终值都走 delta：累加器已经做过去重，到这里的都是该发的。
    # 不标 is_complete——一轮的结束由 TurnEvent 决定，而不是某个输出块的结束。
    return ChatFrame("chat.delta", {"content": payload.text})


def _project_turn(payload: TurnEvent) -> ChatFrame | None:
    if payload.phase is TurnPhase.STARTED:
        return ChatFrame("chat.processing_status", {"is_processing": True, "current_task": THINKING})

    result = payload.result
    if result is None:
        return None

    if result.status is TurnStatus.FAILED:
        error = result.error
        return error_frame(
            message=error.message if error else "turn failed",
            category=error.category if error else "unknown",
        )

    if result.status is TurnStatus.INTERRUPTED:
        termination = result.termination
        return ChatFrame(
            "chat.final",
            {
                "content": _text_of(result),
                "interrupted": True,
                "reason": termination.kind.value if termination else None,
            },
            is_complete=True,
        )

    return final_frame(_text_of(result))


def queued_frame() -> ChatFrame:
    """前一轮还没跑完，这条输入先排着。"""
    return ChatFrame("chat.processing_status", {"is_processing": True, "current_task": QUEUED})


def ask_user_question_frame(
    request: ToolApprovalRequest, *, interrupt_id: str, card_id: str
) -> ChatFrame:
    """工具审批弹窗帧，对齐 gateway / Web 的 ``chat.ask_user_question`` 协议。"""
    tool = request.tool_name or "tool"
    header = f"权限审批: {tool}"
    question = _format_approval_question(request, tool)
    payload: dict[str, Any] = {
        "request_id": request.request_id,
        "interrupt_id": interrupt_id,
        "source": "permission_interrupt",
        "questions": [
            {
                "header": header,
                "question": question,
                "options": [
                    {"label": "允许本次", "value": "allow_once"},
                    {"label": "本会话允许", "value": "session_allow"},
                    {"label": "拒绝", "value": "reject"},
                ],
                "tool_args": dict(request.arguments),
            }
        ],
    }
    return ChatFrame("chat.ask_user_question", payload, is_complete=True)


def _format_approval_question(request: ToolApprovalRequest, tool: str) -> str:
    lines = [f"允许调用工具 `{tool}`？"]
    args = request.arguments or {}
    shown_keys: list[str] = []
    for key in _TASK_HINT_KEYS:
        if key in args and args[key] not in (None, ""):
            shown_keys.append(key)
    for key in args:
        if key not in shown_keys and args[key] not in (None, ""):
            shown_keys.append(key)
        if len(shown_keys) >= 4:
            break

    desc = (request.description or "").strip()
    if desc and desc not in {str(args.get(k, "")).strip() for k in shown_keys}:
        lines.append(desc[:200])

    for key in shown_keys:
        raw = args[key]
        text = raw if isinstance(raw, str) else str(raw)
        text = text.strip()
        if len(text) > 200:
            text = text[:200] + "..."
        lines.append(f"{key}: {text}")
    return "\n".join(lines)


def final_frame(content: str) -> ChatFrame:
    """一轮正常结束。``content`` 是这一轮的完整回答。"""
    return ChatFrame("chat.final", {"content": content}, is_complete=True)


def error_frame(*, message: str, category: str = "unknown") -> ChatFrame:
    """一轮失败。

    ``message`` 会被展示给用户，**调用方必须先脱敏**——它可能来自子进程 stderr，
    那里会回显环境变量里的凭据。
    """
    return ChatFrame(
        "chat.error", {"error": message, "category": category}, is_complete=True
    )


def interrupt_result_frame(session_id: str, *, success: bool, error: str | None = None) -> ChatFrame:
    """停止按钮的结果（已核对 gateway 的等待条件）。

    ``session_id`` 必须在 payload 里：gateway 用它核对这条结果属于哪个会话，对不上
    就会一直等下去直到超时。
    """
    payload: dict[str, Any] = {"session_id": session_id, "success": success, "todos": []}
    if error:
        payload["error"] = error
    return ChatFrame("chat.interrupt_result", payload, is_complete=True)


def runtime_accepted_frame(*, request_id: str, input_boundary: str = "stream") -> ChatFrame:
    """一条插话被运行时收下的回执（已核对前端的等待条件）。

    前端为"发消息，但不打断模型运行"的请求专门等这一帧，而且只认两个键：
    ``request_id`` 必须是**这次请求自己的**请求号（gateway 不会替这一事件补它），
    ``input_boundary`` 必须是 ``"stream"``。等不到这一帧，前端会在流结束时判定这次
    发送异常，并顺手中断整个会话——所以送不出去时宁可回 ``chat.error``，也不能不回。

    正文不在这条流里：它并进了正在执行的那一轮，由那一轮的流输出。
    """
    return ChatFrame(
        "runtime.accepted",
        {"request_id": request_id, "input_boundary": input_boundary},
        is_complete=True,
    )


def _history_page_meta(
    *, session_id: str, page_idx: int, total_pages: int, cursor: str | None
) -> dict[str, Any]:
    """前端历史恢复认的分页元数据。

    Web 前端的 ``historyRestore`` 会按请求游标过滤帧（payload.cursor 必须等于
    请求里的 cursor，首页是 null），并在 done 帧要求 has_more / next_cursor /
    snapshot_id / snapshot_end 齐全，缺一个就丢帧直到 30 秒超时。本运行时一次
    返回该会话的全部记录（不分页），所以固定 has_more=false、next_cursor=null。
    """
    return {
        "session_id": session_id,
        "subagent_id": "",
        "page_idx": page_idx,
        "total_pages": total_pages,
        "cursor": cursor,
        "next_cursor": None,
        "has_more": False,
        "snapshot_id": None,
        "snapshot_end": 0,
    }


def history_message_frame(
    record: Mapping[str, Any],
    *,
    session_id: str,
    page_idx: int = 1,
    total_pages: int = 1,
    cursor: str | None = None,
) -> ChatFrame:
    """历史里的一条记录。gateway 把每帧的 ``message`` 原样收进一个列表。"""
    return ChatFrame(
        "history.message",
        {
            "message": dict(record),
            **_history_page_meta(
                session_id=session_id, page_idx=page_idx, total_pages=total_pages, cursor=cursor
            ),
        },
    )


def history_done_frame(
    *,
    session_id: str,
    page_idx: int = 1,
    total_pages: int = 1,
    cursor: str | None = None,
) -> ChatFrame:
    """历史的结束帧。不发它，gateway 会等到超时才把历史交给页面。"""
    return ChatFrame(
        "history.message",
        {
            "status": "done",
            **_history_page_meta(
                session_id=session_id, page_idx=page_idx, total_pages=total_pages, cursor=cursor
            ),
        },
        is_complete=True,
    )


def user_record(content: str, *, at: float | None = None) -> dict[str, Any]:
    """历史里的一条用户消息：没有 ``event_type``，正文放在 ``content``。"""
    return {"role": "user", "content": content, "timestamp": _iso(at)}


def input_received_frame(
    payload: InputEvent, *, session_id: str = "", at: float | None = None
) -> ChatFrame:
    """一条输入并入了正在执行的这一轮（已核对前端的处理函数）。

    前端拿 ``input_request_id`` 认领"消息队列"里的那条消息，再把它画成用户气泡。
    四个键缺一不可：``session_id`` 用于找到会话，``input_request_id`` 与 ``content``
    必须是字符串，``timestamp`` 是**毫秒**——前端直接拿它构造时间，缺了这一帧就白发。
    """
    frame: dict[str, Any] = {
        "input_request_id": payload.input_request_id,
        "content": payload.content,
        "timestamp": int((at if at is not None else time.time()) * 1000),
    }
    if session_id:
        frame["session_id"] = session_id
    return ChatFrame("chat.input_received", frame)


def assistant_record(content: str, *, at: float | None = None) -> dict[str, Any]:
    """历史里的一条助手回答：就是当时的收尾事件，回放时页面按同一条路径渲染。"""
    return {
        "role": "assistant",
        "event_type": "chat.final",
        "content": content,
        "timestamp": _iso(at),
    }


def _iso(at: float | None) -> str:
    return datetime.fromtimestamp(at if at is not None else time.time(), tz=timezone.utc).isoformat(
        timespec="milliseconds"
    )


def _text_of(result: Any) -> str:
    """从终态结果里取出可展示的文本。"""
    for message in getattr(result, "messages", ()) or ():
        for block in getattr(message, "blocks", ()) or ():
            if getattr(block, "kind", "") == "text" and block.content:
                return str(block.content)
    return ""
