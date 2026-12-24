"""A2UI 模板开关、协议版本与 data 校验（与 Gateway 副本规则一致）。"""

from __future__ import annotations

from typing import Any

SUPPORTED_A2UI_PROTOCOL_VERSIONS = frozenset({"0.8"})

A2UI_BOOL_FIELDS: tuple[str, ...] = (
    "a2ui_enabled",
    "stream_validation_enabled",
    "dev_smoke_tools_enabled",
)

DEFAULT_A2UI_SWITCHES: dict[str, bool] = {
    "a2ui_enabled": False,
    "stream_validation_enabled": True,
    "dev_smoke_tools_enabled": False,
}

# 管理面不再暴露这两项；落库时一律写成产品默认值。
A2UI_FIXED_INTERNAL_SWITCHES: dict[str, bool] = {
    "stream_validation_enabled": True,
    "dev_smoke_tools_enabled": False,
}

DEFAULT_A2UI_PROTOCOL_VERSION = "0.8"


def validate_a2ui_data(data: Any) -> dict[str, Any] | None:
    """``data`` 须为 null 或 object。"""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ValueError("a2ui_template.data must be a JSON object or null")
    return data


def normalize_a2ui_protocol_version(raw: Any) -> str:
    """只允许 0.8。空值回落到默认版本。"""
    value = str(raw if raw is not None else "").strip() or DEFAULT_A2UI_PROTOCOL_VERSION
    if value not in SUPPORTED_A2UI_PROTOCOL_VERSIONS:
        raise ValueError(
            "a2ui_template.protocol_version must be one of "
            f"{sorted(SUPPORTED_A2UI_PROTOCOL_VERSIONS)}, got {value!r}"
        )
    return value


def normalize_a2ui_switches(
    payload: dict[str, Any],
    *,
    require_all: bool = False,
) -> dict[str, bool]:
    """校验并规范化 A2UI 布尔开关。"""
    out: dict[str, bool] = {}
    for key in A2UI_BOOL_FIELDS:
        if key not in payload:
            if require_all:
                raise ValueError(f"a2ui_template missing required field {key!r}")
            continue
        value = payload[key]
        if not isinstance(value, bool):
            raise ValueError(f"a2ui_template.{key} must be a boolean")
        out[key] = value
    return out


def pin_fixed_a2ui_switches(payload: dict[str, Any]) -> dict[str, Any]:
    """流式校验固定开、调试工具固定关；忽略调用方传入值。"""
    payload.update(A2UI_FIXED_INTERNAL_SWITCHES)
    return payload


__all__ = (
    "A2UI_BOOL_FIELDS",
    "A2UI_FIXED_INTERNAL_SWITCHES",
    "DEFAULT_A2UI_PROTOCOL_VERSION",
    "DEFAULT_A2UI_SWITCHES",
    "SUPPORTED_A2UI_PROTOCOL_VERSIONS",
    "normalize_a2ui_protocol_version",
    "normalize_a2ui_switches",
    "pin_fixed_a2ui_switches",
    "validate_a2ui_data",
)
