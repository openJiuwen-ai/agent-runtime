"""工厂：按 provider SPI 暴露本适配器。"""

from __future__ import annotations

from typing import Any, Mapping

from ...contract.card import HarnessCard
from ...contract.protocol import ModelChoice
from .harness import CARD, CodexHarness
from .options import CodexConfig, config_from_choice

__all__ = ["CodexProvider"]


class CodexProvider:
    """Codex 的 provider 实现。

    纯样板（和 claudecode 的工厂同构）：``card`` 返回卡片；``create(config)``
    返回 harness；``model_config(choice)`` 把宿主模型选择翻成本家配置项。
    """

    @property
    def card(self) -> HarnessCard:
        return CARD

    def create(self, config: Mapping[str, Any]) -> CodexHarness:
        return CodexHarness(CodexConfig.from_mapping(config))

    def model_config(self, choice: ModelChoice) -> Mapping[str, Any]:
        """把宿主的抽象模型选择翻成本家私有字段。

        宿主永远不知道 ``api_base`` 在这家要变成哪个环境变量、``effort`` 要变成
        哪个配置项——这层间接是整套设计里最值钱的解耦。
        """
        return config_from_choice(choice)
