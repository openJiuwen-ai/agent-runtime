"""Codex app-server JSON-RPC 事件 → 协议事件累加器。

**本模块每个映射都对官方源码核对过**（Codex 0.175.0 app-server TS schema +
实测事件流抓包），并在注释里标注已验证的事件形状。

已验证的事件流（成功轮次）::

    thread/started              会话开始（thread_id 在 result.thread.id）
    turn/started                执行轮开始（turn_id 在 params.turn.id）
    item/started (userMessage)  用户消息开始
    item/completed (userMessage) 用户消息完成
    item/started (reasoning)     思考开始
    item/completed (reasoning)   思考完成（summary 里有思考摘要）
    item/started (agentMessage)  助手消息开始
    item/completed (agentMessage) 助手消息完成（text 里有最终文本）
    item/started (commandExecution) 命令执行开始（command/cwd）
    item/completed (commandExecution) 命令执行完成（aggregatedOutput/exitCode）
    thread/tokenUsage/updated    usage 更新
    turn/completed              **轮次终态**（带最终 turn 状态）

失败轮次::

    turn/failed                 **轮次失败终态**（params.error.message）

审批（Server → Client 的 JSON-RPC request，需要 Client 响应）::

    item/commandExecution/requestApproval  命令执行审批
    item/fileChange/requestApproval        文件修改审批
    item/permissions/requestApproval       权限审批
    item/tool/requestUserInput             HITL 用户输入
    applyPatchApproval                      应用补丁审批
    execCommandApproval                     执行命令审批

和 exec 模式的根本差异（决定了本模块的形状）：

- **JSON-RPC 消息**：app-server 的事件是标准 JSON-RPC 2.0 notification
  （``{"jsonrpc":"2.0","method":"...","params":{...}}``），不是 exec 的 NDJSON 事件。
- **两阶段 item**：item/started + item/completed 是两个独立事件，需要用 TurnState
  跟踪 item 的类型和 id，在 completed 时取最终内容。
- **delta 事件**：app-server 有增量事件（item/agentMessage/delta 等），
  exec 模式只有 item.completed 的快照。
- **ServerRequest**：app-server 有 approval request（JSON-RPC request，需要 response），
  exec 模式无此能力。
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
    "is_jsonrpc_response",
    "is_jsonrpc_notification",
    "is_jsonrpc_request",
    "is_turn_terminal",
    "is_turn_failed",
    "thread_id_of",
    "turn_id_of",
    "is_approval_request",
    "parse_approval_request",
    "TurnState",
    "apply_frame",
    "result_to_outcome",
    "MappedFrame",
]


class MappedFrame:
    """apply_frame 的返回值：一帧映射后产出的累加器事件 + 元信息。

    Attributes:
        events: 要 emit 的事件元组（可为空）。
        terminal: 这一帧是不是轮次终态（turn/completed 或 turn/failed）。
        control_request: 如果是 approval ServerRequest，这里放原始帧，
            供 harness 的 _handle_control_request 处理。None 表示不是 approval。
    """

    __slots__ = ("events", "terminal", "control_request")

    def __init__(
        self,
        events: tuple[Any, ...] = (),
        *,
        terminal: bool = False,
        control_request: Mapping[str, Any] | None = None,
    ) -> None:
        self.events = events
        self.terminal = terminal
        self.control_request = control_request


# ---------------------------------------------------------------------------
# JSON-RPC 消息分类
# ---------------------------------------------------------------------------


def is_jsonrpc_response(frame: Mapping[str, Any]) -> bool:
    """JSON-RPC response（有 id 无 method，是 Client 请求的应答）。"""
    return "id" in frame and "method" not in frame and "result" in frame or "error" in frame and "id" in frame and "method" not in frame


def is_jsonrpc_notification(frame: Mapping[str, Any]) -> bool:
    """JSON-RPC notification（有 method 无 id，是 Server → Client 的单向通知）。"""
    return "method" in frame and "id" not in frame


def is_jsonrpc_request(frame: Mapping[str, Any]) -> bool:
    """JSON-RPC request（有 method 有 id，是 Server → Client 的双向请求，需要 Client 响应）。

    approval ServerRequest 就是这种形态。
    """
    return "method" in frame and "id" in frame


def is_turn_terminal(frame: Mapping[str, Any]) -> bool:
    """这帧是不是轮次终态（turn/completed 或 turn/failed）。"""
    method = str(frame.get("method") or "")
    return method in ("turn/completed", "turn/failed")


def is_turn_failed(frame: Mapping[str, Any]) -> bool:
    """这帧是不是轮次失败终态（turn/failed）。"""
    return str(frame.get("method") or "") == "turn/failed"


def thread_id_of(frame: Mapping[str, Any]) -> str | None:
    """从 thread/started 或 thread/start 的 response 取 thread_id。"""
    if "result" in frame:
        result = frame.get("result")
        if isinstance(result, Mapping):
            thread = result.get("thread")
            if isinstance(thread, Mapping):
                value = thread.get("id")
                return str(value) if value else None
    # notification 的 params 里
    params = frame.get("params")
    if isinstance(params, Mapping):
        thread = params.get("thread")
        if isinstance(thread, Mapping):
            value = thread.get("id")
            return str(value) if value else None
        # 有些 notification 直接在 params 里有 threadId
        value = params.get("threadId")
        return str(value) if value else None
    return None


def turn_id_of(frame: Mapping[str, Any]) -> str | None:
    """从 turn/started 或 turn/start 的 response 取 turn_id。"""
    if "result" in frame:
        result = frame.get("result")
        if isinstance(result, Mapping):
            turn = result.get("turn")
            if isinstance(turn, Mapping):
                value = turn.get("id")
                return str(value) if value else None
    params = frame.get("params")
    if isinstance(params, Mapping):
        turn = params.get("turn")
        if isinstance(turn, Mapping):
            value = turn.get("id")
            return str(value) if value else None
        value = params.get("turnId")
        return str(value) if value else None
    return None


# ---------------------------------------------------------------------------
# approval ServerRequest 解析
# ---------------------------------------------------------------------------

#: 所有 approval ServerRequest 的 method 名。
_APPROVAL_METHODS = frozenset(
    {
        "item/commandExecution/requestApproval",
        "item/fileChange/requestApproval",
        "item/permissions/requestApproval",
        "item/tool/requestUserInput",
        "mcpServer/elicitation/request",
        "item/tool/call",
        "applyPatchApproval",
        "execCommandApproval",
    }
)


def is_approval_request(frame: Mapping[str, Any]) -> bool:
    """这帧是不是 approval ServerRequest（需要 harness 转发给前端并响应）。"""
    return is_jsonrpc_request(frame) and str(frame.get("method") or "") in _APPROVAL_METHODS


def parse_approval_request(frame: Mapping[str, Any]) -> dict[str, Any]:
    """解析 approval ServerRequest，提取 tool_name / arguments / 标题等。

    返回字典的 key：
        - tool_name: 工具名（commandExecution → 命令，fileChange → 文件路径等）
        - arguments: 参数（命令/文件路径等）
        - title: 审批标题（给前端展示）
        - description: 审批描述
        - raw_params: 原始 params（供 harness 构造 response 时用）
        - kind: 审批类型（command/file/permission/user_input/patch）
    """
    method = str(frame.get("method") or "")
    params = frame.get("params") or {}
    if not isinstance(params, Mapping):
        params = {}

    result: dict[str, Any] = {
        "method": method,
        "raw_params": dict(params),
        "kind": "unknown",
        "tool_name": "",
        "arguments": {},
        "title": "",
        "description": "",
    }

    if method == "item/commandExecution/requestApproval" or method == "execCommandApproval":
        result["kind"] = "command"
        cmd = params.get("command") or params.get("parsedCmd") or []
        if isinstance(cmd, list):
            result["tool_name"] = "bash"
            result["arguments"] = {"command": " ".join(str(c) for c in cmd)}
        elif isinstance(cmd, str):
            result["tool_name"] = "bash"
            result["arguments"] = {"command": cmd}
        result["title"] = str(params.get("reason") or "Execute command")
        result["description"] = str(params.get("reason") or "")
    elif method == "item/fileChange/requestApproval":
        result["kind"] = "file"
        result["tool_name"] = "file_edit"
        result["arguments"] = {"path": params.get("path") or params.get("filePath") or ""}
        result["title"] = str(params.get("reason") or "Modify file")
        result["description"] = str(params.get("reason") or "")
    elif method == "item/permissions/requestApproval":
        result["kind"] = "permission"
        result["tool_name"] = "permission"
        result["arguments"] = dict(params.get("request") or {})
        result["title"] = "Permission request"
        result["description"] = str(params.get("reason") or "")
    elif method == "item/tool/requestUserInput":
        result["kind"] = "user_input"
        result["tool_name"] = "user_input"
        result["arguments"] = dict(params.get("prompt") or params)
        result["title"] = str(params.get("prompt") or "User input required")
        result["description"] = str(params.get("prompt") or "")
    elif method == "applyPatchApproval":
        result["kind"] = "patch"
        result["tool_name"] = "apply_patch"
        result["arguments"] = {"patch": params.get("patch") or ""}
        result["title"] = "Apply patch"
        result["description"] = str(params.get("reason") or "")
    elif method == "item/tool/call":
        result["kind"] = "dynamic_tool"
        result["tool_name"] = str(params.get("name") or "dynamic_tool")
        result["arguments"] = dict(params.get("input") or params.get("arguments") or {})
        result["title"] = str(params.get("description") or result["tool_name"])
        result["description"] = str(params.get("description") or "")
    elif method == "mcpServer/elicitation/request":
        result["kind"] = "elicitation"
        result["tool_name"] = "mcp_elicitation"
        result["arguments"] = dict(params)
        result["title"] = str(params.get("message") or "MCP elicitation")
        result["description"] = str(params.get("message") or "")

    return result


# ---------------------------------------------------------------------------
# Turn 状态跟踪
# ---------------------------------------------------------------------------


class TurnState:
    """一轮内的状态机：跟踪 item 的类型和 id，在 completed 时取最终内容。

    app-server 的 item 是两阶段（started → completed），需要用 state 记住
    started 时的类型，在 completed 时根据类型产出不同事件。
    """

    __slots__ = ("item_types", "message_seq", "text_slots", "reasoning_slots")

    def __init__(self) -> None:
        #: item_id → item type（从 item/started 记录，item/completed 时查）
        self.item_types: dict[str, str] = {}
        #: 助手消息序号（用于 text_snapshot 的 key 去重）
        self.message_seq: int = 0
        #: 已用过的 text slot 序号
        self.text_slots: int = 0
        #: 已用过的 reasoning slot 序号
        self.reasoning_slots: int = 0


# ---------------------------------------------------------------------------
# 帧映射主入口
# ---------------------------------------------------------------------------


def apply_frame(
    frame: Mapping[str, Any], acc: TurnAccumulator, state: TurnState | None = None
) -> MappedFrame:
    """把一帧 JSON-RPC 消息映射成累加器事件。

    Args:
        frame: JSON-RPC 消息（notification / response / request）。
        acc: 轮次累加器。
        state: 轮次内状态机（跨帧跟踪 item 类型）。None 时新建。
    """
    if state is None:
        state = TurnState()

    # JSON-RPC response（Client 请求的应答，如 initialize/thread/start/turn/start 的结果）
    if is_jsonrpc_response(frame):
        return _apply_response(frame, acc)

    # JSON-RPC request（Server → Client 的 approval 请求）
    if is_jsonrpc_request(frame):
        if is_approval_request(frame):
            return MappedFrame(control_request=frame)
        # 非 approval 的 ServerRequest，忽略（不处理 attestation/auth 等）
        return MappedFrame()

    # JSON-RPC notification（Server → Client 的单向通知）
    method = str(frame.get("method") or "")
    params = frame.get("params") or {}
    if not isinstance(params, Mapping):
        params = {}

    if method == "turn/started":
        return MappedFrame()
    if method == "turn/completed":
        return _apply_turn_completed(frame, params, acc)
    if method == "turn/failed":
        return _apply_turn_failed(frame, params, acc)
    if method == "item/started":
        return _apply_item_started(params, acc, state)
    if method == "item/completed":
        return _apply_item_completed(params, acc, state)
    if method == "item/agentMessage/delta":
        return _apply_agent_message_delta(params, acc, state)
    if method == "item/reasoning/textDelta":
        return _apply_reasoning_delta(params, acc, state)
    if method == "item/commandExecution/outputDelta":
        return _apply_command_output_delta(params, acc, state)
    if method == "thread/tokenUsage/updated":
        return _apply_token_usage(params, acc)
    if method == "error":
        return _apply_error_notification(params, acc)
    # 其他 notification（thread/status/changed, thread/readState/changed 等）忽略
    return MappedFrame()


# ---------------------------------------------------------------------------
# JSON-RPC response 映射
# ---------------------------------------------------------------------------


def _apply_response(frame: Mapping[str, Any], acc: TurnAccumulator) -> MappedFrame:
    """处理 JSON-RPC response（initialize/thread/start/turn/start 等的应答）。

    这些 response 不直接产出事件，但 turn/start 的 response 里有 turn_id，
    harness 会用 thread_id_of / turn_id_of 提取。
    """
    # error response
    if "error" in frame:
        error = frame.get("error") or {}
        if isinstance(error, Mapping):
            message = str(error.get("message") or "unknown error")
            acc.note(terminal_reason="failed", provider_data={"error": dict(error)})
            return MappedFrame(
                (
                    DiagnosticEvent(
                        level=DiagnosticLevel.ERROR,
                        message=f"codex app-server error: {message}",
                        data={"error": dict(error)},
                    ),
                ),
                terminal=True,
            )
    return MappedFrame()


# ---------------------------------------------------------------------------
# notification 映射
# ---------------------------------------------------------------------------


def _apply_item_started(
    params: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedFrame:
    """item/started：记录 item 类型，部分类型立即产出事件。"""
    item = params.get("item") or {}
    if not isinstance(item, Mapping):
        return MappedFrame()

    item_id = str(item.get("id") or "")
    item_type = str(item.get("type") or "")
    if item_id:
        state.item_types[item_id] = item_type

    if item_type == "commandExecution":
        # 命令执行开始 → tool_started
        call_id = item_id
        command = str(item.get("command") or "")
        # command 格式: "/bin/bash -lc 'echo hello'" → 提取实际命令
        name = "bash"
        arguments: dict[str, Any] = {"command": command}
        emitted = acc.tool_started(call_id=call_id, name=name, arguments=arguments)
        return MappedFrame((emitted,) if emitted else ())

    return MappedFrame()


def _apply_item_completed(
    params: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedFrame:
    """item/completed：根据 item 类型产出终态事件。"""
    item = params.get("item") or {}
    if not isinstance(item, Mapping):
        return MappedFrame()

    item_id = str(item.get("id") or "")
    item_type = str(item.get("type") or "")
    # 优先用 started 时记录的类型，completed 帧里也有 type（已验证一致）
    if not item_type and item_id in state.item_types:
        item_type = state.item_types[item_id]

    if item_type == "agentMessage":
        # 助手消息完成 → text_snapshot（final）
        text = str(item.get("text") or "")
        if text:
            state.message_seq += 1
            key = f"m{state.message_seq}"
            emitted = acc.text_snapshot(key=key, text=text)
            return MappedFrame((emitted,) if emitted else ())
        return MappedFrame()

    if item_type == "reasoning":
        # 思考完成 → text_snapshot（reasoning channel）
        # reasoning 的 summary 是数组，每个是一段思考摘要
        summary = item.get("summary") or []
        if isinstance(summary, list) and summary:
            text = " ".join(str(s) for s in summary if s)
            if text:
                state.reasoning_slots += 1
                key = f"r{state.reasoning_slots}"
                emitted = acc.text_snapshot(
                    key=key, text=text, channel=OutputChannel.REASONING
                )
                return MappedFrame((emitted,) if emitted else ())
        return MappedFrame()

    if item_type == "commandExecution":
        # 命令执行完成 → tool_completed
        call_id = item_id
        output = str(item.get("aggregatedOutput") or "")
        exit_code = item.get("exitCode")
        is_error = exit_code is not None and int(exit_code) != 0
        emitted = acc.tool_completed(
            call_id=call_id, result=output, is_error=is_error
        )
        return MappedFrame((emitted,) if emitted else ())

    if item_type == "fileChange":
        # 文件修改完成 → tool_completed
        call_id = item_id
        emitted = acc.tool_completed(call_id=call_id, result="file modified")
        return MappedFrame((emitted,) if emitted else ())

    if item_type == "mcpToolCall":
        # MCP 工具调用完成 → tool_completed
        call_id = item_id
        output = str(item.get("output") or "")
        emitted = acc.tool_completed(call_id=call_id, result=output)
        return MappedFrame((emitted,) if emitted else ())

    # userMessage / 其他类型不产出事件
    return MappedFrame()


def _apply_agent_message_delta(
    params: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedFrame:
    """item/agentMessage/delta：助手消息增量 → text_delta。"""
    delta = str(params.get("delta") or "")
    if not delta:
        return MappedFrame()
    state.text_slots += 1
    key = f"m{state.message_seq}{state.text_slots}"
    emitted = acc.text_delta(key=key, text=delta)
    return MappedFrame((emitted,) if emitted else ())


def _apply_reasoning_delta(
    params: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedFrame:
    """item/reasoning/textDelta：思考增量 → text_delta（reasoning channel）。"""
    delta = str(params.get("delta") or "")
    if not delta:
        return MappedFrame()
    state.reasoning_slots += 1
    key = f"r{state.reasoning_slots}"
    emitted = acc.text_delta(
        key=key, text=delta, channel=OutputChannel.REASONING
    )
    return MappedFrame((emitted,) if emitted else ())


def _apply_command_output_delta(
    params: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedFrame:
    """item/commandExecution/outputDelta：命令输出增量。

    不直接产出事件——命令的最终输出在 item/completed 的 aggregatedOutput 里。
    delta 只用于实时展示（如果前端需要的话），这里忽略。
    """
    return MappedFrame()


def _apply_token_usage(
    params: Mapping[str, Any], acc: TurnAccumulator
) -> MappedFrame:
    """thread/tokenUsage/updated：usage 更新。"""
    usage = params.get("tokenUsage") or {}
    if not isinstance(usage, Mapping):
        return MappedFrame()
    total = usage.get("total") or {}
    if not isinstance(total, Mapping):
        return MappedFrame()
    last = usage.get("last") or {}
    if not isinstance(last, Mapping):
        last = {}
    acc.set_usage(
        input_tokens=int(total.get("inputTokens") or 0),
        output_tokens=int(total.get("outputTokens") or 0),
        cached_input_tokens=int(total.get("cachedInputTokens") or 0),
        reasoning_tokens=int(total.get("reasoningOutputTokens") or 0),
        provider_data=dict(usage),
    )
    return MappedFrame()


def _apply_error_notification(
    params: Mapping[str, Any], acc: TurnAccumulator
) -> MappedFrame:
    """error notification：codex 的非致命错误（如 transient "Reconnecting..."）。"""
    message = str(params.get("message") or "")
    if message:
        return MappedFrame(
            (
                DiagnosticEvent(
                    level=DiagnosticLevel.WARNING,
                    message=f"codex: {message}",
                    data=dict(params),
                ),
            )
        )
    return MappedFrame()


def _apply_turn_completed(
    frame: Mapping[str, Any],
    params: Mapping[str, Any],
    acc: TurnAccumulator,
) -> MappedFrame:
    """turn/completed：轮次完成终态。"""
    turn = params.get("turn") or {}
    if isinstance(turn, Mapping):
        status = str(turn.get("status") or {})
        if isinstance(status, Mapping):
            status_type = str(status.get("type") or "completed")
        else:
            status_type = str(status)
    else:
        status_type = "completed"

    acc.note(
        stop_reason="end_turn",
        terminal_reason="completed",
        num_turns=1,
    )
    return MappedFrame(terminal=True)


def _apply_turn_failed(
    frame: Mapping[str, Any],
    params: Mapping[str, Any],
    acc: TurnAccumulator,
) -> MappedFrame:
    """turn/failed：轮次失败终态。"""
    error = params.get("error") or {}
    if isinstance(error, Mapping):
        message = str(error.get("message") or "turn failed")
    else:
        message = str(error) if error else "turn failed"

    acc.note(
        stop_reason="error",
        terminal_reason="failed",
        provider_data={"error": dict(error) if isinstance(error, Mapping) else str(error)},
    )
    return MappedFrame(terminal=True)


# ---------------------------------------------------------------------------
# 终态 → outcome
# ---------------------------------------------------------------------------


def result_to_outcome(
    frame: Mapping[str, Any],
) -> tuple[str, dict[str, Any]]:
    """从 turn/completed 或 turn/failed 帧提取 outcome。

    Returns:
        (kind, detail)：kind 是 ``completed`` / ``failed`` / ``interrupted``，
        detail 是给 TurnResult 的附加信息。
    """
    method = str(frame.get("method") or "")
    params = frame.get("params") or {}
    if not isinstance(params, Mapping):
        params = {}

    if method == "turn/failed":
        error = params.get("error") or {}
        message = str(error.get("message") or "turn failed") if isinstance(error, Mapping) else str(error)
        status = classify(
            http_status=None,
            provider_code=str(error.get("code") or "") if isinstance(error, Mapping) else None,
        )
        return status, {"message": message, "reason": "failed"}

    # turn/completed
    turn = params.get("turn") or {}
    if isinstance(turn, Mapping):
        status = turn.get("status") or {}
        if isinstance(status, Mapping):
            status_type = str(status.get("type") or "completed")
        else:
            status_type = str(status)
    else:
        status_type = "completed"

    if status_type == "interrupted":
        return "interrupted", {"reason": "interrupted"}

    return "completed", {}
