"""检查点：会话被回收后重建所需的最小状态。

框架对 ``data`` 的内容**不透明**——只有产出它的那个 provider 认识。宿主原样存、
原样取。这条是"框架不预设任何一家"的直接体现：Claude Code 存的是它自己的会话
标识，另一家可能存一整段对话上下文，框架不去统一。

幂等与并发：同 ``checkpoint_id`` 重放返回原结果；在相同或更低 ``sequence`` 上写
不同内容，或乐观版本校验失败，抛 :class:`~.errors.CheckpointConflict`。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Protocol, runtime_checkable

__all__ = [
    "MAX_CHECKPOINT_BYTES",
    "CheckpointReason",
    "Checkpoint",
    "CheckpointReceipt",
    "CheckpointSink",
]

#: 单个检查点的大小上限。超限说明 provider 想把对话全文塞进来，那应当走宿主的
#: 消息存储而不是检查点。
MAX_CHECKPOINT_BYTES = 4 * 1024 * 1024


class CheckpointReason(str, Enum):
    """触发写检查点的原因，便于宿主做保留策略。"""

    SESSION_STARTED = "session_started"
    TURN_COMPLETED = "turn_completed"
    PROVIDER_REQUESTED = "provider_requested"


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """一份版本化快照。

    Attributes:
        provider: 归属 provider 名；只有同名 provider 能解释 ``data``。
        schema_version: provider 私有的格式版本，框架不解释。
        agent_id / host_session_id: 作用域校验用，防止把 A 会话的检查点喂给 B。
        sequence: 同作用域内单调递增。
        data: 不透明载荷。
        provider_session_id: provider 侧的会话标识，便于排查。
        revision: 存储层乐观并发版本。
    """

    provider: str
    agent_id: str
    host_session_id: str
    checkpoint_id: str
    sequence: int
    data: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    schema_version: str = "1"
    provider_session_id: str | None = None
    revision: str | None = None

    def __post_init__(self) -> None:
        from .errors import ProtocolError

        if self.sequence < 0:
            raise ProtocolError("checkpoint sequence must be >= 0")
        for name in ("provider", "agent_id", "host_session_id", "checkpoint_id"):
            if not str(getattr(self, name)).strip():
                raise ProtocolError(f"checkpoint {name} must be non-empty")

    def size_bytes(self) -> int:
        """载荷序列化后的大小。

        不在 ``__post_init__`` 里做这件事：构造检查点在每轮结束的热路径上，而全量
        序列化并不便宜。由写入方在真正要落盘时调用。
        """
        return len(json.dumps(dict(self.data), ensure_ascii=False).encode("utf-8"))

    def validate_size(self) -> None:
        from .errors import ProtocolError

        size = self.size_bytes()
        if size > MAX_CHECKPOINT_BYTES:
            raise ProtocolError(
                f"checkpoint {self.checkpoint_id} is {size} bytes, "
                f"over the {MAX_CHECKPOINT_BYTES} limit"
            )

    def in_scope_of(self, *, agent_id: str, host_session_id: str, provider: str) -> bool:
        """是否属于给定作用域。恢复前必须检查，否则会串会话。"""
        return (
            self.provider == provider
            and self.agent_id == agent_id
            and self.host_session_id == host_session_id
        )


@dataclass(frozen=True, slots=True)
class CheckpointReceipt:
    """写入回执。"""

    checkpoint_id: str
    sequence: int
    revision: str | None = None


@runtime_checkable
class CheckpointSink(Protocol):
    """由**宿主**实现的检查点存储。"""

    async def save(
        self,
        checkpoint: Checkpoint,
        *,
        reason: CheckpointReason,
        expected_revision: str | None = None,
    ) -> CheckpointReceipt:
        """持久化一份检查点。

        Raises:
            CheckpointConflict: 序号回退或乐观版本校验失败。
        """
        ...
