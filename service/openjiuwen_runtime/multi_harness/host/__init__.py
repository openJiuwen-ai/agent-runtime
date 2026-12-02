"""宿主侧服务：会话层、检查点存储。provider 不感知这一层。"""

from __future__ import annotations

from .checkpoint_store import (
    GatewayDbCheckpointSink,
    InMemoryCheckpointSink,
    build_checkpoint_sink,
    gateway_db_url,
)
from .sessions import (
    SessionCapacityError,
    SessionEntry,
    SessionLimits,
    SessionRegistry,
)

__all__ = [
    "SessionRegistry",
    "SessionEntry",
    "SessionLimits",
    "SessionCapacityError",
    "build_checkpoint_sink",
    "gateway_db_url",
    "GatewayDbCheckpointSink",
    "InMemoryCheckpointSink",
]
