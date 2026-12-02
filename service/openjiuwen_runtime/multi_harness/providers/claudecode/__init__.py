"""Claude Code 适配器（Tier A）。

通过 CLI 的 ``stream-json`` 双向协议驱动，不依赖语言 SDK。事件映射依据对真实
二进制（Claude Code 2.1.332）的抓包，见 :mod:`.mapping` 的模块文档。
"""

from __future__ import annotations

from .harness import CARD, ClaudeCodeHarness
from .options import ClaudeCodeConfig
from .provider import ClaudeCodeProvider

__all__ = ["ClaudeCodeHarness", "ClaudeCodeConfig", "ClaudeCodeProvider", "CARD"]
