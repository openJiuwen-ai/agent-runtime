"""大厨登记处：按名字取 provider。

内置的大厨在包导入时登记；外部的大厨（用户自带）调 :func:`register` 即可，不用改
框架代码。登记的是**工厂**而不是实例：实例可能带状态，由调用方决定何时建、建几个。
"""

from __future__ import annotations

from typing import Callable

from ..contract.protocol import HarnessProvider

__all__ = ["ProviderFactory", "UnknownProviderError", "get_provider", "provider_names", "register"]

#: 产出一个 provider 实例的函数。
ProviderFactory = Callable[[], HarnessProvider]

_registry: dict[str, ProviderFactory] = {}


class UnknownProviderError(LookupError):
    """没有这个名字的大厨。"""


def register(name: str, factory: ProviderFactory, *, replace: bool = False) -> None:
    """登记一个大厨。

    Args:
        name: 大厨名，与 :attr:`~..contract.card.HarnessCard.name` 一致。
        factory: 工厂。
        replace: 允许覆盖同名登记。默认不允许——悄悄盖掉一个已有的名字，会表现为
            "接了新大厨但行为没变"。
    """
    key = name.strip()
    if not key:
        raise ValueError("provider name must be non-empty")
    if key in _registry and not replace:
        raise ValueError(f"provider {key!r} is already registered")
    _registry[key] = factory


def get_provider(name: str) -> HarnessProvider:
    """按名字取一个新实例。"""
    factory = _registry.get(name.strip())
    if factory is None:
        raise UnknownProviderError(
            f"unknown provider {name!r}; registered: {', '.join(sorted(_registry)) or '(none)'}"
        )
    return factory()


def provider_names() -> tuple[str, ...]:
    """已登记的大厨名。"""
    return tuple(sorted(_registry))
