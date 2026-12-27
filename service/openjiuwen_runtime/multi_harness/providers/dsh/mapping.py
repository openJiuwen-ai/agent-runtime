"""DSH SDK Notification → 协议事件。

**本模块的每条映射都来自对 DSH SDK 0.3.0rc2（``--profile sdk-minimal``）的实测抓包**，
以 SDK notification 的实际 payload 结构为准。

已验证的事件序列（一轮，简单对话）::

    session.event(agent/inbox/spliced)  用户消息投递
    session.status(running)             会话开始运行
    session.event(turn/start)           turn 1 开始
    session.event(step/start)           step 1 开始
    session.event(system/message)       system prompt（忽略，不外发）
    session.event(user/message) × N     用户消息 + system-reminder（忽略，不外发）
    session.event(request/header)       LLM 请求头（含 tools 定义，忽略）
    session.event(request/context)       LLM 上下文（忽略）
    session.event(session/title)         会话标题（忽略）
    session.event(assistant/message)     模型回复（content blocks: reasoning/text/tool-call）
    session.event(tool/call)             工具调用开始
    session.event(job/registered)        异步工具 job 注册（忽略，进度用）
    session.event(job/settled)           异步工具 job 完成（忽略，进度用）
    session.event(tool/result)           工具结果
    session.event(step/end)             step 1 结束
    session.event(turn/end)             turn 1 结束，带 reason.kind
    session.status(idle)                 会话回到空闲

和 headless 版的根本差异（决定了本模块的形状）:

- **输入是 Notification 不是 JSONL 帧**：SDK 的 ``on_notification`` 回调收到的
  是 ``Notification{method, payload}``。``session.event`` 的 ``payload.event`` 才是
  实际事件。``session.status`` / ``approval/request`` 等不走 ``session.event``。
- **无 final 帧**：终态由 ``RunResult.finish_reason`` 判定，不在 mapping 里。
  ``turn/end`` 的 ``reason.kind`` 只是 turn 级别的状态（completed/error），不是
  整个 ``session.run`` 的终态。
- **reasoning 在 assistant/message 里**：``assistant/message`` 的 ``content`` blocks
  里有 ``type=reasoning`` 的块。headless 版是独立的 ``thinking`` 事件 + stderr 流式增量。
  SDK 版不读 stderr，reasoning 从 ``assistant/message`` 的 content blocks 取。
- **tool 是斜杠不是下划线**：SDK 用 ``tool/call`` / ``tool/result``，headless 用
  ``tool_call`` / ``tool_result``。
- **usage 在 assistant/message 里**：``assistant/message.data.usage`` 带 token 用量
  （inputTokens/outputTokens/cacheReadTokens 等）。
"""

from __future__ import annotations

from typing import Any, Mapping

from ...contract.events import (
    DiagnosticEvent,
    DiagnosticLevel,
    OutputChannel,
    ProviderEvent,
)
from ...kit.accumulator import TurnAccumulator
from ...kit.failures import classify

__all__ = [
    "session_id_of_notification",
    "events_of_notification",
    "TurnState",
    "MappedEvent",
    "apply_event",
    "classify_error",
]


class MappedEvent:
    """一个事件映射出来的东西：若干待发事件，以及是否终结本轮。

    SDK 版的 ``terminal`` 恒为 ``False``——终态由 ``RunResult.finish_reason`` 判定，
    不在 mapping 里。保留这个字段是为了和 headless 版的接口形状一致。
    """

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


#: 需要忽略的 event type（SDK 内部事件，不外发给宿主）。
_IGNORED_TYPES = frozenset(
    {
        "agent/inbox/spliced",  # 用户消息投递（harness 自己发的 prompt 回响）
        "system/message",       # system prompt（SDK 内部组装）
        "user/message",         # 用户消息回响 + system-reminder（SDK 内部注入）
        "request/header",       # LLM 请求头（含 tools 定义）
        "request/context",       # LLM 上下文信息
        "session/title",         # 会话标题
        "job/registered",        # 异步工具 job 注册（进度用，不外发）
        "job/settled",           # 异步工具 job 完成（进度用，不外发）
    }
)


def session_id_of_notification(notification: Any) -> str | None:
    """从 notification 取 session_id。

    SDK 的 ``session.event`` 和 ``session.status`` 的 payload 都带 ``sessionId``。
    取首个即可（同一个 session.run 内 sessionId 不变）。
    """
    payload = _payload_of(notification)
    if payload is None:
        return None
    sid = payload.get("sessionId")
    return str(sid) if sid else None


def events_of_notification(notification: Any) -> list[dict[str, Any]]:
    """notification → events 列表。

    ``session.event`` 的 ``payload.event`` 本身就是 event dict；
    其他 method（``session.status`` 等）不产 event。approval 走 ``next_request()``，
    不是 notification，不在这里处理。
    """
    if _method_of(notification) != "session.event":
        return []
    payload = _payload_of(notification)
    if payload is None:
        return []
    ev = payload.get("event")
    if isinstance(ev, dict):
        return [ev]
    return []


class TurnState:
    """一轮内的映射状态。

    SDK 版的 ``assistant/message`` 是每步的 committed 快照（含 reasoning + text +
    tool-call blocks），不像 headless 的独立 ``text``/``thinking`` 事件。
    ``step`` 用来给每步的 answer 生成唯一 key（多步不互相覆盖）。
    """

    __slots__ = ("seen_tools", "step")

    def __init__(self) -> None:
        self.seen_tools: set[str] = set()
        self.step: int = 0


def apply_event(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState | None = None
) -> MappedEvent:
    """把一个 SDK event 喂给累加器，返回待发事件。

    不认识的事件一律忽略而不报错（和 codex/claudecode 同理）：DSH 会随版本新增事件
    类型，报错等于把适配器绑死在某个版本上。
    """
    kind = event.get("type")
    state = state or TurnState()

    if kind in _IGNORED_TYPES:
        return MappedEvent()

    if kind == "turn/start":
        return MappedEvent()

    if kind == "step/start":
        state.step = state.step + 1
        return MappedEvent()

    if kind == "assistant/message":
        return _apply_assistant_message(event, acc, state)

    if kind == "tool/call":
        return _apply_tool_call(event, acc, state)

    if kind == "tool/result":
        return _apply_tool_result(event, acc, state)

    if kind == "step/end":
        return _apply_step_end(event, acc, state)

    if kind == "turn/end":
        return _apply_turn_end(event, acc, state)

    if kind == "error":
        return _apply_error(event, acc)

    # 未知事件：透传给宿主，不丢数据（和 headless 版同理）
    return MappedEvent(
        (
            ProviderEvent(
                provider="dsh",
                event_type=str(kind or "unknown"),
                payload={"raw": dict(event)},
            ),
        )
    )


#: 拆块目标长度（字符）。中文按字符计，英文按单词计——15 大约 2-3 个中文字符串或
#: 2-3 个英文单词，够前端逐块渲染又不至于块太多（块数 × 30ms 延迟要可控）。
_REASONING_CHUNK_TARGET = 15

#: 拆块时的断点字符（中英文标点 + 空格）。
_REASONING_BREAK_CHARS = frozenset(" ，。、！？；：,.!?;:\n")


def _chunk_reasoning(text: str, target: int = _REASONING_CHUNK_TARGET) -> list[str]:
    """把 committed reasoning 文本拆成小块，模拟流式增量。

    SDK 的 ``assistant/message`` 一次性给完整 reasoning 文本，不像 codex/claudecode
    的 LLM API 原生流式逐 token 发。拆成小块后，harness 在每块之间加小延迟
    （~30ms），前端逐块渲染 reasoning 面板——效果上接近流式。

    拆法：按标点/空格断点切，块长尽量接近 ``target`` 但不硬切（不在词中间断）。
    """
    if not text:
        return []
    chunks: list[str] = []
    # 先按换行拆行，每行再按断点拆块
    for line in text.split("\n"):
        if not line:
            continue
        while len(line) > target:
            # 从 target 往前找断点，找不到就硬切（不无限回退）
            break_at = target
            for i in range(min(target, len(line)), max(target // 3, 1), -1):
                if line[i - 1] in _REASONING_BREAK_CHARS:
                    break_at = i
                    break
            chunks.append(line[:break_at])
            line = line[break_at:]
        if line:
            chunks.append(line)
    return chunks


def _extract_stream_chunks(
    data: Mapping[str, Any], block_type: str
) -> tuple[list[str], list[int]] | None:
    """从 ``assistant/message.data.stream`` 提取真实流式分块。

    SDK 的 runtime 在模型生成期间记录了流式 chunks，但 ``assistant/message``
    notification 是 committed-snapshot——等模型生成完整后才一次性发。stream 字段
    是 chunks 的历史记录，每个 ``reasoning-chunks`` / ``text-chunks`` entry 含：

    - ``texts``：分块文本列表（模型生成时的真实分块）
    - ``dt``：每个 chunk 相对前一个的时间间隔（毫秒）

    返回 ``(texts, dt_ms)``。两者长度相同。dt 的第一个值是相对 block-start 的
    延迟。提取失败或字段缺失返回 ``None``——调用方 fallback 到机械拆块。
    """
    stream = data.get("stream")
    if not isinstance(stream, list):
        return None
    chunks_key = f"{block_type}-chunks"  # "reasoning-chunks" / "text-chunks"
    all_texts: list[str] = []
    all_dt: list[int] = []
    for entry in stream:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("type") != chunks_key:
            continue
        texts = entry.get("texts")
        dt = entry.get("dt")
        if not isinstance(texts, list) or not isinstance(dt, list):
            continue
        if not texts:
            continue
        all_texts.extend(str(t) for t in texts)
        # dt 可能比 texts 短（最后一块无延迟），补 0 对齐
        dt_ints = [int(d) if isinstance(d, (int, float)) else 0 for d in dt]
        while len(dt_ints) < len(texts):
            dt_ints.append(0)
        all_dt.extend(dt_ints[: len(texts)])
    if not all_texts:
        return None
    return all_texts, all_dt


def _apply_assistant_message(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedEvent:
    """assistant/message event：模型回复（reasoning + text + tool-call blocks）。

    SDK 的 ``assistant/message.data.message.content`` 是 content blocks 列表，
    每个 block 有 ``type``：
    - ``reasoning``：推理文本（headless 版走 stderr 流式增量，SDK 版在这里取）
    - ``text``：正文
    - ``tool-call``：工具调用（``id`` / ``name`` / ``arguments``）

    一个 assistant/message 可以同时含多个 block（一个 step 的完整输出）。

    ``data.usage`` 带 token 用量（驼峰命名字段）。

    ``data.stream`` 是 runtime 记录的真实流式 chunks 历史（committed-snapshot
    notification 之前的逐块记录）。优先用它的 ``texts`` 作分块、``dt`` 作延迟
    节奏（见 :func:`_extract_stream_chunks`），让回放节奏接近模型生成时的真实流式。
    """
    data = event.get("data") or {}
    message = data.get("message") or {}
    content = message.get("content") or []
    events: list[Any] = []

    for block in content:
        if not isinstance(block, Mapping):
            continue
        block_type = block.get("type")
        if block_type == "reasoning":
            text = str(block.get("text") or "")
            if text:
                # 优先用 stream 字段的真实分块（模型生成时的分块节奏），
                # fallback 到机械拆块。stream 的 dt 由 harness 读取用作延迟。
                stream_chunks = _extract_stream_chunks(data, "reasoning")
                chunks = stream_chunks[0] if stream_chunks else _chunk_reasoning(text)
                # 防御：stream 分块可能拼起来不等于 text（空块/截断），校验长度
                if not chunks or "".join(chunks) != text:
                    chunks = _chunk_reasoning(text)
                # SDK 的 assistant/message 是 committed 快照（reasoning + text 一次性给全），
                # 不像 codex/claudecode 的 LLM API 原生流式逐 token 发。
                # 拆成小块 text_delta（不是 text_snapshot），让 harness 在每块之间加延迟
                # 模拟流式——前端有时间逐块渲染 reasoning 面板，不会被 answer 立即覆盖。
                # 每步用唯一 key（多步推理不互相覆盖）。
                key = f"reasoning-{max(state.step, 1)}"
                for chunk_text in chunks:
                    emitted = acc.text_delta(
                        key=key, text=chunk_text, channel=OutputChannel.REASONING
                    )
                    if emitted is not None:
                        events.append(emitted)
        elif block_type == "text":
            text = str(block.get("text") or "")
            if text:
                # Replay authoritative text in bounded batches, independent of
                # optional stream metadata. Slicing preserves all whitespace.
                # At 40ms per batch, cap added replay time near eight seconds.
                chunk_size = max(12, (len(text) + 199) // 200)
                key = f"answer-{max(state.step, 1)}"
                for offset in range(0, len(text), chunk_size):
                    emitted = acc.text_delta(
                        key=key,
                        text=text[offset:offset + chunk_size],
                        channel=OutputChannel.ANSWER,
                    )
                    if emitted is not None:
                        events.append(emitted)
        # tool-call block：由独立的 tool/call event 处理（不在这里重复 emit）

    # usage（assistant/message 带 token 用量）
    usage = data.get("usage")
    if isinstance(usage, Mapping):
        usage_event = _usage_event(usage, acc)
        if usage_event is not None:
            events.append(usage_event)

    return MappedEvent(tuple(events)) if events else MappedEvent()


def _apply_tool_call(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedEvent:
    """tool/call event：开工具卡片。用 callId 关联后续的 tool/result。"""
    data = event.get("data") or {}
    call_id = str(data.get("callId") or "")
    if not call_id:
        return MappedEvent()
    tool_name = str(data.get("name") or "unknown")
    arguments = data.get("arguments")
    # arguments 是 JSON 字符串（SDK 实测），尝试解析；解析失败就当字符串传
    if isinstance(arguments, str):
        import json

        try:
            arguments = json.loads(arguments)
        except (json.JSONDecodeError, ValueError):
            pass  # 保留原始字符串
    state.seen_tools.add(call_id)
    emitted = acc.tool_started(
        call_id=call_id,
        name=tool_name,
        arguments=arguments if isinstance(arguments, Mapping) else {},
    )
    return MappedEvent((emitted,) if emitted is not None else ())


def _apply_tool_result(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedEvent:
    """tool/result event：闭工具卡片，带结果。

    SDK 的 ``data.message`` 含：
    - ``toolCallId``：对应 tool/call 的 callId
    - ``isError``：是否错误（bool）
    - ``content``：结果文本数组（[{type: text, text: ...}]）
    - ``meta``：可选元数据（operation/path/cwd/diffs）
    """
    data = event.get("data") or {}
    message = data.get("message") or {}
    call_id = str(message.get("toolCallId") or message.get("callId") or "")
    if not call_id:
        return MappedEvent()

    is_error = bool(message.get("isError"))
    content = message.get("content") or []
    # content 是 [{type: text, text: ...}]，拼成字符串
    if isinstance(content, list):
        result_text = "\n".join(
            str(b.get("text") or "") for b in content if isinstance(b, Mapping)
        )
    else:
        result_text = str(content)

    meta = data.get("meta") or {}
    result: Any = result_text if not meta else {"text": result_text, "meta": dict(meta)}

    if call_id in state.seen_tools:
        emitted = acc.tool_completed(call_id=call_id, result=result, is_error=is_error)
        return MappedEvent((emitted,) if emitted is not None else ())
    # tool_call 被省略，直接收到 tool_result
    state.seen_tools.add(call_id)
    events: list[Any] = []
    started = acc.tool_started(call_id=call_id, name="unknown", arguments={})
    if started is not None:
        events.append(started)
    completed = acc.tool_completed(call_id=call_id, result=result, is_error=is_error)
    if completed is not None:
        events.append(completed)
    return MappedEvent(tuple(events)) if events else MappedEvent()


def _apply_step_end(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedEvent:
    """step/end event：step 结束。SDK 版的 usage 在 assistant/message 里，这里不重复。"""
    return MappedEvent()


def _apply_turn_end(
    event: Mapping[str, Any], acc: TurnAccumulator, state: TurnState
) -> MappedEvent:
    """turn/end event：turn 结束。

    SDK 的 ``turn/end.data.reason.kind`` 区分 ``completed`` / ``error``。
    但这不是 session.run 的终态——session.run 可能继续跑下一轮（排队 steer）。
    终态由 ``RunResult.finish_reason`` 判定（在 harness._finish 里）。

    这里只补齐没闭合的工具卡片（防止 UI 上永远转圈的卡片）。
    """
    events: list[Any] = []
    for call_id in acc.open_tools():
        emitted = acc.tool_completed(call_id=call_id, result=None, is_error=True)
        if emitted is not None:
            events.append(emitted)
    return MappedEvent(tuple(events)) if events else MappedEvent()


def _apply_error(event: Mapping[str, Any], acc: TurnAccumulator) -> MappedEvent:
    """error event：非终态错误。可能是 transient。

    SDK 版的 error event 形态需进一步确认（实测未触发到独立的 error event）。
    这里按 headless 版的形态处理：取 message，发 DiagnosticEvent，不标记终态。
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


def _usage_event(usage: Mapping[str, Any], acc: TurnAccumulator) -> Any:
    """已验证的用量字段名（SDK 0.3.0rc2 实测）。

    DSH 的用量字段（驼峰命名）：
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


def classify_error(message: str) -> str:
    """从错误消息粗判故障类别。

    DSH 的 error 消息是自由文本，没有结构化错误码。这里按关键词粗分，
    和 :func:`~...kit.failures.classify` 配合使用——后者用 HTTP 状态码。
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


# ---------- 内部工具 ----------


def _method_of(notification: Any) -> str:
    """从 notification 取 method（兼容 dict 和对象两种形态）。"""
    if hasattr(notification, "method"):
        return str(notification.method or "")
    if isinstance(notification, Mapping):
        return str(notification.get("method") or "")
    return ""


def _payload_of(notification: Any) -> Mapping[str, Any] | None:
    """从 notification 取 payload（兼容 dict 和对象两种形态）。"""
    if hasattr(notification, "payload"):
        p = notification.payload
        return p if isinstance(p, Mapping) else None
    if isinstance(notification, Mapping):
        p = notification.get("payload")
        return p if isinstance(p, Mapping) else None
    return None
