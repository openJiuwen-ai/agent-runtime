"""工厂：按 provider SPI 暴露本适配器。"""

from __future__ import annotations

from typing import Any, Mapping

from ...contract.card import HarnessCard
from ...contract.protocol import ModelChoice
from .harness import CARD, ClaudeCodeHarness
from .options import ClaudeCodeConfig, config_from_choice

__all__ = ["ClaudeCodeProvider"]


class ClaudeCodeProvider:
    """Claude Code 的 provider 实现。"""

    @property
    def card(self) -> HarnessCard:
        return CARD

    def create(self, config: Mapping[str, Any]) -> ClaudeCodeHarness:
        return ClaudeCodeHarness(ClaudeCodeConfig.from_mapping(config))

    def model_config(self, choice: ModelChoice) -> Mapping[str, Any]:
        """把宿主的抽象模型选择翻成本家私有字段。

        宿主永远不知道 ``api_base`` 在这家要变成哪个环境变量、``effort`` 要变成哪个
        命令行参数——这层间接是整套设计里最值钱的解耦。
        """
        return config_from_choice(choice)
