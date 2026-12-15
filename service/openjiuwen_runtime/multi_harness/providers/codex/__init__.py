"""Codex 适配器（Tier A）。

走 ``codex app-server --stdio`` 的 JSON-RPC 2.0：一个会话对应一个长驻子进程，各轮
共用。不依赖 SDK——协议帧按 codex 自带的 TS schema 手写翻译，见 :mod:`.mapping`。

与 claudecode 的差别在于事件形状不同，能力集合也不完全一样：

- PERSISTENT_SESSION：app-server 长驻
- GRACEFUL_ABORT：turn/interrupt
- STEER：turn/steer
- TOOL_APPROVAL：approval ServerRequest（HITL）
"""

from __future__ import annotations

from .harness import CARD, CodexHarness
from .options import CodexConfig
from .provider import CodexProvider

__all__ = ["CodexHarness", "CodexConfig", "CodexProvider", "CARD"]
