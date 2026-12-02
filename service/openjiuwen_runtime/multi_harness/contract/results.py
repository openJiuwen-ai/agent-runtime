"""一轮执行的终态结果。

一轮（turn）= 一次被受理的输入推进到终止。谁来定义"终止"由 provider 决定，框架
不假设"一次请求对应一轮"——有的 harness 会把插话进来的消息并进当前这一轮，有的
会另起一轮，还有的自己内部有 turn/step 概念但与我们的 turn 不是一回事。

:class:`TurnResult` 的不变量由框架校验（见 ``__post_init__``），provider 产出不合法
的结果会在边界处就被拦下，而不是流到宿主那里变成难查的 UI 异常。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Sequence

__all__ = [
    "TurnStatus",
    "TerminationKind",
    "MessageRole",
    "ContentBlock",
    "TurnMessage",
    "TurnUsage",
    "TurnError",
    "TurnTermination",
    "TurnResult",
]


class TurnStatus(str, Enum):
    """一轮的终态。"""

    #: 正常跑完。
    COMPLETED = "completed"
    #: 被中止（用户取消、超时、策略拦截）。必须带 ``termination``。
    INTERRUPTED = "interrupted"
    #: 执行失败。必须带 ``error``。
    FAILED = "failed"


class TerminationKind(str, Enum):
    """中止的原因。"""

    USER_ABORT = "user_abort"
    TIMEOUT = "timeout"
    POLICY = "policy"
    PROVIDER = "provider"
    HARNESS_STOP = "harness_stop"


class MessageRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class ContentBlock:
    """消息里的一段内容。

    ``kind`` 是开放字符串而不是枚举：各家的内容类型差异很大（文本、思考、图片、
    工具调用……），框架不穷举。消费方按自己认识的 kind 分支，不认识的原样保留。
    """

    kind: str
    content: Any = None
    data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class TurnMessage:
    """一轮里产生的一条完整消息。"""

    role: MessageRole
    blocks: tuple[ContentBlock, ...] = ()
    message_id: str | None = None


@dataclass(frozen=True, slots=True)
class TurnUsage:
    """一轮的用量。

    各家口径不一致（有的 ``input_tokens`` 含缓存命中部分，有的不含），所以额外留
    ``provider_data`` 承载原始数值，便于对账时回溯。
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    provider_data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class TurnError:
    """失败信息。

    ``category`` 是归一化后的故障类别（见 kit.failures），宿主按它决定重试还是报错；
    ``message`` 给人看，外发前需脱敏。
    """

    message: str
    category: str
    code: str | None = None
    retryable: bool = False


@dataclass(frozen=True, slots=True)
class TurnTermination:
    """中止信息。"""

    kind: TerminationKind
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class TurnResult:
    """一轮的终态结果。

    ``messages`` 是无损输出，宿主要回放历史时用它。
    """

    status: TurnStatus
    turn_id: str
    messages: tuple[TurnMessage, ...] = ()
    usage: TurnUsage = field(default_factory=TurnUsage)
    error: TurnError | None = None
    termination: TurnTermination | None = None
    started_at: float = field(default_factory=time.time)
    completed_at: float = field(default_factory=time.time)
    provider_data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        from .errors import ProtocolError

        if self.status is TurnStatus.FAILED and self.error is None:
            raise ProtocolError(f"turn {self.turn_id}: FAILED result must carry an error")
        if self.status is not TurnStatus.FAILED and self.error is not None:
            raise ProtocolError(f"turn {self.turn_id}: only a FAILED result may carry an error")
        if self.status is TurnStatus.INTERRUPTED and self.termination is None:
            raise ProtocolError(f"turn {self.turn_id}: INTERRUPTED result must carry a termination")
        if self.completed_at < self.started_at:
            raise ProtocolError(f"turn {self.turn_id}: completed_at precedes started_at")

    @property
    def duration_ms(self) -> int:
        return int((self.completed_at - self.started_at) * 1000)


def build_completed(turn_id: str, **kwargs: Any) -> TurnResult:
    """正常完成。"""
    return TurnResult(status=TurnStatus.COMPLETED, turn_id=turn_id, **kwargs)


def build_failed(turn_id: str, error: TurnError, **kwargs: Any) -> TurnResult:
    """失败。"""
    return TurnResult(status=TurnStatus.FAILED, turn_id=turn_id, error=error, **kwargs)


def build_interrupted(turn_id: str, termination: TurnTermination, **kwargs: Any) -> TurnResult:
    """被中止。"""
    return TurnResult(
        status=TurnStatus.INTERRUPTED, turn_id=turn_id, termination=termination, **kwargs
    )
