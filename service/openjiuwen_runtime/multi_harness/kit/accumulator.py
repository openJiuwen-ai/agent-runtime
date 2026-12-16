"""轮次累加器：把零散的厂商事件攒成一轮的完整结果。

每个适配器都要做同样四件事，而且做错的方式也一样：

1. **增量与快照去重**。大多数 harness 会先发一串文字增量，收尾再发一遍全量快照。
   直接转发就会在界面上重复显示一遍。正确做法是按输出块累计已发文本，快照与已发
   内容做前缀比对：只发差额，完全重复则丢弃。
2. **工具条目开闭配对**。工具调用的"开始"和"结束"往往隔着很多帧，中间还可能插入
   别的工具。要用调用 id 配对，而不是假设先开先闭。
3. **用量累加**。各家口径不一（有的给累计值，有的给增量），要归一成一个口径。
4. **终态结果组装**。消息列表、用量、耗时这些字段的拼装是死规矩。

适配器只负责"认识自家的帧"，把认出来的东西喂给累加器。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..contract.events import (
    ItemEvent,
    ItemPhase,
    ItemType,
    OutputChannel,
    OutputEvent,
    OutputOperation,
    UsageEvent,
)
from ..contract.results import (
    ContentBlock,
    MessageRole,
    TerminationKind,
    TurnError,
    TurnMessage,
    TurnResult,
    TurnTermination,
    TurnUsage,
    build_completed,
    build_failed,
    build_interrupted,
)

__all__ = ["TurnAccumulator"]


@dataclass
class _Block:
    """一个输出块的累计状态。"""

    output_id: str
    channel: OutputChannel
    text: str = ""


@dataclass
class _ToolItem:
    """一个工具条目的开闭状态。"""

    item_id: str
    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    closed: bool = False


class TurnAccumulator:
    """一轮的状态累加器。

    用法：适配器每认出一个厂商帧，就调对应的方法；方法返回**该发的协议事件**（没有
    可发的则返回 ``None``），适配器把它交给 ``emit``。轮次结束时调 ``build_*`` 拿结果。

    Args:
        turn_id: 本轮标识。
        started_at: 轮次开始时间，用于算耗时。
    """

    def __init__(self, turn_id: str, *, started_at: float | None = None) -> None:
        self._turn_id = turn_id
        self._started_at = started_at if started_at is not None else time.time()
        self._blocks: dict[str, _Block] = {}
        self._tools: dict[str, _ToolItem] = {}
        self._usage = TurnUsage()
        self._provider_data: dict[str, Any] = {}
        #: 最后一次“用户输入并入当前轮”时已存在的输出块（见 mark_input_boundary）。
        self._boundary_keys: frozenset[str] | None = None

    # ---------- 输出 ----------

    def text_delta(
        self,
        *,
        key: str,
        text: str,
        channel: OutputChannel = OutputChannel.ANSWER,
    ) -> OutputEvent | None:
        """一段文字增量。``key`` 是厂商侧的块标识（如内容块下标）。"""
        if not text:
            return None
        block = self._block(key, channel)
        block.text += text
        return OutputEvent(
            output_id=block.output_id,
            text=text,
            channel=block.channel,
            operation=OutputOperation.DELTA,
        )

    def text_snapshot(
        self,
        *,
        key: str,
        text: str,
        channel: OutputChannel = OutputChannel.ANSWER,
        final: bool = False,
    ) -> OutputEvent | None:
        """一段全量快照。

        去重规则：快照以已发内容为前缀时，只发差额（作为增量）；完全相同则不发；
        与已发内容冲突（说明厂商重写了这一块）时发完整快照并重置累计值。

        这是整个累加器最值钱的一段——它是"界面重复显示"这类问题的唯一来源。
        """
        if not text:
            return None
        block = self._block(key, channel)
        sent = block.text

        if text == sent:
            if not final:
                return None
            # 终值与已发内容相同：仍然发一帧 FINAL，让消费方知道这一块封口了。
            return OutputEvent(
                output_id=block.output_id,
                text=text,
                channel=block.channel,
                operation=OutputOperation.FINAL,
            )

        if text.startswith(sent):
            delta = text[len(sent) :]
            block.text = text
            return OutputEvent(
                output_id=block.output_id,
                text=delta if not final else text,
                channel=block.channel,
                operation=OutputOperation.FINAL if final else OutputOperation.DELTA,
            )

        # 冲突：厂商重写了这一块，整块替换。
        block.text = text
        return OutputEvent(
            output_id=block.output_id,
            text=text,
            channel=block.channel,
            operation=OutputOperation.FINAL if final else OutputOperation.SNAPSHOT,
        )

    def text_of(self, key: str) -> str:
        """某个输出块目前累计到的文本。"""
        block = self._blocks.get(str(key))
        return block.text if block is not None else ""

    def answer_text(self) -> str:
        """所有回答通道输出块拼起来的文本，按出现顺序。"""
        return "".join(
            b.text for b in self._blocks.values() if b.channel is OutputChannel.ANSWER
        )

    def mark_input_boundary(self) -> None:
        """记录一次“用户输入并入当前轮”的位置。

        插话并入正在跑的轮次后，此地产出的回答属于插话气泡之后的那条回复；
        而 ``chat.final`` 整体替换的正是那一条。终态文本若把插话前累计的
        回答也拼进来，用户就会看到插话前的回复出现在插话后的回复里。

        记的是边界时**已存在的块**，不是字符偏移：边界常落在某个尚未收口的块
        中间，那块随后会被 ``text_snapshot`` 用全文重写，按偏移切片会把插话前的
        字漏进终态；按块排除则与块后来怎么续写、怎么重写无关。
        ``build_completed`` / ``build_interrupted`` 经 :meth:`final_answer_text`
        取终态文本。
        """
        self._boundary_keys = frozenset(self._blocks)

    def final_answer_text(self) -> str:
        """终态回答文本：最后一次输入边界之后的回答（没有边界时是全部）。

        “之后”按块计：边界之后**新建**的回答块才计入；边界时已存在的块，无论
        后来被增量续写还是被快照重写，都算插话前的回答。多次插话取最后一次
        边界。
        """
        if self._boundary_keys is None:
            return self.answer_text()
        return "".join(
            b.text
            for key, b in self._blocks.items()
            if b.channel is OutputChannel.ANSWER and key not in self._boundary_keys
        )

    # ---------- 工具条目 ----------

    def tool_started(
        self,
        *,
        call_id: str,
        name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> ItemEvent:
        """工具调用开始。``call_id`` 用于后续配对。"""
        item = _ToolItem(item_id=call_id, name=name, arguments=dict(arguments or {}))
        self._tools[call_id] = item
        return ItemEvent(
            item_id=call_id,
            item_type=ItemType.TOOL.value,
            phase=ItemPhase.STARTED,
            data={"name": name, "arguments": item.arguments},
        )

    def tool_updated(self, *, call_id: str, arguments: Mapping[str, Any]) -> ItemEvent | None:
        """工具入参被补全（参数常常是流式拼出来的）。"""
        item = self._tools.get(call_id)
        if item is None or item.closed:
            return None
        item.arguments = dict(arguments)
        return ItemEvent(
            item_id=call_id,
            item_type=ItemType.TOOL.value,
            phase=ItemPhase.UPDATED,
            data={"name": item.name, "arguments": item.arguments},
        )

    def tool_completed(
        self,
        *,
        call_id: str,
        result: Any = None,
        is_error: bool = False,
    ) -> ItemEvent | None:
        """工具调用结束。

        配对不上（没见过这个 ``call_id``）时仍然产出一个条目——丢掉会让界面上留一个
        永远转圈的工具卡；但标记 ``unpaired`` 以便排查。
        """
        item = self._tools.get(call_id)
        if item is not None and item.closed:
            return None
        if item is None:
            data: dict[str, Any] = {"name": "", "unpaired": True}
        else:
            item.closed = True
            data = {"name": item.name, "arguments": item.arguments}
        data["result"] = result
        data["is_error"] = is_error
        return ItemEvent(
            item_id=call_id,
            item_type=ItemType.TOOL.value,
            phase=ItemPhase.COMPLETED,
            data=data,
        )

    def open_tools(self) -> tuple[str, ...]:
        """还没闭合的工具调用 id。轮次异常结束时用它补齐条目。"""
        return tuple(cid for cid, item in self._tools.items() if not item.closed)

    # ---------- 用量 ----------

    def set_usage(
        self,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        total_tokens: int | None = None,
        provider_data: Mapping[str, Any] | None = None,
    ) -> UsageEvent:
        """设置累计用量（覆盖语义）。

        各家给的几乎都是累计值；要加增量语义的 harness 自己先累加再调这里，统一成
        一个口径，宿主侧就不用为每家写一份判断。
        """
        current = self._usage
        total = total_tokens
        if total is None:
            total = (
                (input_tokens if input_tokens is not None else current.input_tokens)
                + (output_tokens if output_tokens is not None else current.output_tokens)
            )
        self._usage = TurnUsage(
            input_tokens=input_tokens if input_tokens is not None else current.input_tokens,
            output_tokens=output_tokens if output_tokens is not None else current.output_tokens,
            cached_input_tokens=(
                cached_input_tokens if cached_input_tokens is not None else current.cached_input_tokens
            ),
            reasoning_tokens=(
                reasoning_tokens if reasoning_tokens is not None else current.reasoning_tokens
            ),
            total_tokens=total,
            provider_data=dict(provider_data) if provider_data is not None else current.provider_data,
        )
        return UsageEvent(usage=self._usage, cumulative=True)

    @property
    def usage(self) -> TurnUsage:
        return self._usage

    def note(self, **values: Any) -> None:
        """记一些要带进终态结果 ``provider_data`` 的厂商字段。"""
        self._provider_data.update(values)

    # ---------- 终态 ----------

    def build_completed(self, *, final_text: str | None = None) -> TurnResult:
        return build_completed(self._turn_id, **self._common(final_text))

    def build_failed(
        self,
        *,
        message: str,
        category: str,
        code: str | None = None,
        retryable: bool = False,
        final_text: str | None = None,
    ) -> TurnResult:
        return build_failed(
            self._turn_id,
            TurnError(message=message, category=category, code=code, retryable=retryable),
            **self._common(final_text),
        )

    def build_interrupted(
        self,
        *,
        kind: TerminationKind,
        reason: str | None = None,
        final_text: str | None = None,
    ) -> TurnResult:
        return build_interrupted(
            self._turn_id,
            TurnTermination(kind=kind, reason=reason),
            **self._common(final_text),
        )

    def _common(self, final_text: str | None) -> dict[str, Any]:
        text = final_text if final_text is not None else self.final_answer_text()
        messages: tuple[TurnMessage, ...] = ()
        if text:
            messages = (
                TurnMessage(
                    role=MessageRole.ASSISTANT,
                    blocks=(ContentBlock(kind="text", content=text),),
                ),
            )
        return {
            "messages": messages,
            "usage": self._usage,
            "started_at": self._started_at,
            "provider_data": dict(self._provider_data),
        }

    # ---------- 内部 ----------

    def _block(self, key: str, channel: OutputChannel) -> _Block:
        key = str(key)
        block = self._blocks.get(key)
        if block is None:
            block = _Block(output_id=f"{self._turn_id}:{key}", channel=channel)
            self._blocks[key] = block
        return block
