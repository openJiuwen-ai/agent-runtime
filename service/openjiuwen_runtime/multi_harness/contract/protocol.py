"""SPI 本体：接一个 harness 要实现什么，宿主能调什么。

**必须实现的只有三个**：开会话、关会话、跑一轮。其余成员基类全部兜底，按能力
卡片的声明决定是放行还是抛 :class:`~.errors.UnsupportedCapability`。

这个切分不是拍脑袋的：现实中最薄的一个三方适配器，这三个钩子加起来约 107 行，
剩下的全是事件格式翻译和配置校验——那些才是真正的工作量，框架应当去减的也是
那些，而不是把钩子数量做多。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, AsyncIterator, Mapping, Protocol, runtime_checkable

from .card import HarnessCard, HostCapability, PROTOCOL_VERSION
from .checkpoints import Checkpoint, CheckpointSink
from .events import HarnessEvent
from .interactions import InteractionHandler
from .state import HarnessState

__all__ = [
    "DeliveryMode",
    "AbortMode",
    "ResumePolicy",
    "McpTransport",
    "McpServerConfig",
    "ToolDefinition",
    "HostToolCatalog",
    "HarnessInput",
    "SendReceipt",
    "HarnessContext",
    "EventCursor",
    "Harness",
    "HarnessProvider",
    "ModelChoice",
    "ModelOption",
    "ModelControl",
]


class DeliveryMode(str, Enum):
    """新输入相对当前这一轮怎么投递。"""

    #: 由框架判断：空闲则新起一轮，忙则排到下一轮。
    AUTO = "auto"
    #: 注入正在执行的这一轮（需要 ``STEER`` 能力）。
    STEER = "steer"
    #: 明确排到下一轮。
    FOLLOW_UP = "follow_up"


class AbortMode(str, Enum):
    GRACEFUL = "graceful"
    FORCE = "force"


class ResumePolicy(str, Enum):
    """启动时怎么对待传入的检查点。"""

    #: 忽略检查点，全新开始。
    NEW = "new"
    #: 有就续，没有就新开。
    RESUME_IF_AVAILABLE = "resume_if_available"
    #: 必须续上，续不上就报错（避免静默丢失上下文）。
    REQUIRE_RESUME = "require_resume"


class McpTransport(str, Enum):
    STDIO = "stdio"
    HTTP = "http"


@dataclass(frozen=True, slots=True)
class McpServerConfig:
    """一个 MCP server 的挂载配置。"""

    name: str
    transport: McpTransport
    command: tuple[str, ...] = ()
    url: str | None = None
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    headers: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        from .errors import ProtocolError

        if self.transport is McpTransport.STDIO and not self.command:
            raise ProtocolError(f"mcp server {self.name!r}: stdio transport needs a command")
        if self.transport is McpTransport.HTTP and not self.url:
            raise ProtocolError(f"mcp server {self.name!r}: http transport needs a url")


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """宿主工具的声明。

    只有声明，没有执行方法——执行走 :class:`~.interactions.HostToolCallRequest`，
    因为执行需要轮次、截止时间和取消能力这些上下文。
    """

    name: str
    description: str = ""
    input_schema: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@runtime_checkable
class HostToolCatalog(Protocol):
    """由宿主实现：告诉 harness 有哪些宿主工具可用。"""

    async def definitions(self) -> tuple[ToolDefinition, ...]:
        ...


@dataclass(frozen=True, slots=True)
class HarnessInput:
    """一次输入。

    ``blocks`` 承载结构化内容（图片、文件引用等）。多数 SDK 只吃字符串，降级由
    框架统一处理——关键是**绝不允许**静默退化成 ``str(dict)``，那会让模型读到一堆
    Python 字面量。

    ``request_id`` 是调用方给这次输入起的请求号（gateway 的 ``X-Request-Id``）。
    它不参与投递，provider 不必读；插话被接受后会原样出现在
    :class:`~.events.InputEvent` 里，供前端对账。
    """

    text: str = ""
    blocks: tuple[Mapping[str, Any], ...] = ()
    request_id: str = ""


@dataclass(frozen=True, slots=True)
class SendReceipt:
    """投递回执：这条输入落到了哪一轮。"""

    turn_id: str
    message_id: str
    accepted_mode: DeliveryMode
    #: STEER 回执专有：插话是否并进了 ``turn_id`` 那一轮。``False`` 表示 provider
    #: 打断了当前轮、没有收下这句插话（伪 steer）——宿主要把它按普通新消息重新
    #: 提交，回复从新的请求流里出；此时 ``turn_id`` 仍是被打断的那一轮。
    steer_merged: bool = True


@dataclass(frozen=True, slots=True)
class ModelChoice:
    """宿主侧的模型选择，**不含任何 provider 私有字段名**。

    由 provider 的 :meth:`HarnessProvider.model_config` 翻译成自家配置。这层间接是
    整套设计里最值钱的解耦：各家的凭证通道天差地别（有的走 SDK 参数，有的必须走
    命令行配置层因为环境变量会被自己的用户配置盖掉），而宿主侧代码一行不用变。
    """

    model: str | None = None
    effort: str | None = None
    api_base: str | None = None
    api_key: str | None = None


@dataclass(frozen=True, slots=True)
class ModelOption:
    """provider 报告的一个可用模型。"""

    name: str
    description: str = ""


@dataclass(frozen=True, slots=True)
class HarnessContext:
    """启动一个 harness 实例所需的全部信息。

    Attributes:
        agent_id: 逻辑智能体标识，用于检查点作用域。
        host_session_id: 宿主侧会话标识。
        system_prompt: 已渲染好的人设提示词。
        host_capabilities: 宿主提供哪些服务；harness 据此自适应。
        cwd: 工作目录。
        env: 环境变量。**可能含凭据，禁止写日志、禁止放进事件**。
        mcp_servers: 要挂载的 MCP server。
        tools: 宿主工具目录。
        interactions: 交互处理器（审批、提问、宿主工具执行）。
        checkpoint_sink: 检查点存储。
        checkpoint / resume_policy: 续跑输入。
    """

    agent_id: str
    host_session_id: str
    system_prompt: str = ""
    protocol_version: str = PROTOCOL_VERSION
    host_capabilities: frozenset[HostCapability] = frozenset()
    cwd: str | None = None
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    mcp_servers: tuple[McpServerConfig, ...] = ()
    tools: HostToolCatalog | None = None
    interactions: InteractionHandler | None = None
    checkpoint_sink: CheckpointSink | None = None
    checkpoint: Checkpoint | None = None
    resume_policy: ResumePolicy = ResumePolicy.NEW
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        from .errors import ProtocolError

        for name in ("agent_id", "host_session_id"):
            if not str(getattr(self, name)).strip():
                raise ProtocolError(f"context {name} must be non-empty")
        if self.resume_policy is ResumePolicy.REQUIRE_RESUME and self.checkpoint is None:
            raise ProtocolError("REQUIRE_RESUME needs a checkpoint")


class EventCursor(Protocol):
    """事件游标。

    **单消费者**：同一时刻只能有一个活跃游标，第二个会抛
    :class:`~.errors.HarnessStateError`。事件是有状态的流（序号单调、终态结束），
    多个消费者各读一半只会得到两份残缺的流。
    """

    def __aiter__(self) -> AsyncIterator[HarnessEvent]:
        ...

    async def __anext__(self) -> HarnessEvent:
        ...

    async def aclose(self) -> None:
        """释放游标租约；幂等。"""
        ...


@runtime_checkable
class Harness(Protocol):
    """一个 harness 实例对宿主暴露的接口。

    一个实例服务**一个会话**。这是刻意的：多会话由上层的会话层统一管理，如果让每个
    harness 自己管，每接一家就要重写一遍会话路由。
    """

    @property
    def card(self) -> HarnessCard:
        ...

    @property
    def state(self) -> HarnessState:
        ...

    @property
    def provider_session_id(self) -> str | None:
        """provider 侧的会话标识；未启动或不适用时为 ``None``。"""
        ...

    async def start(self, context: HarnessContext) -> None:
        ...

    async def stop(self) -> None:
        """停止并释放资源；幂等，且必须唤醒正在执行的一轮。"""
        ...

    def events(self) -> EventCursor:
        ...

    def turn_events(self, turn_id: str) -> AsyncIterator[HarnessEvent]:
        """只读某一轮的事件，从它的开始事件到终态事件。

        "一次请求读一轮"的消费方用它而不是 :meth:`events`：它不会读到更早轮次里
        没人看到底的残留事件。
        """
        ...

    async def send(self, content: HarnessInput, *, mode: DeliveryMode = DeliveryMode.AUTO) -> SendReceipt:
        ...

    async def abort(self, *, mode: AbortMode = AbortMode.GRACEFUL) -> None:
        ...

    async def export_checkpoint(self) -> Checkpoint | None:
        ...


@runtime_checkable
class ModelControl(Protocol):
    """可选：会话中途换模型 / 列模型目录。"""

    async def list_models(self) -> tuple[ModelOption, ...]:
        ...

    async def set_model(self, choice: ModelChoice) -> None:
        ...


@runtime_checkable
class HarnessProvider(Protocol):
    """工厂 SPI。按 entry point 发现，使新增一家 harness 不必改框架。"""

    @property
    def card(self) -> HarnessCard:
        ...

    def create(self, config: Mapping[str, Any]) -> Harness:
        ...

    def model_config(self, choice: ModelChoice) -> Mapping[str, Any]:
        """把宿主的抽象模型选择翻成自家 config 片段。"""
        ...
