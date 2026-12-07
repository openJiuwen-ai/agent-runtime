# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Recommendation 开关、model 与 data 校验。"""

from __future__ import annotations

import pytest

from manager_server.schemas.recommendation_fields import (
    DEFAULT_RECOMMENDATION_SWITCHES,
    normalize_recommendation_model,
    normalize_recommendation_switches,
    validate_recommendation_data,
)
from manager_server.schemas.template_schemas import RecommendationTemplateCreateBody


def test_create_body_defaults_match_code_defaults() -> None:
    body = RecommendationTemplateCreateBody(template_name="默认推荐")
    for key, expected in DEFAULT_RECOMMENDATION_SWITCHES.items():
        assert getattr(body, key) is expected
    assert body.enabled is True
    assert body.model == ""
    assert body.data is None


def test_validate_data_accepts_null_and_object() -> None:
    assert validate_recommendation_data(None) is None
    assert validate_recommendation_data({"k": 1}) == {"k": 1}


def test_validate_data_rejects_non_object() -> None:
    with pytest.raises(ValueError, match="JSON object or null"):
        validate_recommendation_data([1, 2])


def test_normalize_require_all_for_create() -> None:
    with pytest.raises(ValueError, match="missing required field"):
        normalize_recommendation_switches({"topic_enabled": True}, require_all=True)
    out = normalize_recommendation_switches(dict(DEFAULT_RECOMMENDATION_SWITCHES), require_all=True)
    assert out == DEFAULT_RECOMMENDATION_SWITCHES


def test_normalize_patch_only_present_keys() -> None:
    out = normalize_recommendation_switches({"topic_enabled": True})
    assert out == {"topic_enabled": True}


def test_normalize_rejects_non_bool() -> None:
    with pytest.raises(ValueError, match="must be a boolean"):
        normalize_recommendation_switches({"prompt_enabled": 1})


def test_model_accepts_template_id_and_rejects_credential_like_values() -> None:
    assert normalize_recommendation_model(None) == ""
    assert normalize_recommendation_model("  model-abc  ") == "model-abc"
    with pytest.raises(ValueError, match="not credentials"):
        normalize_recommendation_model("sk-api_key-xxx")