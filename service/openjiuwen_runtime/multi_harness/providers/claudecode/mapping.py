"""Claude Code 线帧 → 协议事件。

**本模块的每条映射都来自对真实二进制的抓包**（Claude Code 2.1.332，
``-p --output-format stream-json --input-format stream-json --include-partial-messages``）。
凡是没抓到、按文档推断的，都在原地标注"未验证"。

已验证的帧序列（一轮）::

    system/init                     会话建立，带 session_id / tools / model
    system/status                   阶段提示（"requesting"）
    stream_event/message_start      一条助手消息开始，带初始 usage
    stream_event/content_block_start  块开始：text | tool_use | thinking
    stream_event/content_block_delta  块增量：text_delta | input_json_delta | thinking_delta
    assistant                       该消息的完整块（与增量重复，是快照）
    stream_event/content_block_stop   块结束
    stream_event/message_delta      累计 usage
    stream_event/message_stop       消息结束
    user                            工具结果：[{tool_use_id, type:"tool_result", content, is_error}]
    result/success                  **本轮终态**，带 stop_reason / usage / 耗时 / 成本

两个关键事实（已验证，决定了整个适配器的形状）：

- **CLI 跨轮存活**，``session_id`` 不变，每轮以一个 ``result`` 帧结束。所以
  ``_open_session`` 只拉起一次，turn 边界就是 ``result``。
- ``assistant`` 帧与 ``stream_event`` 增量**内容重复**。它是快照，必须经累加器去重，
  否则界面上每段文字会显示两遍。
"""

from __future__ import annotations

from typing import Any, Mapping

from ...contract.events import OutputChannel
from ...contract.results import TerminationKind
from ...kit.accumulator import TurnAccumulator
from ...kit.failures import classify

__all__ = [
    "user_input_frame",
    "control_response_frame",
    "is_turn_terminal",
    "session_id_of",
    "apply_frame",
    "result_to_outcome",
    "MappedFrame",
]


class MappedFrame:
    """一帧映射出来的东西：若干待发事件，以及是否终结本轮。"""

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


def user_input_frame(text: str, blocks: tuple[Mapping[str, Any], ...] = ()) -> dict[str, Any]:
    """构造一条用户输入帧（已验证可被接受）。"""
    content: list[dict[str, Any]] = []
    if text:
        content.append({"type": "text", "text": text})
    content.extend(dict(b) for b in blocks)
    if not content:
        content.append({"type": "text", "text": ""})
    return {"type": "user", "message": {"role": "user", "content": content}}


def control_response_frame(request_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """构造一条控制应答帧。

    **未验证**：本机环境的本地设置预授权了工具，无法触发真实的权限请求，因此这个
    形状来自 CLI 的 ``--permission-prompts host`` 文档约定而非抓包。消费侧对未知
    控制请求采取拒绝 + 诊断事件的保守处理（见 harness 模块），不会误放行。
    """
    return {
        "type": "control_response",
        "response": {"subtype": "success", "request_id": request_id, "response": dict(payload)},
    }


def is_turn_terminal(frame: Mapping[str, Any]) -> bool:
    """这帧是否终结本轮。已验证：``result`` 帧就是轮次边界。"""
    return frame.get("type") == "result"


def session_id_of(frame: Mapping[str, Any]) -> str | None:
    """从 ``system/init`` 帧取会话标识。"""
    if frame.get("type") == "system" and frame.get("subtype") == "init":
        value = frame.get("session_id")
        return str(value) if value else None
    return None


def apply_frame(frame: Mapping[str, Any], acc: TurnAccumulator) -> MappedFrame:
    """把一帧喂给累加器，返回待发事件。

    不认识的帧一律忽略而不报错：CLI 会随版本新增帧类型，报错等于把适配器绑死在
    某个 CLI 版本上。
    """
    kind = frame.get("type")

    if kind == "stream_event":
        return _apply_stream_event(frame.get("event") or {}, acc)
    if kind == "assistant":
        return _apply_assistant(frame, acc)
    if kind == "user":
        return _apply_tool_results(frame, acc)
    if kind == "result":
        return _apply_result(frame, acc)
    if kind == "control_request":
        return MappedFrame(control_request=frame)
    return MappedFrame()


def _apply_stream_event(event: Mapping[str, Any], acc: TurnAccumulator) -> MappedFrame:
    etype = event.get("type")
    index = event.get("index")

    if etype == "content_block_start":
        block = event.get("content_block") or {}
        if block.get("type") == "tool_use":
            call_id = str(block.get("id") or f"call-{index}")
            return MappedFrame(
                (
                    acc.tool_started(
                        call_id=call_id,
                        name=str(block.get("name") or ""),
                        arguments=block.get("input") or {},
                    ),
                )
            )
        return MappedFrame()

    if etype == "content_block_delta":
        delta = event.get("delta") or {}
        dtype = delta.get("type")
        if dtype == "text_delta":
            emitted = acc.text_delta(key=f"t{index}", text=str(delta.get("text") or ""))
            return MappedFrame((emitted,) if emitted else ())
        if dtype == "thinking_delta":
            emitted = acc.text_delta(
                key=f"r{index}",
                text=str(delta.get("thinking") or ""),
                channel=OutputChannel.REASONING,
            )
            return MappedFrame((emitted,) if emitted else ())
        # input_json_delta：工具入参在流式拼接中，等 assistant 帧给完整入参再发。
        return MappedFrame()

    if etype == "message_delta":
        usage = event.get("usage")
        if isinstance(usage, Mapping):
            return MappedFrame((_usage_event(usage, acc),))
        return MappedFrame()

    if etype == "message_start":
        message = event.get("message") or {}
        usage = message.get("usage")
        if isinstance(usage, Mapping):
            return MappedFrame((_usage_event(usage, acc),))
        return MappedFrame()

    return MappedFrame()


def _apply_assistant(frame: Mapping[str, Any], acc: TurnAccumulator) -> MappedFrame:
    """助手消息快照。

    与流式增量内容重复，所以文字走 ``text_snapshot`` 交给累加器去重；工具块则用来
    补齐入参——流式阶段只有空的 ``input``，完整入参只在这里出现。
    """
    content = (frame.get("message") or {}).get("content")
    if not isinstance(content, list):
        return MappedFrame()

    events: list[Any] = []
    for index, block in enumerate(content):
        if not isinstance(block, Mapping):
            continue
        btype = block.get("type")
        if btype == "text":
            emitted = acc.text_snapshot(key=f"t{index}", text=str(block.get("text") or ""))
            if emitted:
                events.append(emitted)
        elif btype == "thinking":
            emitted = acc.text_snapshot(
                key=f"r{index}",
                text=str(block.get("thinking") or ""),
                channel=OutputChannel.REASONING,
            )
            if emitted:
                events.append(emitted)
        elif btype == "tool_use":
            call_id = str(block.get("id") or "")
            if not call_id:
                continue
            arguments = block.get("input") or {}
            if call_id in acc.open_tools():
                emitted = acc.tool_updated(call_id=call_id, arguments=arguments)
            else:
                emitted = acc.tool_started(
                    call_id=call_id, name=str(block.get("name") or ""), arguments=arguments
                )
            if emitted:
                events.append(emitted)
    return MappedFrame(tuple(events))


def _apply_tool_results(frame: Mapping[str, Any], acc: TurnAccumulator) -> MappedFrame:
    """工具结果帧（已验证形状：``user`` 帧里装 ``tool_result`` 块）。"""
    content = (frame.get("message") or {}).get("content")
    if not isinstance(content, list):
        return MappedFrame()

    events: list[Any] = []
    for block in content:
        if not isinstance(block, Mapping) or block.get("type") != "tool_result":
            continue
        emitted = acc.tool_completed(
            call_id=str(block.get("tool_use_id") or ""),
            result=block.get("content"),
            is_error=bool(block.get("is_error")),
        )
        if emitted:
            events.append(emitted)
    return MappedFrame(tuple(events))


def _apply_result(frame: Mapping[str, Any], acc: TurnAccumulator) -> MappedFrame:
    """终态帧：记下厂商字段，并把最终用量定下来。"""
    acc.note(
        stop_reason=frame.get("stop_reason"),
        terminal_reason=frame.get("terminal_reason"),
        num_turns=frame.get("num_turns"),
        duration_ms=frame.get("duration_ms"),
        total_cost_usd=frame.get("total_cost_usd"),
        permission_denials=frame.get("permission_denials"),
    )
    events: list[Any] = []
    usage = frame.get("usage")
    if isinstance(usage, Mapping):
        events.append(_usage_event(usage, acc))
    # 补齐没闭合的工具条目，否则界面上会留一个永远转圈的卡片。
    for call_id in acc.open_tools():
        emitted = acc.tool_completed(call_id=call_id, result=None, is_error=True)
        if emitted:
            events.append(emitted)
    return MappedFrame(tuple(events), terminal=True)


def _usage_event(usage: Mapping[str, Any], acc: TurnAccumulator) -> Any:
    """已验证的用量字段名。

    注意 ``input_tokens`` **不含**缓存命中部分，缓存读写各有独立计数——对账时三者
    要分开看，所以原始字典整体留在 ``provider_data`` 里。
    """
    details = usage.get("output_tokens_details")
    reasoning = 0
    if isinstance(details, Mapping):
        reasoning = int(details.get("thinking_tokens") or 0)
    cached = int(usage.get("cache_read_input_tokens") or 0)
    return acc.set_usage(
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cached_input_tokens=cached,
        reasoning_tokens=reasoning,
        provider_data=dict(usage),
    )


def result_to_outcome(frame: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """判定终态类别。

    返回 ``("completed" | "interrupted" | "failed", 细节)``。

    已验证字段：``subtype`` / ``is_error`` / ``stop_reason`` / ``terminal_reason`` /
    ``result`` / ``api_error_status``。成功一轮的实测值是
    ``subtype="success"``、``is_error=false``、``stop_reason="end_turn"``、
    ``terminal_reason="completed"``。
    """
    subtype = str(frame.get("subtype") or "")
    terminal_reason = str(frame.get("terminal_reason") or "")
    is_error = bool(frame.get("is_error"))
    final_text = frame.get("result")
    final_text = final_text if isinstance(final_text, str) else None

    detail: dict[str, Any] = {"final_text": final_text}

    if terminal_reason in ("aborted", "cancelled", "interrupted"):
        detail["kind"] = TerminationKind.USER_ABORT
        return "interrupted", detail
    if terminal_reason == "timeout" or subtype == "error_max_turns":
        detail["kind"] = TerminationKind.TIMEOUT
        detail["reason"] = subtype or terminal_reason
        return "interrupted", detail

    if is_error or subtype.startswith("error"):
        status = frame.get("api_error_status")
        detail["category"] = classify(
            http_status=int(status) if isinstance(status, (int, str)) and str(status).isdigit() else None,
            provider_code=subtype or None,
        )
        detail["code"] = subtype or None
        detail["message"] = final_text or f"claude code failed: {subtype or 'unknown'}"
        return "failed", detail

    return "completed", detail
