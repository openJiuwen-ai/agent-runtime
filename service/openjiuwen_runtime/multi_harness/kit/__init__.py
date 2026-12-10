"""框架通用件：所有 harness 共用的实现，适配器直接继承/调用。

准入标准同契约层：**至少两个不同厂商的 harness 都需要它**。
"""

from __future__ import annotations

from .accumulator import TurnAccumulator
from .event_buffer import BufferedCursor, EventBuffer
from .failures import (
    FAILURE_CATEGORIES,
    RETRYABLE_CATEGORIES,
    classify,
    classify_http_status,
)
from .ndjson import DEFAULT_MAX_LINE_BYTES, NdjsonProcess
from .turn_runtime import PendingTurn, SerialTurnHarness

__all__ = [
    "EventBuffer",
    "BufferedCursor",
    "SerialTurnHarness",
    "PendingTurn",
    "TurnAccumulator",
    "NdjsonProcess",
    "DEFAULT_MAX_LINE_BYTES",
    "FAILURE_CATEGORIES",
    "RETRYABLE_CATEGORIES",
    "classify",
    "classify_http_status",
]
