"""Recommendation 模板开关、model 与 data 校验。"""

from __future__ import annotations

from typing import Any

RECOMMENDATION_BOOL_FIELDS: tuple[str, ...] = (
    "topic_enabled",
    "prompt_enabled",
)

DEFAULT_RECOMMENDATION_SWITCHES: dict[str, bool] = {
    "topic_enabled": False,
    "prompt_enabled": True,
}

RECOMMENDATION_MODEL_MAX_LENGTH = 128


def validate_recommendation_data(data: Any) -> dict[str, Any] | None:
    """``data`` 须为 null 或 object。"""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("recommendation_template.data must be a JSON object or null")
    return data


def normalize_recommendation_model(raw: Any) -> str:
    """``model`` 仅存 model_template.template_id，禁止密钥形态。"""
    value = str(raw if raw is not None else "").strip()
    if not value:
        return ""
    lowered = value.lower()
    for needle in ("api_key", "apikey", "secret", "password", "bearer "):
        if needle in lowered:
            raise ValueError(
                "recommendation_template.model must be a model template id, not credentials"
            )
    if len(value) > RECOMMENDATION_MODEL_MAX_LENGTH:
        raise ValueError(
            f"recommendation_template.model must be at most {RECOMMENDATION_MODEL_MAX_LENGTH} characters"
        )
    return value


def normalize_recommendation_switches(
    payload: dict[str, Any],
    *,
    require_all: bool = False,
) -> dict[str, bool]:
    """校验并规范化 Recommendation 布尔开关。"""
    out: dict[str, bool] = {}
    for key in RECOMMENDATION_BOOL_FIELDS:
        if key not in payload:
            if require_all:
                raise ValueError(f"recommendation_template missing required field {key!r}")
            continue
        value = payload[key]
        if not isinstance(value, bool):
            raise ValueError(f"recommendation_template.{key} must be a boolean")
        out[key] = value
    return out


__all__ = (
    "DEFAULT_RECOMMENDATION_SWITCHES",
    "RECOMMENDATION_BOOL_FIELDS",
    "RECOMMENDATION_MODEL_MAX_LENGTH",
    "normalize_recommendation_model",
    "normalize_recommendation_switches",
    "validate_recommendation_data",
)