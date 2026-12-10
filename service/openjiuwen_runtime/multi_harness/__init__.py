"""多 harness 宿主框架。

把不同 agent harness（Claude Code、DeepSeek Harness 等）接成可插拔的"大厨"，
共性能力沉在框架里，使新增一个 harness 的工作量最小。

本包**不依赖任何具体 harness**，也不依赖任何一家 agent 框架。

设计说明见同目录 ``ARCHITECTURE.md``。
"""

from __future__ import annotations

__all__ = ["contract", "kit"]
