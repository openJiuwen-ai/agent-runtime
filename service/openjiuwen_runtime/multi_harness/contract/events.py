"""事件模型：provider 向宿主汇报"正在发生什么"。

两条贯穿性约束：

1. **事件流是观察面，不是控制面。** 事件可以合并、可以丢（按保留级别）、可以延迟。
   凡是需要"停下来等一个答复"的（工具审批、向用户提问），走 :mod:`.interactions`
   的 await 通道，不要用事件流模拟。
2. **未知即透传，不是报错。** :class:`ProviderEvent` 和 :class:`UnknownEvent` 是两个
   逃生舱：前者给 provider 发自家特有的东西，后者给解码期遇到的新版本事件。两者
   都保证**不丢数据**，使新旧两端可以独立升级。

:class:`ItemEvent` 的 ``item_type`` 收成闭枚举加一个带前缀的扩展孔。裸字符串看似
灵活，实际结果是各家发各家的（``step``、``subagent``、还有直接透传厂商驼峰类型名
的），而消费侧只认得其中一个，其余全成了不可见噪音。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Union

from .results import TurnResult, TurnUsage
from .state import HarnessState

__all__ = [
    "OutputChannel",
    "OutputOperation",
    "ItemType",
    "ItemPhase",
    "TurnPhase",
    "DiagnosticLevel",
    "Retention",
    "OverflowPolicy",
    "OutputEvent",
    "ItemEvent",
    "UsageEvent",
    "TurnEvent",
    "StateEvent",
    "DiagnosticEvent",
    "InputEvent",
    "ProviderEvent",
    "UnknownEvent",
    "EventPayload",
    "HarnessEvent",
    "retention_of",
    "coalesce_key",
    "validate_item_type",
]


class OutputChannel(str, Enum):
    """输出属于哪条通道。前端据此分区渲染。"""

    #: 给用户看的正式回答。
    ANSWER = "answer"
    #: 推理过程 / 思考内容。
    REASONING = "reasoning"


class OutputOperation(str, Enum):
    """这次输出是增量还是快照。

    很多 harness 会先发一串增量，结束时再发一遍全量快照。直接转发就会重复显示，
    所以框架在累加器里按 ``output_id`` 做前缀比对去重——这个坑每家都会踩，不应当
    让每个适配器各踩一次。
    """

    DELTA = "delta"
    SNAPSHOT = "snapshot"
    FINAL = "final"


class ItemType(str, Enum):
    """结构化条目的类型。

    闭枚举保证宿主能穷尽处理。provider 要发枚举外的东西，用 ``provider:<name>``
    形式（见 :func:`validate_item_type`），宿主可以统一归到"未识别条目"而不是
    误当成工具调用。
    """

    TOOL = "tool"
    SUBAGENT = "subagent"
    STEP = "step"
    TODO = "todo"
    PLAN = "plan"


#: provider 扩展条目类型的前缀。
PROVIDER_ITEM_PREFIX = "provider:"


class ItemPhase(str, Enum):
    STARTED = "started"
    UPDATED = "updated"
    COMPLETED = "completed"


class TurnPhase(str, Enum):
    """一轮的生命周期阶段。终态必须携带与之匹配的 :class:`~.results.TurnResult`。"""

    STARTED = "started"
    FINISHED = "finished"
    ABORTED = "aborted"
    FAILED = "failed"


#: 终态阶段集合。到达其一，该轮的事件游标即结束。
TERMINAL_PHASES = frozenset({TurnPhase.FINISHED, TurnPhase.ABORTED, TurnPhase.FAILED})


class DiagnosticLevel(str, Enum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class Retention(str, Enum):
    """事件的保留级别，决定缓冲区满时怎么处理。"""

    #: 丢了会导致语义断裂，必须保留（宁可阻塞 provider）。
    REQUIRED = "required"
    #: 可以被同类后继事件覆盖（快照、累计用量）。
    COALESCIBLE = "coalescible"
    #: 压力下可丢（调试诊断）。
    BEST_EFFORT = "best_effort"


class OverflowPolicy(str, Enum):
    """缓冲区满时的策略。"""

    #: 一律阻塞生产者。
    BLOCK = "block"
    #: 先尝试合并可合并项，仍满则阻塞。
    COALESCE_OR_BLOCK = "coalesce_or_block"
    #: 先丢尽力级，再合并，仍满则阻塞。
    DROP_OR_COALESCE_OR_BLOCK = "drop_or_coalesce_or_block"


def validate_item_type(item_type: str) -> str:
    """校验条目类型合法：要么是枚举值，要么是 ``provider:<name>``。"""
    from .errors import ProtocolError

    if item_type in {t.value for t in ItemType}:
        return item_type
    if item_type.startswith(PROVIDER_ITEM_PREFIX) and len(item_type) > len(PROVIDER_ITEM_PREFIX):
        return item_type
    raise ProtocolError(
        f"invalid item_type {item_type!r}: expected one of "
        f"{sorted(t.value for t in ItemType)} or '{PROVIDER_ITEM_PREFIX}<name>'"
    )


@dataclass(frozen=True, slots=True)
class OutputEvent:
    """一段模型输出。

    ``output_id`` 标识同一个输出块的多次更新，去重与合并都以它为准。
    """

    output_id: str
    text: str
    channel: OutputChannel = OutputChannel.ANSWER
    operation: OutputOperation = OutputOperation.DELTA
    data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class ItemEvent:
    """结构化条目的生命周期变化（工具调用、子任务、待办……）。"""

    item_id: str
    item_type: str
    phase: ItemPhase
    data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        validate_item_type(self.item_type)


@dataclass(frozen=True, slots=True)
class UsageEvent:
    """用量更新。``cumulative`` 为真表示这是累计值而非增量。"""

    usage: TurnUsage
    cumulative: bool = True


@dataclass(frozen=True, slots=True)
class TurnEvent:
    """一轮的阶段变化。"""

    phase: TurnPhase
    result: TurnResult | None = None

    def __post_init__(self) -> None:
        from .errors import ProtocolError

        is_terminal = self.phase in TERMINAL_PHASES
        if is_terminal and self.result is None:
            raise ProtocolError(f"terminal turn phase {self.phase.value} must carry a result")
        if not is_terminal and self.result is not None:
            raise ProtocolError(f"non-terminal turn phase {self.phase.value} must not carry a result")


@dataclass(frozen=True, slots=True)
class StateEvent:
    """状态迁移。"""

    old: HarnessState
    new: HarnessState


@dataclass(frozen=True, slots=True)
class DiagnosticEvent:
    """诊断信息，不属于对话内容。"""

    level: DiagnosticLevel
    message: str
    data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class InputEvent:
    """一条输入并入了正在执行的那一轮（插话）。

    与其余事件不同，它由宿主产出而不是 provider：插话被 provider 接受后，框架在
    这一轮的事件流里记一笔，读这一轮的人才能按顺序看到"用户在这里插了一句话"。
    ``input_request_id`` 是这次输入自己的请求号，前端靠它认领"消息队列"里的那条
    消息；``content`` 是用户原话。
    """

    input_request_id: str
    content: str


@dataclass(frozen=True, slots=True)
class ProviderEvent:
    """provider 特有事件，带命名空间。

    宿主不认识也不会丢——这是"框架不预设任何一家"的实际体现：provider 有自己的
    概念时不必去改框架的枚举。
    """

    provider: str
    event_type: str
    payload: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    schema_version: str = "1"


@dataclass(frozen=True, slots=True)
class UnknownEvent:
    """解码期遇到的未知事件，无损透传。只由编解码层产生。"""

    event_type: str
    payload: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    schema_version: str = "1"


EventPayload = Union[
    OutputEvent,
    ItemEvent,
    UsageEvent,
    TurnEvent,
    StateEvent,
    DiagnosticEvent,
    InputEvent,
    ProviderEvent,
    UnknownEvent,
]

@dataclass(frozen=True, slots=True)
class HarnessEvent:
    """事件信封。

    ``sequence`` 在单个 harness 实例内单调递增，宿主据此检测丢失；``causation_ids``
    记录"这个事件是被什么引起的"，使宿主可以把工具调用挂回触发它的那次模型请求。

    信封由框架铸造，provider 只产出 ``payload``。
    """

    sequence: int
    payload: EventPayload
    timestamp: float = field(default_factory=time.time)
    turn_id: str | None = None
    item_id: str | None = None
    correlation_id: str | None = None
    causation_ids: tuple[str, ...] = ()
    provider_session_id: str | None = None

    def __post_init__(self) -> None:
        from .errors import ProtocolError

        if self.sequence < 0:
            raise ProtocolError("event sequence must be >= 0")
        if isinstance(self.payload, TurnEvent) and not self.turn_id:
            raise ProtocolError("turn lifecycle events must carry turn_id")


def retention_of(payload: EventPayload) -> Retention:
    """事件的保留级别。

    这是**产出方唯一允许**的判定入口：缓冲区据此决定满时丢谁、合并谁，provider
    不能自己标级别，否则压力下的行为会因 provider 而异。
    """
    if isinstance(payload, OutputEvent) and payload.operation is not OutputOperation.DELTA:
        return Retention.COALESCIBLE
    if isinstance(payload, UsageEvent) and payload.cumulative:
        return Retention.COALESCIBLE
    if isinstance(payload, DiagnosticEvent) and payload.level in (
        DiagnosticLevel.DEBUG,
        DiagnosticLevel.INFO,
    ):
        return Retention.BEST_EFFORT
    return Retention.REQUIRED


def coalesce_key(payload: EventPayload) -> tuple[str, str] | None:
    """可合并事件的归并键；不可合并返回 ``None``。

    两个键相同的事件，后者可以直接覆盖前者——例如同一个输出块的两次快照，只有
    最后一次有意义。
    """
    if retention_of(payload) is not Retention.COALESCIBLE:
        return None
    if isinstance(payload, OutputEvent):
        return ("output", payload.output_id)
    if isinstance(payload, UsageEvent):
        return ("usage", "")
    return None
