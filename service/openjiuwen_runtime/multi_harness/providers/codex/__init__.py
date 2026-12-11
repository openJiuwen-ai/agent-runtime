"""Codex 适配器（Tier A）。

通过 CLI 的 ``codex exec --json`` JSONL 事件流驱动，不依赖语言 SDK。事件映射依据
对官方源码（``codex-rs/exec/src/exec_events.rs``）的核对，见 :mod:`.mapping` 的
模块文档。

与 claudecode 的根本差异：codex exec 是**一次性进程**（每轮跑完退出），
不是长驻子进程跨轮存活。续跑靠 ``codex exec resume <thread_id>``。
"""

from __future__ import annotations

from .harness import CARD, CodexHarness
from .options import CodexConfig
from .provider import CodexProvider

__all__ = ["CodexHarness", "CodexConfig", "CodexProvider", "CARD"]
