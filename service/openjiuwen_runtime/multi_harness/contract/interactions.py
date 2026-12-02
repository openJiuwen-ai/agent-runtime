"""交互：需要**阻塞等待答复**的控制面。

和事件流的区别是硬性的：

==========  ====================  ========================
            事件流                 交互通道
==========  ====================  ========================
语义        观察                   控制
可丢弃      是（按保留级别）        **否**
可合并      是                     **否**
时序        可延迟                 调用方 await 在那里
==========  ====================  ========================

工具审批走这里，不走事件流。理由：审批决定了 harness 下一步能不能动，压力下丢
一个审批请求会让一轮永远挂住；而丢一个输出增量只是少显示几个字。

超时由宿主侧看门狗负责（见 ``deadline_at``）。契约给出字段和取消原因，但**不规定
谁计时**容易变成谁都不计时，所以框架的审批服务必须实现它。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

__all__ = [
    "ResponseStatus",
    "ApprovalDecision",
    "CancelReason",
    "ToolApprovalRequest",
    "ToolApprovalResponse",
    "UserInputRequest",
    "UserInputResponse",
    "HostToolCallRequest",
    "HostToolCallResponse",
    "InteractionRequest",
    "InteractionResponse",
    "InteractionHandler",
    "validate_response",
]


class ResponseStatus(str, Enum):
    """非审批类交互的应答状态。"""

    COMPLETED = "completed"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    FAILED = "failed"


class ApprovalDecision(str, Enum):
    """工具审批的决定。"""

    #: 本次允许。
    ALLOW = "allow"
    #: 本会话内同类调用都允许，不再追问。
    ALLOW_FOR_SESSION = "allow_for_session"
    #: 拒绝本次，但这一轮继续（harness 会收到一条拒绝说明）。
    DENY = "deny"
    #: 拒绝并中止整轮。
    ABORT = "abort"


class CancelReason(str, Enum):
    """交互被取消的原因。"""

    PROVIDER_WITHDREW = "provider_withdrew"
    TURN_ABORTED = "turn_aborted"
    HARNESS_STOPPED = "harness_stopped"
    DEADLINE_EXCEEDED = "deadline_exceeded"


@dataclass(frozen=True, slots=True)
class _RequestBase:
    """所有交互请求的公共字段。"""

    request_id: str
    turn_id: str | None = None
    deadline_at: float | None = None

    def __post_init__(self) -> None:
        from .errors import ProtocolError

        if not self.request_id.strip():
            raise ProtocolError("interaction request_id must be non-empty")

    @property
    def expired(self) -> bool:
        return self.deadline_at is not None and time.time() > self.deadline_at


@dataclass(frozen=True, slots=True)
class ToolApprovalRequest(_RequestBase):
    """harness 想调一个工具，请宿主裁决。"""

    tool_name: str = ""
    arguments: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    call_id: str | None = None
    title: str | None = None
    description: str | None = None
    provider_data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class ToolApprovalResponse:
    """审批结果。

    ``updated_arguments`` 非空表示"改了参数就批准"——宿主可以在放行前收窄参数
    （例如把一条 shell 命令限制到某个目录）。harness 必须用改后的参数执行。
    """

    request_id: str
    decision: ApprovalDecision
    updated_arguments: Mapping[str, Any] | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class UserInputRequest(_RequestBase):
    """harness 要问用户一个问题。"""

    prompt: str = ""
    choices: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UserInputResponse:
    request_id: str
    status: ResponseStatus
    content: str | None = None


@dataclass(frozen=True, slots=True)
class HostToolCallRequest(_RequestBase):
    """harness 要调一个**宿主提供**的工具，请宿主代为执行。

    宿主工具的执行走这条通道而不是另给一个"执行接口"，因为执行需要上下文：哪一轮、
    截止时间、能不能取消。只带 ``(call_id, name, arguments)`` 的接口拿不到这些，
    结果就是没人用它。
    """

    tool_name: str = ""
    arguments: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    call_id: str | None = None


@dataclass(frozen=True, slots=True)
class HostToolCallResponse:
    request_id: str
    status: ResponseStatus
    content: Any = None
    is_error: bool = False
    error_message: str | None = None


InteractionRequest = ToolApprovalRequest | UserInputRequest | HostToolCallRequest
InteractionResponse = ToolApprovalResponse | UserInputResponse | HostToolCallResponse

_EXPECTED: dict[type, type] = {
    ToolApprovalRequest: ToolApprovalResponse,
    UserInputRequest: UserInputResponse,
    HostToolCallRequest: HostToolCallResponse,
}


def validate_response(request: InteractionRequest, response: InteractionResponse) -> None:
    """校验应答与请求配对：类型要对得上，``request_id`` 要一致。"""
    from .errors import ProtocolError

    expected = _EXPECTED[type(request)]
    if not isinstance(response, expected):
        raise ProtocolError(
            f"interaction {request.request_id}: expected {expected.__name__}, "
            f"got {type(response).__name__}"
        )
    if response.request_id != request.request_id:
        raise ProtocolError(
            f"interaction response id mismatch: asked {request.request_id!r}, "
            f"answered {response.request_id!r}"
        )


@runtime_checkable
class InteractionHandler(Protocol):
    """由**宿主**实现：接住 harness 发来的交互请求并给出答复。

    实现方必须保证：返回配对类型、同一个 ``request_id``、并在 ``deadline_at`` 之前
    返回。:meth:`cancel` 必须幂等——harness 在中止一轮或停止时会无条件调它来释放
    宿主侧挂着的 UI 和资源。
    """

    async def handle(self, request: InteractionRequest) -> InteractionResponse:
        """处理一个交互请求并返回配对应答。"""
        ...

    async def cancel(self, request_id: str, *, reason: CancelReason) -> None:
        """取消一个还没答复的请求；幂等。"""
        ...
