# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""预检失败 → 可本地化 TemplateValidationError（友好报错）。"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from manager_server.core.instance_resource import runtime_config_sync as rcs
from manager_server.core.template.errors import TemplateValidationError
from manager_server.core.template.runtime_validation import (
    classify_message,
    raise_from_validation_errors,
    validation_http_detail,
)
from manager_server.routers.template_routers import _http_from_value_error


def _template_row(**overrides) -> dict:
    row = {
        "template_id": "tpl-1",
        "main_container_id": "c-1",
        "sidecar_container_ids": None,
        "volumes": [{"name": "data", "hostPath": {"path": "/tmp/data"}}],
        "enabled": True,
        "data": {},
    }
    row.update(overrides)
    return row


def _container_wire(**overrides) -> dict:
    row = {
        "container_id": "c-1",
        "name": "agent",
        "image": "agentserver:1.0",
        "ports": [{"name": "sse", "containerPort": 8766}],
        "volumeMounts": [{"name": "data", "mountPath": "/data"}],
        "env": [{"name": "A", "value": "1"}],
    }
    row.update(overrides)
    return row


def test_classify_duplicate_env_message() -> None:
    err = classify_message(
        "containers[0].env[1].name 'QA_V_RUN' duplicates an earlier env entry"
    )
    assert isinstance(err, TemplateValidationError)
    assert err.code == "duplicate_env_name"
    assert err.fields["name"] == "QA_V_RUN"
    assert "QA_V_RUN" in str(err)
    assert "重复" in str(err)


def test_classify_volumes_not_mounted() -> None:
    err = classify_message(
        "template 'tpl-1' volumes not mounted by any container: ['data1', 'data2']"
    )
    assert isinstance(err, TemplateValidationError)
    assert err.code == "volumes_not_mounted"
    assert err.fields["names"] == ["data1", "data2"]


def test_raise_from_validation_errors_drops_cascade_noise() -> None:
    with pytest.raises(TemplateValidationError) as exc:
        raise_from_validation_errors(
            [
                {
                    "path": "containers[0]",
                    "message": (
                        "containers[0].env[1].name 'QA_V_RUN' "
                        "duplicates an earlier env entry"
                    ),
                },
                {
                    "path": "containers[c-1]",
                    "message": "referenced container not present in the containers section",
                },
                {
                    "path": "templates[tpl-1]",
                    "message": (
                        "template 'tpl-1' main_container_id 'c-1' "
                        "not present in the containers section"
                    ),
                },
            ],
            template_id="tpl-1",
        )
    assert exc.value.code == "duplicate_env_name"
    assert "not present" not in str(exc.value)


def test_raise_from_validation_errors_keeps_cascade_when_only_noise() -> None:
    """全是级联句时保留原文，且不重复 runtime config validation failed 前缀。"""
    with pytest.raises(ValueError) as exc:
        raise_from_validation_errors(
            [
                {
                    "path": "templates[tpl-1]",
                    "message": (
                        "template 'tpl-1' main_container_id 'c-1' "
                        "not present in the containers section"
                    ),
                },
                {
                    "path": "containers[0].container_id",
                    "message": "not referenced by any template: 'orphan'",
                },
            ],
            template_id="tpl-1",
        )
    text = str(exc.value)
    assert text.startswith("runtime config validation failed template_id=tpl-1: ")
    assert text.count("runtime config validation failed") == 1
    assert "not present in the containers section" in text
    assert "not referenced by any template" in text


def test_preflight_duplicate_env_raises_structured_error() -> None:
    with pytest.raises(TemplateValidationError) as exc:
        rcs.preflight_template_binding(
            _template_row(),
            [
                _container_wire(
                    env=[
                        {"name": "QA_V_RUN", "value": "NEW"},
                        {"name": "QA_V_RUN", "value": "OLD"},
                    ]
                )
            ],
        )
    assert exc.value.code == "duplicate_env_name"
    assert exc.value.fields["name"] == "QA_V_RUN"


def test_preflight_undefined_volume_raises_structured_error() -> None:
    with pytest.raises(TemplateValidationError) as exc:
        rcs.preflight_template_binding(
            _template_row(volumes=None),
            [_container_wire()],
        )
    assert exc.value.code == "volume_mount_undefined"
    assert exc.value.fields["name"] == "data"


def test_preflight_unused_volume_raises_structured_error() -> None:
    with pytest.raises(TemplateValidationError) as exc:
        rcs.preflight_template_binding(
            _template_row(
                volumes=[
                    {"name": "data", "hostPath": {"path": "/tmp/data"}},
                    {"name": "data1", "emptyDir": {}},
                ]
            ),
            [_container_wire()],
        )
    assert exc.value.code == "volumes_not_mounted"
    assert "data1" in exc.value.fields["names"]


def test_http_from_value_error_exposes_code_for_frontend() -> None:
    err = TemplateValidationError("duplicate_env_name", "x", name="QA_V_RUN")
    http_exc = _http_from_value_error(err)
    assert isinstance(http_exc, HTTPException)
    assert http_exc.status_code == 400
    assert http_exc.detail == validation_http_detail(err)
    assert http_exc.detail["code"] == "duplicate_env_name"
    assert http_exc.detail["name"] == "QA_V_RUN"


def test_http_from_value_error_classifies_runtime_english_string() -> None:
    http_exc = _http_from_value_error(
        ValueError(
            "containers[0].env[1].name 'QA_V_RUN' duplicates an earlier env entry"
        )
    )
    assert http_exc.detail["code"] == "duplicate_env_name"


def test_classify_execution_guard_int32_overflow() -> None:
    err = classify_message("max_retries must be <= 2147483647")
    assert isinstance(err, TemplateValidationError)
    assert err.code == "execution_guard_above_maximum"
    assert err.fields["field"] == "max_retries"
    assert err.fields["maximum"] == 2147483647


def test_classify_timezone_local_and_unresolved() -> None:
    local_err = classify_message(
        "Value error, periodic_refresh_timezone must be an IANA name or UTC "
        "(got 'local'); 'local' is not allowed"
    )
    assert isinstance(local_err, TemplateValidationError)
    assert local_err.code == "periodic_refresh_timezone_local"
    unresolved = classify_message(
        "periodic_refresh_timezone 'Asia/asss' cannot be resolved; "
        "install tzdata or use a valid IANA name / UTC"
    )
    assert isinstance(unresolved, TemplateValidationError)
    assert unresolved.code == "periodic_refresh_timezone_unresolved"
    assert unresolved.fields["value"] == "Asia/asss"


def test_http_from_value_error_classifies_guard_overflow() -> None:
    http_exc = _http_from_value_error(ValueError("max_retries must be <= 2147483647"))
    assert http_exc.status_code == 400
    assert http_exc.detail["code"] == "execution_guard_above_maximum"
    assert http_exc.detail["field"] == "max_retries"


@pytest.mark.parametrize(
    "message",
    [
        "Value error, data.slash_commands must be an object",
        "data.headers must be an object",
        "source_entry.options must be an object",
        "source_entry.priority must be an integer",
        "source_entry.verify_ssl must be a boolean",
        "recommendation_template.enabled must be a boolean",
        "page must be >= 1",
        "data is missing fields: headers",
    ],
)
def test_classify_ignores_non_execution_guard_generic_messages(message: str) -> None:
    assert classify_message(message) is None
    http_exc = _http_from_value_error(ValueError(message))
    assert http_exc.status_code == 400
    assert http_exc.detail == message


@pytest.mark.parametrize(
    ("message", "code", "field"),
    [
        ("body must be an object", "execution_guard_not_object", "body"),
        (
            "model_anomaly_detection_rail.enabled must be a boolean",
            "execution_guard_not_boolean",
            "model_anomaly_detection_rail.enabled",
        ),
        ("max_retries must be an integer", "execution_guard_not_integer", "max_retries"),
        ("max_retries must be >= 0", "execution_guard_below_minimum", "max_retries"),
        (
            "circuit_breaker is missing fields: enabled",
            "execution_guard_missing_fields",
            "circuit_breaker",
        ),
    ],
)
def test_classify_keeps_execution_guard_generic_messages(
    message: str, code: str, field: str
) -> None:
    err = classify_message(message)
    assert isinstance(err, TemplateValidationError)
    assert err.code == code
    assert err.fields["field"] == field
