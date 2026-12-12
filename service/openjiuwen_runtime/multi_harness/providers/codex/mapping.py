"""Codex JSONL 事件 → 协议事件。

**本模块的每条映射都来自对官方源码的核对**（Codex CLI ``codex-rs/exec/src/exec_events.rs``
+ TypeScript SDK ``sdk/typescript/src/events.ts``），以及多份社区抓包 cheatsheet
的交叉验证。真机联调后按实际情况校正标注。

已验证的事件序列（一轮）::

    thread.started          会话建立，带 thread_id
    turn.started            轮次开始
    item.started            条目开始（command_execution / mcp_tool_call / todo_list）
    item.updated            条目更新（todo_list 更新）
    item.completed          条目完成（agent_message / reasoning / command_execution / ...）
    turn.completed          **本轮终态**，带 usage
    （进程退出，退出码 0）

失败序列::

    thread.started
    turn.started
    error                   可能是 transient "Reconnecting..." 重试，不终结轮次
    ...（可能多次 error）
    turn.failed             **本轮失败终态**，带 error.message
    （进程退出，退出码非 0）

和 Claude Code 的根本差异（决定了本模块的形状）：

- **事件流是单向的**：codex exec 的 stdout 只有事件，没有控制帧（control_request）。
  审批由 config 的 ``approval_policy`` 控制，不走 stdout/stdin 双向协议。
- **终态是 turn.completed/turn.failed**：不是 claude 的 ``result`` 帧。
  进程随后退出，没有跨轮存活的子进程。
- **error 事件不一定是终态**：可能是 transient 重试（"Reconnecting... 1/5"）。
  只有 ``turn.failed`` 才确定失败。
- **item.id 跨事件稳定**：item.started/item.updated/item.completed 用同一个 id。
- **agent_message 和 reasoning 只有 item.completed**：没有流式增量，
  不需要 claudecode 那套累加器去重。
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
    "thread_id_of",
    "is_reconnect_error",
    "resume_not_found",
    "TurnState",
    "apply_event",
    "outcome_of_turn_completed",
    "outcome_of_turn_failed",
    "MappedEvent",
]


class MappedEvent:
    """一个事件映射出来的东西：若干待发事件，以及是否终结本轮。"""

    __slots__ = ("events", "terminal", "thread_id")

    def __init__(
        self,
        events: tuple[Any, ...] = (),
        *,
        terminal: bool = False,
        thread_id: str | None = None,
    ) -> None:
        self.events = events
        self.terminal = terminal
        self.thread_id = thread_id


#: 终态事件类型。
_TERMINAL_TYPES = frozenset({"turn.completed", "turn.failed"})

#: transient 重试的 marker（error 事件里的 message 包含这些词时不终结轮次）。
_RECONNECT_MARKERS = ("Reconnecting", "reconnecting")

#: 续跑一个不存在的 thread 时，codex 可能在 stderr 输出的 marker。
#: **注意**：成功运行也可能在 stderr 输出 "thread not found"（issue #19475, #51562），
#: 这是已知噪音。所以这个判定只作兜底——主要判定靠 stdout 没收到 thread.started。
_RESUME_NOT_FOUND_MARKERS = ("Session not found", "no rollout found")


def is_turn_terminal(event: Mapping[str, Any]) -> bool:
    """这帧是否终结本轮。已验证：``turn.completed`` 和 ``turn.failed`` 是轮次边界。"""
    return event.get("type") in _TERMINAL_TYPES


def is_turn_failed(event: Mapping[str, Any]) -> bool:
    return event.get("type") == "turn.failed"


def thread_id_of(event: Mapping[str, Any]) -> str | None:
    """从 ``thread.started`` 事件取 thread_id。"""
    if event.get("type") == "thread.started":
        value = event.get("thread_id")
        return str(value) if value else None
    return None


def is_reconnect_error(event: Mapping[str, Any]) -> bool:
    """``error`` 事件是不是 transient 重试（不终结轮次）。

    已验证：codex 在流断开时发 ``{"type":"error","message":"Reconnecting... 1/5 ..."}``，
    turn 随后继续。只有 ``turn.failed`` 才是真失败。
    """
    if event.get("type") != "error":
        return False
    message = str(event.get("message") or "")
    return any(marker in message for marker in _RECONNECT_MARKERS)


def resume_not_found(stderr_tail: str) -> bool:
    """进程是不是因为"要续的 thread 不存在"而退出的。

    **注意**：成功运行的 codex exec 也可能在 stderr 输出
    ``ERROR codex_core::session: failed to record rollout items: thread <uuid> not found``
    （issue #19475, #51562），这是已知噪音，不代表失败。

    所以这个判定**单独不够**——主要判定靠 stdout 没收到 ``thread.started`` 事件
    （见 harness._run_turn）。这里只作为兜底，用于区分"续跑失败"和"其他崩溃"。
    判定中刻意避开了 ``"thread not found"`` 子串（会误命中噪音），
    只匹配 ``"Session not found"`` 和 ``"no rollout found"`` 这两个更明确的措辞。
    """
    return any(marker in stderr_tail for marker in _RESUME_NOT_FOUND_MARKERS)


class TurnState:
    """一轮内的映射状态。

    codex 不像 claude 有流式增量 + 快照去重的问题（agent_message/reasoning 只有
    item.completed，没有增量），所以这个状态很薄，主要用于跟踪已见的 item id
    （给 command_execution / mcp_tool_call 配对 started 和 completed）。
    """

    __slots__ = ("seen_items",)

    def __init__(self) -> None:
        self.seen_items: set[str] = set()


def apply_event(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState | None = None
) -> MappedEvent:
    """把一个 JSONL 事件喂给累加器，返回待发事件。

    不认识的事件一律忽略而不报错（和 claudecode 同理）：codex 会随版本新增事件
    类型，报错等于把适配器绑死在某个版本上。
    """
    kind = event.get("type")
    state = state or TurnState()

    if kind == "thread.started":
        return MappedEvent(thread_id=thread_id_of(event))

    if kind == "turn.started":
        return MappedEvent()

    if kind == "turn.completed":
        return _apply_turn_completed(event, acc)

    if kind == "turn.failed":
        return _apply_turn_failed(event, acc)

    if kind == "error":
        return _apply_error(event, acc)

    if kind in ("item.started", "item.updated", "item.completed"):
        return _apply_item(event, acc, state)

    return MappedEvent()


def _apply_turn_completed(
    event: Mapping[str, Any], acc: TurnAccumulator
) -> MappedEvent:
    """终态：记下用量，补齐没闭合的工具条目。"""
    events: list[Any] = []
    usage = event.get("usage")
    if isinstance(usage, Mapping):
        usage_event = _usage_event(usage, acc)
        if usage_event is not None:
            events.append(usage_event)
    # 补齐没闭合的工具条目，否则界面上会留一个永远转圈的卡片。
    for call_id in acc.open_tools():
        emitted = acc.tool_completed(call_id=call_id, result=None, is_error=True)
        if emitted:
            events.append(emitted)
    return MappedEvent(tuple(events), terminal=True)


def _apply_turn_failed(
    event: Mapping[str, Any], acc: TurnAccumulator
) -> MappedEvent:
    """失败终态。"""
    error = event.get("error")
    message = ""
    if isinstance(error, Mapping):
        message = str(error.get("message") or "")
    # 补齐没闭合的工具条目。
    events: list[Any] = []
    for call_id in acc.open_tools():
        emitted = acc.tool_completed(call_id=call_id, result=None, is_error=True)
        if emitted:
            events.append(emitted)
    acc.note(error_message=message)
    return MappedEvent(tuple(events), terminal=True)


def _apply_error(
    event: Mapping[str, Any], acc: TurnAccumulator
) -> MappedEvent:
    """error 事件：transient 重试发 WARNING 诊断，不终结；其他 error 也发诊断。

    已验证：``error`` 事件可能是 ``Reconnecting...`` 重试，turn 随后继续。
    只有 ``turn.failed`` 才是真失败。所以这里不设 terminal。
    """
    message = str(event.get("message") or "unknown error")
    level = DiagnosticLevel.WARNING if is_reconnect_error(event) else DiagnosticLevel.ERROR
    return MappedEvent(
        (
            DiagnosticEvent(
                level=level,
                message=f"codex error: {message}",
                data={"raw": dict(event)},
            ),
        )
    )


def _apply_item(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedEvent:
    """item.* 事件。按 item.type 分派。"""
    item = event.get("item")
    if not isinstance(item, Mapping):
        return MappedEvent()

    item_id = str(item.get("id") or "")
    item_type = str(item.get("type") or "")
    phase = str(event.get("type") or "")  # item.started / item.updated / item.completed
    status = str(item.get("status") or "")

    if item_type == "agent_message":
        return _apply_agent_message(item, phase, acc)
    if item_type == "reasoning":
        return _apply_reasoning(item, phase, acc)
    if item_type == "command_execution":
        return _apply_command_execution(item, phase, status, item_id, state, acc)
    if item_type == "file_change":
        return _apply_file_change(item, phase, status, acc)
    if item_type == "mcp_tool_call":
        return _apply_mcp_tool_call(item, phase, status, item_id, state, acc)
    if item_type == "web_search":
        return _apply_web_search(item, phase, acc)
    if item_type == "todo_list":
        return _apply_todo_list(item, phase, acc)
    if item_type == "error":
        return _apply_item_error(item, phase, acc)

    # 未知 item 类型：透传为 ProviderEvent，不丢数据（和 claudecode 同理）。
    return MappedEvent(
        (
            ProviderEvent(
                provider="codex",
                event_type=f"item.{item_type}",
                payload={"item": dict(item), "phase": phase},
            ),
        )
    )


def _apply_item_error(
    item: Mapping[str, Any], phase: str, acc: TurnAccumulator
) -> MappedEvent:
    """item.type == "error"：模型元数据缺失等非致命警告。

    已验证：第三方模型（如 GLM-5.2）会发 ``item.type=="error"`` 携带
    "Model metadata for X not found. Defaulting to fallback metadata..."
    这是警告不是致命错误，turn 随后正常继续。发为 WARNING 诊断。
    """
    message = str(item.get("message") or "unknown item error")
    return MappedEvent(
        (
            DiagnosticEvent(
                level=DiagnosticLevel.WARNING,
                message=f"codex item error: {message}",
                data={"raw": dict(item)},
            ),
        )
    )


def _apply_agent_message(
    item: Mapping[str, Any], phase: str, acc: TurnAccumulator
) -> MappedEvent:
    """agent_message：只有 item.completed，text 是完整回答。

    和 claudecode 不同：没有流式增量 + 快照去重问题——codex 的 agent_message
    只在 item.completed 出现一次，text 是完整的。
    """
    if phase != "item.completed":
        return MappedEvent()
    text = str(item.get("text") or "")
    if not text:
        return MappedEvent()
    emitted = acc.text_snapshot(key="answer", text=text)
    return MappedEvent((emitted,) if emitted else ())


def _apply_reasoning(
    item: Mapping[str, Any], phase: str, acc: TurnAccumulator
) -> MappedEvent:
    """reasoning：只有 item.completed，text 是完整推理。"""
    if phase != "item.completed":
        return MappedEvent()
    text = str(item.get("text") or "")
    if not text:
        return MappedEvent()
    emitted = acc.text_snapshot(
        key="reasoning", text=text, channel=OutputChannel.REASONING
    )
    return MappedEvent((emitted,) if emitted else ())


def _apply_command_execution(
    item: Mapping[str, Any],
    phase: str,
    status: str,
    item_id: str,
    state: TurnState,
    acc: TurnAccumulator,
) -> MappedEvent:
    """command_execution：item.started 开工具，item.completed 闭工具带结果。

    codex 的 command_execution 对应框架的"工具调用"——命令执行就是一个工具条目。
    ``aggregated_output`` 截断 64 KiB（已验证）。
    """
    command = str(item.get("command") or "")
    if phase == "item.started":
        if item_id and item_id not in state.seen_items:
            state.seen_items.add(item_id)
            emitted = acc.tool_started(
                call_id=item_id,
                name="command_execution",
                arguments={"command": command},
            )
            return MappedEvent((emitted,) if emitted else ())
        return MappedEvent()

    if phase == "item.completed":
        output = item.get("aggregated_output")
        exit_code = item.get("exit_code")
        is_error = status == "failed" or (
            isinstance(exit_code, int) and exit_code != 0
        )
        if item_id and item_id in state.seen_items:
            emitted = acc.tool_completed(
                call_id=item_id,
                result={
                    "output": output,
                    "exit_code": exit_code,
                    "command": command,
                },
                is_error=is_error,
            )
            return MappedEvent((emitted,) if emitted else ())
        # item.started 被省略，直接收到 completed（某些版本可能省略 started）。
        state.seen_items.add(item_id)
        emitted = acc.tool_started(
            call_id=item_id,
            name="command_execution",
            arguments={"command": command},
        )
        events: list[Any] = [emitted] if emitted else []
        emitted = acc.tool_completed(
            call_id=item_id,
            result={
                "output": output,
                "exit_code": exit_code,
                "command": command,
            },
            is_error=is_error,
        )
        if emitted:
            events.append(emitted)
        return MappedEvent(tuple(events))

    return MappedEvent()


def _apply_file_change(
    item: Mapping[str, Any], phase: str, status: str, acc: TurnAccumulator
) -> MappedEvent:
    """file_change：只有 item.completed。作为工具条目呈现。"""
    if phase != "item.completed":
        return MappedEvent()
    changes = item.get("changes")
    if not isinstance(changes, list):
        changes = []
    change_list = [dict(c) for c in changes if isinstance(c, Mapping)]
    call_id = f"file_change_{id(item)}"
    emitted = acc.tool_started(
        call_id=call_id,
        name="file_change",
        arguments={"changes": change_list},
    )
    events: list[Any] = [emitted] if emitted else []
    emitted = acc.tool_completed(
        call_id=call_id,
        result={"changes": change_list},
        is_error=status == "failed",
    )
    if emitted:
        events.append(emitted)
    return MappedEvent(tuple(events))


def _apply_mcp_tool_call(
    item: Mapping[str, Any],
    phase: str,
    status: str,
    item_id: str,
    state: TurnState,
    acc: TurnAccumulator,
) -> MappedEvent:
    """mcp_tool_call：item.started 开工具，item.completed 闭工具带结果。"""
    server = str(item.get("server") or "")
    tool = str(item.get("tool") or "")
    arguments = item.get("arguments")

    if phase == "item.started":
        if item_id and item_id not in state.seen_items:
            state.seen_items.add(item_id)
            emitted = acc.tool_started(
                call_id=item_id,
                name=f"mcp:{server}:{tool}",
                arguments=arguments if isinstance(arguments, Mapping) else {},
            )
            return MappedEvent((emitted,) if emitted else ())
        return MappedEvent()

    if phase == "item.completed":
        result = item.get("result")
        error = item.get("error")
        is_error = status == "failed" or error is not None
        if item_id and item_id in state.seen_items:
            emitted = acc.tool_completed(
                call_id=item_id,
                result={"result": result, "error": error},
                is_error=is_error,
            )
            return MappedEvent((emitted,) if emitted else ())
        # started 被省略
        state.seen_items.add(item_id)
        emitted = acc.tool_started(
            call_id=item_id,
            name=f"mcp:{server}:{tool}",
            arguments=arguments if isinstance(arguments, Mapping) else {},
        )
        events: list[Any] = [emitted] if emitted else []
        emitted = acc.tool_completed(
            call_id=item_id,
            result={"result": result, "error": error},
            is_error=is_error,
        )
        if emitted:
            events.append(emitted)
        return MappedEvent(tuple(events))

    return MappedEvent()


def _apply_web_search(
    item: Mapping[str, Any], phase: str, acc: TurnAccumulator
) -> MappedEvent:
    """web_search：只有 item.completed。"""
    if phase != "item.completed":
        return MappedEvent()
    query = str(item.get("query") or "")
    call_id = f"web_search_{id(item)}"
    emitted = acc.tool_started(
        call_id=call_id, name="web_search", arguments={"query": query}
    )
    events: list[Any] = [emitted] if emitted else []
    emitted = acc.tool_completed(
        call_id=call_id, result={"query": query}, is_error=False
    )
    if emitted:
        events.append(emitted)
    return MappedEvent(tuple(events))


def _apply_todo_list(
    item: Mapping[str, Any], phase: str, acc: TurnAccumulator
) -> MappedEvent:
    """todo_list：item.started/updated/completed。作为 ProviderEvent 透传。

    todo_list 不是工具调用，是计划更新。透传给宿主自行渲染。
    """
    return MappedEvent(
        (
            ProviderEvent(
                provider="codex",
                event_type="todo_list",
                payload={"item": dict(item), "phase": phase},
            ),
        )
    )


def _usage_event(usage: Mapping[str, Any], acc: TurnAccumulator) -> Any:
    """已验证的用量字段名（官方 events.ts + config.schema.json）。

    codex 的用量字段：
    - ``input_tokens``：输入 token（不含缓存命中）
    - ``cached_input_tokens``：缓存命中的输入 token
    - ``cache_write_input_tokens``：写入 prompt cache 的 token
    - ``output_tokens``：输出 token
    - ``reasoning_output_tokens``：推理输出 token
    """
    return acc.set_usage(
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cached_input_tokens=int(usage.get("cached_input_tokens") or 0),
        reasoning_tokens=int(usage.get("reasoning_output_tokens") or 0),
        provider_data=dict(usage),
    )


def outcome_of_turn_completed(
    event: Mapping[str, Any], acc: TurnAccumulator
) -> tuple[str, dict[str, Any]]:
    """判定 turn.completed 的终态类别。

    codex 的 turn.completed 总是成功——失败走 turn.failed。
    """
    return "completed", {"final_text": acc.answer_text() or None}


def outcome_of_turn_failed(
    event: Mapping[str, Any], acc: TurnAccumulator
) -> tuple[str, dict[str, Any]]:
    """判定 turn.failed 的终态类别。"""
    error = event.get("error")
    message = ""
    if isinstance(error, Mapping):
        message = str(error.get("message") or "")
    detail: dict[str, Any] = {
        "message": message or "codex turn failed",
        "category": _classify_error(message),
        "code": None,
    }
    return "failed", detail


def _classify_error(message: str) -> str:
    """从错误消息粗判故障类别。

    codex 的 error 消息是自由文本，没有结构化错误码。这里按关键词粗分，
    和 :func:`~...kit.failures.classify` 配合使用——后者用 HTTP 状态码，
    这里补充 codex 特有的文本模式。
    """
    lower = message.lower()
    if "401" in lower or "unauthorized" in lower or "authentication" in lower:
        return "auth_required"
    if "403" in lower or "forbidden" in lower:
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
