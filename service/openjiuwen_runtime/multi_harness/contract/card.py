"""能力卡片：harness 与宿主互相声明自己能提供什么。

**双向声明**是本契约的核心机制，也是"框架不预设任何一家 harness"的保证：

- harness 用 :class:`HarnessCard` 声明自己会什么；
- 宿主用 :class:`HostCapability` 声明自己提供什么服务。

两边都不猜对方。最能说明价值的例子是 :attr:`HostCapability.MODEL_REQUEST_OBSERVATION`：
宿主不声明要消费模型请求观测，provider 就**不会**去开厂商侧那条旁路通道，整条
开销省掉。单向声明（只有 harness 报能力）做不到这件事。

能力位的准入标准：**至少两个不同厂商的 harness 需要它**。只有一家需要的东西放
provider 自己的 config，不要进这张表。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping

__all__ = [
    "PROTOCOL_VERSION",
    "Capability",
    "HostCapability",
    "ResourceProfile",
    "HarnessCard",
]

#: 线协议版本。provider 声明自己兼容哪些版本，宿主启动时校验。
PROTOCOL_VERSION = "1.0"


class Capability(str, Enum):
    """harness 可以声明的可选能力。

    未在卡片里声明的能力，调用对应方法会抛 :class:`~.errors.UnsupportedCapability`；
    宿主应当先预检再走降级，而不是捕获异常试探。
    """

    #: 可以把新输入注入**正在执行**的一轮（而不是排到下一轮）。
    STEER = "steer"
    #: 可以请求优雅中止：让 harness 自己收尾并给出一个终态结果。
    GRACEFUL_ABORT = "graceful_abort"
    #: 可以强制中止：不等收尾，立即断开。
    FORCE_ABORT = "force_abort"
    #: provider 侧会话跨轮存活（不是每轮重开一个进程/连接）。
    PERSISTENT_SESSION = "persistent_session"
    #: 可以导出/恢复版本化快照，用于会话被回收后重建。
    CHECKPOINT = "checkpoint"
    #: 可以接受宿主下发的工具清单（宿主的工具，在宿主权限下执行）。
    HOST_TOOLS = "host_tools"
    #: 可以挂载 MCP server。
    MCP_TOOLS = "mcp_tools"
    #: 可以在会话中途切换模型或推理强度。
    MODEL_SELECTION = "model_selection"
    #: 可以列出自己支持的模型目录。
    MODEL_DISCOVERY = "model_discovery"
    #: 可以被重定向到宿主指定的模型端点（而不是只能用自带登录）。
    ENDPOINT_MODELS = "endpoint_models"


class HostCapability(str, Enum):
    """宿主可以提供的服务。

    harness 读 :attr:`HarnessContext.host_capabilities` 自适应：缺了某项不应当报错，
    而应当降级（例如宿主不提供工具审批时，provider 要么走自己的策略，要么把工具
    调用变成一条给模型看的错误消息）。
    """

    #: 宿主能持久化检查点。
    CHECKPOINT_SINK = "checkpoint_sink"
    #: 宿主提供工具清单与执行（见 :class:`~.interactions.ToolCallRequest`）。
    HOST_TOOLS = "host_tools"
    #: 宿主能下发 MCP server 配置。
    MCP_SERVERS = "mcp_servers"
    #: 宿主能回答工具审批请求。
    TOOL_APPROVAL = "tool_approval"
    #: 宿主能向用户提问并取回答案。
    USER_INPUT = "user_input"
    #: 宿主消费模型请求级观测；不声明则 provider 不开旁路通道。
    MODEL_REQUEST_OBSERVATION = "model_request_observation"


@dataclass(frozen=True, slots=True)
class ResourceProfile:
    """单个会话的资源画像，由 harness 申报。

    会话层据此换算"这个进程还能再开几个会话"，并把上限上报给编排层，使两层闸门
    对齐而不是各算一套。

    这条之所以必须进契约：外挂 CLI 型 harness **每个会话拖一个厂商子进程**，100 个
    并发会话就是 100 个进程。按"会话数"计量的闸门看不见这件事。

    Attributes:
        subprocesses: 单会话拉起的子进程数；纯进程内实现填 0。
        rss_mb: 单会话常驻内存量级（MiB），用于容量估算，不要求精确。
        exclusive_port: 单会话是否独占一个本地端口。
    """

    subprocesses: int = 0
    rss_mb: int = 0
    exclusive_port: bool = False

    def __post_init__(self) -> None:
        if self.subprocesses < 0:
            raise ValueError("subprocesses must be >= 0")
        if self.rss_mb < 0:
            raise ValueError("rss_mb must be >= 0")


@dataclass(frozen=True, slots=True)
class HarnessCard:
    """一个 harness 实现的静态身份与能力声明。

    卡片是**类级**常量，不随实例变化：宿主需要在创建实例之前就知道该不该创建它。

    Attributes:
        name: provider 标识，同时是检查点的归属键。
        implementation_version: 适配器自身版本（不是厂商版本）。
        protocol_version: 本适配器针对哪个协议版本编写。
        compatible_protocol_versions: 兼容的协议版本集合，必须含 ``protocol_version``。
        capabilities: 声明支持的可选能力。
        required_host_capabilities: 缺一个就拒绝启动。
        optional_host_capabilities: 有则用、无则降级。
        resource_profile: 单会话资源画像。
        accepted_manifest_sections: 本 provider 能消费的清单段名。

            框架**不预设**存在哪些段。宿主把专家包里 provider 不认的段丢弃或报错，
            依据就是这个集合——而不是框架里硬编码"某某段只有某家能用"。
    """

    name: str
    implementation_version: str
    protocol_version: str = PROTOCOL_VERSION
    compatible_protocol_versions: frozenset[str] = frozenset({PROTOCOL_VERSION})
    capabilities: frozenset[Capability] = frozenset()
    required_host_capabilities: frozenset[HostCapability] = frozenset()
    optional_host_capabilities: frozenset[HostCapability] = frozenset()
    resource_profile: ResourceProfile = field(default_factory=ResourceProfile)
    accepted_manifest_sections: frozenset[str] = frozenset({"prompt", "skills", "mcps", "model"})
    #: 租户目录名前缀。三家 harness 各自不同（``codex_`` / ``claude_`` / ``dsh_``），
    #: 用来在同一 ``MULTI_HARNESS_WORKSPACE`` 下区分不同 harness 的租户目录，
    #: 对齐 agentserver 的 ``profile_<tenant_key>`` 命名约定。
    tenant_dir_prefix: str = ""
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("card name must be a non-empty string")
        if self.protocol_version not in self.compatible_protocol_versions:
            raise ValueError(
                f"{self.name}: compatible_protocol_versions must include "
                f"protocol_version {self.protocol_version!r}"
            )
        overlap = self.required_host_capabilities & self.optional_host_capabilities
        if overlap:
            names = ", ".join(sorted(c.value for c in overlap))
            raise ValueError(f"{self.name}: host capability cannot be both required and optional: {names}")

    def supports(self, capability: Capability) -> bool:
        """是否声明了该能力。宿主调用前应当先问这一句。"""
        return capability in self.capabilities

    def validate_host(
        self,
        *,
        protocol_version: str,
        host_capabilities: frozenset[HostCapability],
    ) -> None:
        """启动前校验宿主侧是否满足要求；不满足抛 :class:`~.errors.ProtocolError`。

        这里**快速失败**是刻意的：缺必需能力还硬启动，故障会推迟到第一次工具调用
        才暴露，那时已经拉起了厂商子进程，排查成本高得多。
        """
        from .errors import ProtocolError

        if protocol_version not in self.compatible_protocol_versions:
            raise ProtocolError(
                f"{self.name}: host speaks protocol {protocol_version!r}, "
                f"adapter supports {sorted(self.compatible_protocol_versions)}"
            )
        missing = self.required_host_capabilities - host_capabilities
        if missing:
            names = ", ".join(sorted(c.value for c in missing))
            raise ProtocolError(f"{self.name}: host is missing required capabilities: {names}")
