"""DSH 适配器（Tier A）。

通过 CLI 的 ``dsh --profile headless --json`` JSONL 事件流驱动，不依赖语言 SDK。
事件映射依据对 DSH 0.2.2-rc.5 的 headless --json 实测抓包，见 :mod:`.mapping`
的模块文档。

和 codex 的根本差异：DSH headless 也是 *一次性进程*（每轮跑完退出），
不是长驻子进程跨轮存活。续跑靠 ``--session-id <id>``。
"""

from __future__ import annotations

from .harness import CARD, DshHarness
from .options import DshConfig
from .provider import DshProvider

__all__ = ["DshHarness", "DshConfig", "DshProvider", "CARD"]
