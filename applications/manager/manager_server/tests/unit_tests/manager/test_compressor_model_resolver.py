# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""压缩器模型字段剥离：压缩器模型不可配，统一继承主 agent 模型（#9059）。"""

from __future__ import annotations

import pytest

from manager_server.core.template.compressor_model_resolver import (
    strip_react_body_compressor_models,
)

pytestmark = pytest.mark.unit


def _react_body(**compressor_overrides: dict) -> dict:
    """构造带三压缩器子配置的 react body；压缩器内容可用 override 注入。"""
    return {
        "enable_task_loop": False,
        "context_engine_config": {
            "enabled": True,
            "context_window_tokens": 32000,
            "dialogue_compressor_config": {"trigger_context_ratio": 0.85, **compressor_overrides.get("dialogue", {})},
            "current_round_compressor_config": {
                "trigger_context_ratio": 0.85,
                "keep_recent_messages": 4,
                **compressor_overrides.get("current_round", {}),
            },
            "round_level_compressor_config": {
                "min_target_context_ratio": 0.1,
                **compressor_overrides.get("round_level", {}),
            },
        },
    }


def test_strip_removes_model_fields_from_all_compressors() -> None:
    body = _react_body(
        dialogue={"model_template_id": "mt-1"},
        current_round={"model": {"model": "MiniMax-M4"}, "model_client": {"api_key": "sk"}},
        round_level={"model_template_id": "mt-1", "model": {"model": "MiniMax-M4"}},
    )
    stripped = strip_react_body_compressor_models(body)
    cfg = stripped["context_engine_config"]
    for key in (
        "dialogue_compressor_config",
        "current_round_compressor_config",
        "round_level_compressor_config",
    ):
        assert "model" not in cfg[key]
        assert "model_client" not in cfg[key]
        assert "model_template_id" not in cfg[key]
    # 非模型字段原样保留
    assert cfg["dialogue_compressor_config"]["trigger_context_ratio"] == 0.85
    assert cfg["current_round_compressor_config"]["keep_recent_messages"] == 4
    assert cfg["round_level_compressor_config"]["min_target_context_ratio"] == 0.1
    assert cfg["enabled"] is True
    assert cfg["context_window_tokens"] == 32000


def test_strip_does_not_mutate_original_body() -> None:
    body = _react_body(dialogue={"model_template_id": "mt-1"})
    strip_react_body_compressor_models(body)
    assert body["context_engine_config"]["dialogue_compressor_config"]["model_template_id"] == "mt-1"


def test_strip_keeps_body_without_compressor_configs() -> None:
    body = {"enable_task_loop": False, "agent_name": "main_agent"}
    stripped = strip_react_body_compressor_models(body)
    assert stripped == body


def test_strip_keeps_non_model_keys_in_compressor_configs() -> None:
    # 压缩器子配置里的未知/扩展键不受剥离影响
    body = _react_body(dialogue={"custom_extension": {"a": 1}})
    stripped = strip_react_body_compressor_models(body)
    assert stripped["context_engine_config"]["dialogue_compressor_config"]["custom_extension"] == {"a": 1}
