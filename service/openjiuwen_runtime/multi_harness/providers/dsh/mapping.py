"""DSH JSONL 事件 → 协议事件。

**本模块的每条映射都来自对 DSH 0.2.2-rc.5 的 headless --json 实测抓包**，
以 DSH headless README 描述的事件语义为准。

已验证的事件序列（一轮，简单对话）::

    session              会话建立，带 sessionId
    status(turn_start)   turn 开始
    status(step_start)   step 开始
    thinking             推理（committed message 投影，非 per-token）
    text                 正文（committed message 投影）
    status(step_end)     step 结束，带 usage
    status(turn_end)     turn 结束，带 reason
    final                **本轮终态**，带 sessionId + reason + 完整答案
    （进程退出，退出码 0）

失败序列::

    session
    status(turn_start)
    status(step_start)
    status(step_end)
    status(turn_end)     reason.kind == "error"，带 error.message
    final                reason.kind == "error"，text 为空
    （进程退出，退出码 0）

和 codex 的根本差异（决定了本模块的形状）:

- **事件流是单向的**：dsh headless 的 stdout 只有事件，没有控制帧。
  审批用 ``--approval-policy`` 配置控制，不走 stdout/stdin 双向协议。
- **终态是 final**：不是 codex 的 ``turn.completed``/``turn.failed``。
  ``final`` 事件的 ``reason.kind`` 区分成功（``completed``）/失败（``error``）。
- **error 事件不一定是终态**：可能是 transient。只有 ``final`` 才是终态。
- **text/thinking 是提交点投影**：committed assistant message 的投影，不是 per-token
  流式增量。一个 turn 可能有多个 text 事件（每步一个）。
- **tool_call/tool_result 是独立事件**：用 ``callId`` 关联，不像 codex 的
  ``item.started``/``item.completed`` 用 ``item.id`` 关联。
- **session 事件带 sessionId**：和 codex 的 ``thread.started`` 带 ``thread_id`` 对称。
  续跑时也会发 ``session`` 事件（带同样的 sessionId）。
"""

from __future__ import annotations

from typing import Any, Mapping

from ...contract.events import (
    DiagnosticEvent,
    DiagnosticLevel,
    OutputChannel,
    ProviderEvent,
)
from ...contract.results import TerminationKind
from ...kit.accumulator import TurnAccumulator
from ...kit.failures import classify

__all__ = [
    "is_turn_terminal",
    "is_turn_failed",
    "session_id_of",
    "TurnState",
    "apply_event",
    "outcome_of_final",
    "MappedEvent",
]


class MappedEvent:
    """一个事件映射出来的东西：若干待发事件，以及是否终结本轮。"""

    __slots__ = ("events", "terminal", "session_id")

    def __init__(
        self,
        events: tuple[Any, ...] = (),
        *,
        terminal: bool = False,
        session_id: str | None = None,
    ) -> None:
        self.events = events
        self.terminal = terminal
        self.session_id = session_id


#: 终态事件类型。
_TERMINAL_TYPE = "final"


def is_turn_terminal(event: Mapping[str, Any]) -> bool:
    """这帧是否终结本轮。已验证：``final`` 是唯一的终态事件。"""
    return event.get("type") == _TERMINAL_TYPE


def is_turn_failed(event: Mapping[str, Any]) -> bool:
    """``final`` 事件的 ``reason.kind`` 是否为 ``error``。"""
    if event.get("type") != _TERMINAL_TYPE:
        return False
    reason = event.get("reason")
    if isinstance(reason, Mapping):
        return str(reason.get("kind") or "") == "error"
    return False


def session_id_of(event: Mapping[str, Any]) -> str | None:
    """从 ``session`` 事件取 sessionId。"""
    if event.get("type") == "session":
        value = event.get("sessionId")
        return str(value) if value else None
    return None


class TurnState:
    """一轮内的映射状态。

    DSH 的 text/thinking 是 committed message 投影（非流式增量），tool_call/tool_result
    用 callId 关联。这个状态很薄，主要用于跟踪已见的 callId。
    """

    __slots__ = ("seen_tools", "step")

    def __init__(self) -> None:
        self.seen_tools: set[str] = set()
        self.step: int = 0  # incremented on each step_start


def apply_event(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState | None = None
) -> MappedEvent:
    """把一个 JSONL 事件喂给累加器，返回待发事件。

    不认识的事件一律忽略而不报错（和 codex/claudecode 同理）：DSH 会随版本新增事件
    类型，报错等于把适配器绑死在某个版本上。
    """
    kind = event.get("type")
    state = state or TurnState()

    if kind == "session":
        return MappedEvent(session_id=session_id_of(event))

    if kind == "status":
        return _apply_status(event, acc, state)

    if kind == "thinking":
        return _apply_thinking(event, acc)

    if kind == "text":
        return _apply_text(event, acc, state)

    if kind == "tool_call":
        return _apply_tool_call(event, acc, state)

    if kind == "tool_result":
        return _apply_tool_result(event, acc, state)

    if kind == "error":
        return _apply_error(event, acc)

    if kind == "final":
        return _apply_final(event, acc, state)

    # 未知事件：透传给宿主，不丢数据（和 codex 同理）
    return MappedEvent(
        (
            ProviderEvent(
                provider="dsh",
                event_type=str(kind or "unknown"),
                payload={"raw": dict(event)},
            ),
        )
    )


def _apply_status(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState | None = None
) -> MappedEvent:
    """status 事件：turn/step 的开始/结束。step_end 带 usage。"""
    state = state or TurnState()
    phase = str(event.get("phase") or "")
    events: list[Any] = []
    # Increment step counter on step_start so _apply_text uses unique keys
    if phase == "step_start":
        state.step = state.step + 1 if hasattr(state, "step") else 1

    # step_end 带 usage，提取 token 用量
    if phase == "step_end":
        usage = event.get("usage")
        if isinstance(usage, Mapping):
            usage_event = _usage_event(usage, acc)
            if usage_event is not None:
                events.append(usage_event)

    # turn_end 时补齐没闭合的工具条目（防止 UI 上永远转圈的卡片）
    if phase == "turn_end":
        for call_id in acc.open_tools():
            emitted = acc.tool_completed(call_id=call_id, result=None, is_error=True)
            if emitted:
                events.append(emitted)

    return MappedEvent(tuple(events)) if events else MappedEvent()


def _apply_thinking(
    event: Mapping[str, Any], acc: TurnAccumulator
) -> MappedEvent:
    """thinking event: committed reasoning snapshot.

    SKIPPED: reasoning is streamed via stderr deltas in harness._read_stderr_reasoning,
    which uses text_delta(key="reasoning"). If we also emit text_snapshot(key="reasoning")
    here, the accumulator sees conflicting content (per-step snapshot vs cross-step
    cumulative delta) and replaces the streamed reasoning with a truncated snapshot.
    Returning empty MappedEvent lets reasoning flow only through stderr deltas.
    """
    return MappedEvent()


def _apply_text(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState | None = None
) -> MappedEvent:
    """text 事件：committed assistant message 的投影。

    DSH 的 text 是每步的提交，一个 turn 可能有多个 text 事件（工具调用前后各一个）。
    用 ``text_snapshot`` 而非 ``text_delta``——snapshot 自动去重（前缀相同只发差额，
    冲突发完整），不会重复显示。final 事件会用 ``text_snapshot(final=True)`` 封口。
    """
    text = str(event.get("text") or "")
    if not text:
        return MappedEvent()
    # Use unique key per step so multi-step turns don't overwrite each other.
    # _apply_status increments state.step on each step_start.
    state = state or TurnState()
    step = getattr(state, "step", 0)
    key = "answer" if step == 0 else f"answer-{step}"
    emitted = acc.text_snapshot(key=key, text=text)
    return MappedEvent((emitted,) if emitted else ())


def _apply_tool_call(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedEvent:
    """tool_call 事件：开工具条目。用 callId 关联后续的 tool_result。"""
    call_id = str(event.get("callId") or "")
    if not call_id:
        return MappedEvent()
    tool_name = str(event.get("tool") or "unknown")
    arguments = event.get("input")
    state.seen_tools.add(call_id)
    emitted = acc.tool_started(
        call_id=call_id,
        name=tool_name,
        arguments=arguments if isinstance(arguments, Mapping) else {},
    )
    return MappedEvent((emitted,) if emitted else ())


def _apply_tool_result(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedEvent:
    """tool_result 事件：闭工具条目，带结果。"""
    call_id = str(event.get("callId") or "")
    if not call_id:
        return MappedEvent()
    status = str(event.get("status") or "")
    result = event.get("result")
    is_error = status != "completed"
    if call_id in state.seen_tools:
        emitted = acc.tool_completed(call_id=call_id, result=result, is_error=is_error)
        return MappedEvent((emitted,) if emitted else ())
    # tool_call 被省略，直接收到 tool_result
    state.seen_tools.add(call_id)
    # 没有工具名，用一个占位
    emitted = acc.tool_started(call_id=call_id, name="unknown", arguments={})
    events: list[Any] = [emitted] if emitted else []
    emitted = acc.tool_completed(call_id=call_id, result=result, is_error=is_error)
    if emitted:
        events.append(emitted)
    return MappedEvent(tuple(events))


def _apply_error(
    event: Mapping[str, Any], acc: TurnAccumulator
) -> MappedEvent:
    """error 事件：非终态。可能是 transient 或 usage error。

    已验证：DSH 的 ``error`` 事件可能是 transient（进程继续），只有 ``final`` 才是终态。
    所以这里不设 terminal。
    """
    message = str(event.get("message") or "unknown error")
    return MappedEvent(
        (
            DiagnosticEvent(
                level=DiagnosticLevel.ERROR,
                message=f"dsh error: {message}",
                data={"raw": dict(event)},
            ),
        )
    )


def _apply_final(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState | None = None
) -> MappedEvent:
    """final 事件：终态。reason.kind 区分成功/失败。"""
    events: list[Any] = []

    # 补齐没闭合的工具条目
    for call_id in acc.open_tools():
        emitted = acc.tool_completed(call_id=call_id, result=None, is_error=True)
        if emitted:
            events.append(emitted)

    if is_turn_failed(event):
        reason = event.get("reason")
        message = ""
        if isinstance(reason, Mapping):
            error = reason.get("error")
            if isinstance(error, Mapping):
                message = str(error.get("message") or "")
        acc.note(error_message=message)
    else:
        # Skip text_snapshot(final=True): final_frame from _project_turn already
        # carries final_answer_text() (all answer blocks concatenated). Emitting
        # a FINAL snapshot here would conflict-replace the accumulator's answer
        # blocks, losing previous steps. The final event just signals completion.
        pass

    return MappedEvent(tuple(events), terminal=True)


def _usage_event(usage: Mapping[str, Any], acc: TurnAccumulator) -> Any:
    """已验证的用量字段名（DSH 0.2.2-rc.5 实测）。

    DSH 的用量字段（驼峰命名）:
    - ``inputTokens``：输入 token
    - ``outputTokens``：输出 token
    - ``cacheReadTokens``：缓存命中的输入 token
    - ``cacheWriteTokens``：写入 prompt cache 的 token
    - ``totalTokens``：总 token
    """
    return acc.set_usage(
        input_tokens=int(usage.get("inputTokens") or 0),
        output_tokens=int(usage.get("outputTokens") or 0),
        cached_input_tokens=int(usage.get("cacheReadTokens") or 0),
        provider_data=dict(usage),
    )


def outcome_of_final(
    event: Mapping[str, Any], acc: TurnAccumulator
) -> tuple[str, dict[str, Any]]:
    """判定 final 事件的终态类别。

    DSH 的 final 事件用 ``reason.kind`` 区分：
    - ``completed``：成功
    - ``error``：失败，``reason.error.message`` 是错误信息
    """
    if is_turn_failed(event):
        reason = event.get("reason")
        message = ""
        if isinstance(reason, Mapping):
            error = reason.get("error")
            if isinstance(error, Mapping):
                message = str(error.get("message") or "")
        detail: dict[str, Any] = {
            "message": message or "dsh turn failed",
            "category": _classify_error(message),
            "code": None,
        }
        return "failed", detail
    return "completed", {"final_text": acc.answer_text() or None}


def _classify_error(message: str) -> str:
    """从错误消息粗判故障类别。

    DSH 的 error 消息是自由文本，没有结构化错误码。这里按关键词粗分，
    和 :func:`~...kit.failures.classify` 配合使用——后者用 HTTP 状态码，
    这里补充 DSH 特有的文本模式。
    """
    lower = message.lower()
    if "401" in lower or "unauthorized" in lower or "authentication" in lower:
        return "auth_required"
    if "403" in lower or "forbidden" in lower or "auth" in lower:
        return "forbidden"
    if "429" in lower or "rate" in lower:
        return "rate_limited"
    if "404" in lower or "not found" in lower:
        return "not_found"
    if "400" in lower or "invalid" in lower:
        return "invalid_request"
    if "context" in lower and ("length" in lower or "overflow" in lower):
        return "context_overflow"
    if "timeout" in lower:
        return "timeout"
    if "network" in lower or "connection" in lower:
        return "network"
    return "unknown"
