"""版本管理共用工具。"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

from manager_server.infrastructure.utils import iso_datetime

LIST_CAP = 100_000
INITIAL_CONFIG_VERSION = "1.0.0"
_SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_SECRET_KEYS = frozenset(
    {
        "api_key",
        "secret",
        "password",
        "token",
        "private_key",
        "access_key",
        "secret_key",
    }
)


class ConfigVersionError(ValueError):
    """版本号格式或递增约束不满足。"""

    def __init__(self, issue: str, *, latest: str | None = None) -> None:
        self.issue = issue
        self.latest = latest
        if issue == "empty":
            message = "version is required"
        elif issue == "format":
            message = "version must be MAJOR.MINOR.PATCH, e.g. 1.0.1"
        else:
            message = f"version must be greater than the latest version {latest}"
        super().__init__(message)


def row_get(row: Any, key: str, default: Any = None) -> Any:
    if row is None:
        return default
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


def json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return iso_datetime(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    return value


def canonical_hash(*parts: Any) -> str:
    payload = json.dumps(
        [json_safe(part) for part in parts],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_secret_field(key: Any) -> bool:
    return str(key).lower() in _SECRET_KEYS


def strip_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in _SECRET_KEYS:
                continue
            out[str(key)] = strip_secrets(item)
        return out
    if isinstance(value, list):
        return [strip_secrets(item) for item in value]
    return json_safe(value)


def as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def parse_config_version(raw: str | None) -> tuple[int, int, int] | None:
    if raw is None:
        return None
    value = str(raw).strip()
    matched = _SEMVER_RE.fullmatch(value)
    if not matched:
        return None
    return int(matched.group(1)), int(matched.group(2)), int(matched.group(3))


def format_config_version(parts: tuple[int, int, int]) -> str:
    return f"{parts[0]}.{parts[1]}.{parts[2]}"


def compare_config_version(left: str, right: str) -> int:
    parsed_left = parse_config_version(left)
    parsed_right = parse_config_version(right)
    if parsed_left is None and parsed_right is None:
        return (left > right) - (left < right)
    if parsed_left is None:
        return -1
    if parsed_right is None:
        return 1
    if parsed_left > parsed_right:
        return 1
    if parsed_left < parsed_right:
        return -1
    return 0


def max_config_version(versions: list[str] | list[dict[str, Any]]) -> str | None:
    best: str | None = None
    for item in versions:
        raw = item if isinstance(item, str) else str(item.get("version") or "")
        parsed = parse_config_version(raw)
        if parsed is None:
            continue
        value = format_config_version(parsed)
        if best is None or compare_config_version(value, best) > 0:
            best = value
    return best


def next_config_version(versions: list[str] | list[dict[str, Any]]) -> str:
    current = max_config_version(versions)
    if not current:
        return INITIAL_CONFIG_VERSION
    parsed = parse_config_version(current)
    if parsed is None:
        return INITIAL_CONFIG_VERSION
    return format_config_version((parsed[0], parsed[1], parsed[2] + 1))


def check_publish_version(
    raw: str | None,
    versions: list[str] | list[dict[str, Any]],
) -> str:
    latest = max_config_version(versions)
    value = (raw or "").strip()
    if not value:
        raise ConfigVersionError("empty", latest=latest)
    parsed = parse_config_version(value)
    if parsed is None:
        raise ConfigVersionError("format", latest=latest)
    version = format_config_version(parsed)
    if latest and compare_config_version(version, latest) <= 0:
        raise ConfigVersionError("not_greater", latest=latest)
    return version


def sort_versions_desc(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        rows,
        key=lambda row: parse_config_version(str(row.get("version") or "")) or (-1, -1, -1),
        reverse=True,
    )
