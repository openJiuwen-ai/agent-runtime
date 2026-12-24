# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""A2UI 开关、协议版本与 data 校验。"""

from __future__ import annotations

import pytest

from manager_server.schemas.a2ui_fields import (
    DEFAULT_A2UI_PROTOCOL_VERSION,
    DEFAULT_A2UI_SWITCHES,
    normalize_a2ui_protocol_version,
    normalize_a2ui_switches,
    pin_fixed_a2ui_switches,
    validate_a2ui_data,
)
from manager_server.schemas.template_schemas import A2uiTemplateCreateBody


def test_create_body_defaults_match_code_defaults() -> None:
    body = A2uiTemplateCreateBody(template_name="默认 A2UI")
    for key, expected in DEFAULT_A2UI_SWITCHES.items():
        assert getattr(body, key) is expected
    assert body.enabled is True
    assert body.protocol_version == DEFAULT_A2UI_PROTOCOL_VERSION
    assert body.data is None


def test_validate_data_accepts_null_and_object() -> None:
    assert validate_a2ui_data(None) is None
    assert validate_a2ui_data({"k": 1}) == {"k": 1}


def test_validate_data_rejects_non_object() -> None:
    with pytest.raises(ValueError, match="JSON object or null"):
        validate_a2ui_data([1, 2])


def test_normalize_require_all_for_create() -> None:
    with pytest.raises(ValueError, match="missing required field"):
        normalize_a2ui_switches({"a2ui_enabled": True}, require_all=True)
    out = normalize_a2ui_switches(dict(DEFAULT_A2UI_SWITCHES), require_all=True)
    assert out == DEFAULT_A2UI_SWITCHES


def test_normalize_patch_only_present_keys() -> None:
    out = normalize_a2ui_switches({"a2ui_enabled": True})
    assert out == {"a2ui_enabled": True}


def test_normalize_rejects_non_bool() -> None:
    with pytest.raises(ValueError, match="must be a boolean"):
        normalize_a2ui_switches({"a2ui_enabled": 1})


def test_pin_fixed_internal_switches_ignores_caller_values() -> None:
    payload = {
        "a2ui_enabled": True,
        "stream_validation_enabled": False,
        "dev_smoke_tools_enabled": True,
    }
    pin_fixed_a2ui_switches(payload)
    assert payload["a2ui_enabled"] is True
    assert payload["stream_validation_enabled"] is True
    assert payload["dev_smoke_tools_enabled"] is False


def test_protocol_version_allows_only_0_8() -> None:
    assert normalize_a2ui_protocol_version(None) == "0.8"
    assert normalize_a2ui_protocol_version(" 0.8 ") == "0.8"
    with pytest.raises(ValueError, match="protocol_version"):
        normalize_a2ui_protocol_version("0.9")
