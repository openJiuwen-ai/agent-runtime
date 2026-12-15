"""内置 provider。每个都是**可选插件**，框架核心不依赖任何一个。

都登记在 :mod:`.registry` 里，按名字取。加载是惰性的：只有真的用到那家大厨时
才导入它的模块。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .registry import (
    ProviderFactory,
    UnknownProviderError,
    get_provider,
    provider_names,
    register,
)

if TYPE_CHECKING:
    from ..contract.protocol import HarnessProvider

__all__ = [
    "ProviderFactory",
    "UnknownProviderError",
    "get_provider",
    "provider_names",
    "register",
]


def _claudecode() -> "HarnessProvider":
    from .claudecode import ClaudeCodeProvider

    return ClaudeCodeProvider()


def _codex() -> "HarnessProvider":
    from .codex import CodexProvider

    return CodexProvider()


def _dsh() -> "HarnessProvider":
    from .dsh import DshProvider

    return DshProvider()


register("claudecode", _claudecode)
register("codex", _codex)
register("dsh", _dsh)
