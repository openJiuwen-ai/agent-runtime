"""ADX settings and explicit directory volume mappings."""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

_VOLUME_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,256}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MODE_RE = re.compile(r"^0[0-7]{3}$")


def has_control(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _is_bounded_text(value: Any, max_bytes: int) -> bool:
    """str 且 UTF-8 字节数受限、不含控制字符。"""
    if not isinstance(value, str):
        return False
    return len(value.encode("utf-8")) <= max_bytes and not has_control(value)


def normalize_https_url(name: str, raw: Any) -> str:
    """校验并规整 HTTPS 基址：必须 https、含主机、无凭据/query/fragment。"""
    if not isinstance(raw, str):
        raise ValueError(f"{name} must be a string")
    text = raw.strip()
    if not text or has_control(text) or any(ch.isspace() for ch in text):
        raise ValueError(f"{name} must be a valid https URL")
    try:
        parts = urlsplit(text)
        _ = parts.port  # 非法端口触发 ValueError
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid https URL: {exc}") from exc
    if parts.scheme.lower() != "https":
        raise ValueError(f"{name} must use https")
    if not parts.hostname:
        raise ValueError(f"{name} must include a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{name} must not contain credentials")
    if parts.query or parts.fragment:
        raise ValueError(f"{name} must not contain query or fragment")
    path = parts.path.rstrip("/")
    if path and not path.startswith("/"):
        raise ValueError(f"{name} has an invalid path")
    return f"https://{parts.netloc}{path}"


def validate_token(name: str, value: Any) -> str:
    """校验 namespace / name_prefix：ASCII 安全字符集（不含 ``:``、``{``、``}``）。

    Environment ID 会作为 ``pod_id`` 进入 Redis 键名与 ``scope:pods`` 成员
    （``{scope_id}:{pod_id}``），禁止 ``:``/``{``/``}`` 与控制字符。
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    value = value.strip()
    if not _is_bounded_text(value, 200):
        raise ValueError(f"{name} is too long or contains control characters")
    if not _SAFE_TOKEN_RE.fullmatch(value):
        raise ValueError(
            f"{name} must match [A-Za-z0-9][A-Za-z0-9._-]* "
            "(no ':', '{' or '}')"
        )
    return value


def positive_float(name: str, raw: Any) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive number, got {raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number, got {raw!r}")
    return value


def _validate_volume_id(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not _VOLUME_ID_RE.fullmatch(value)
        or value in (".", "..")
    ):
        raise ValueError(
            "volume_id must contain 1-256 ASCII letters, digits, dots, "
            "underscores or hyphens; '.' and '..' are invalid"
        )
    return value


def _validate_volume_path(value: Any) -> str:
    """目录卷相对路径：非空、无前导/尾随斜杠、无空段、无 '.'/'..'、无控制字符。"""
    if not isinstance(value, str) or not value:
        raise ValueError("volume map path must be a non-empty relative path")
    if not _is_bounded_text(value, 4096):
        raise ValueError("volume map path is too long or contains control characters")
    if value.startswith("/") or value.endswith("/") or "\\" in value:
        raise ValueError(
            f"volume map path must be a relative POSIX path without leading/trailing "
            f"slash or backslash, got {value!r}"
        )
    segments = value.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise ValueError(f"volume map path escapes or is not normalized: {value!r}")
    return value


def valid_identifier(value: Any) -> bool:
    """ADX storage domains and volume UIDs share a 256-byte limit."""
    if not isinstance(value, str) or not value.strip():
        return False
    return _is_bounded_text(value, 256)


def validate_env_sources_dir(raw: Any) -> str | None:
    """AGENT_RUNTIME_ADX_ENV_SOURCES_DIR：可信 envFrom 解析根目录（绝对路径，可空）。"""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("AGENT_RUNTIME_ADX_ENV_SOURCES_DIR must be a string path")
    text = raw.strip()
    if not text:
        return None
    if has_control(text):
        raise ValueError(
            "AGENT_RUNTIME_ADX_ENV_SOURCES_DIR contains control characters"
        )
    if not os.path.isabs(text):
        raise ValueError(
            "AGENT_RUNTIME_ADX_ENV_SOURCES_DIR must be an absolute path"
        )
    return os.path.normpath(text)


def _validate_create_options(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("volume map create_options must be an object")
    unknown = set(value) - {"uid", "gid", "mode"}
    if unknown:
        raise ValueError(
            f"volume map create_options unknown keys {sorted(unknown)}; "
            "allowed: ['gid', 'mode', 'uid']"
        )
    out: dict[str, Any] = {}
    for key in ("uid", "gid"):
        raw = value.get(key)
        if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw < 4294967295:
            raise ValueError(
                f"volume map create_options.{key} must be an integer from 0 to 4294967294"
            )
        out[key] = raw
    mode = value.get("mode")
    if not isinstance(mode, str) or not _MODE_RE.fullmatch(mode):
        raise ValueError(
            "volume map create_options.mode must be four octal digits from 0000 to 0777"
        )
    out["mode"] = mode
    return out


@dataclass(frozen=True)
class AdxVolumeMapping:
    """一个 claim_name → 平台已分配目录卷的显式映射（AGENT_RUNTIME_ADX_VOLUME_MAP 条目）。"""

    claim_name: str
    volume_id: str
    storage_domain: str
    path: str
    access_mode: str = "shared"
    create_if_missing: bool = False
    create_options: dict[str, Any] | None = None

    def ensure_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "id": self.volume_id,
            "source": {
                "type": "directory",
                "storage_domain": self.storage_domain,
                "path": self.path,
            },
            "access_mode": self.access_mode,
            "create_if_missing": self.create_if_missing,
        }
        if self.create_options is not None:
            body["create_options"] = dict(self.create_options)
        return body


def parse_volume_map(raw: str | None) -> dict[str, AdxVolumeMapping]:
    """解析 AGENT_RUNTIME_ADX_VOLUME_MAP（JSON 对象，键为 claim_name）。

    空值/未配置返回空映射（模板无挂载时合法）。任何字段非法、路径越界、未知键、
    不同 claim 映射到同一 volume_id 但定义不同均抛 ValueError（启动期 fail-fast，
    不通过根前缀推算业务目录）。
    """
    if raw is None or not str(raw).strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise ValueError(
            "AGENT_RUNTIME_ADX_VOLUME_MAP must be a valid JSON object"
        ) from exc
    if not isinstance(parsed, dict):
        raise ValueError("AGENT_RUNTIME_ADX_VOLUME_MAP must be a JSON object keyed by claim_name")
    allowed = {
        "storage_domain",
        "path",
        "volume_id",
        "access_mode",
        "create_if_missing",
        "create_options",
    }
    out: dict[str, AdxVolumeMapping] = {}
    by_volume: dict[str, AdxVolumeMapping] = {}
    for claim_name, entry in parsed.items():
        if not isinstance(claim_name, str) or not claim_name.strip():
            raise ValueError("AGENT_RUNTIME_ADX_VOLUME_MAP keys must be non-empty claim names")
        if not isinstance(entry, dict):
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}] must be an object"
            )
        unknown = set(entry) - allowed
        if unknown:
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}] unknown keys {sorted(unknown)}"
            )
        storage_domain = entry.get("storage_domain")
        if not valid_identifier(storage_domain):
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}].storage_domain is required"
            )
        path = _validate_volume_path(entry.get("path"))
        volume_id = _validate_volume_id(entry.get("volume_id", claim_name))
        access_mode = entry.get("access_mode", "shared")
        if access_mode not in ("shared", "exclusive"):
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}].access_mode must be "
                "'shared' or 'exclusive'"
            )
        create_if_missing = entry.get("create_if_missing", False)
        if not isinstance(create_if_missing, bool):
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}].create_if_missing must be a boolean"
            )
        raw_options = entry.get("create_options")
        create_options = None
        if raw_options is not None:
            if not create_if_missing:
                raise ValueError(
                    f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}].create_options "
                    "requires create_if_missing=true"
                )
            create_options = _validate_create_options(raw_options)
        mapping = AdxVolumeMapping(
            claim_name=claim_name,
            volume_id=volume_id,
            storage_domain=storage_domain,
            path=path,
            access_mode=access_mode,
            create_if_missing=create_if_missing,
            create_options=create_options,
        )
        previous = by_volume.get(volume_id)
        if previous is not None and previous != mapping:
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP: claims {previous.claim_name!r} and "
                f"{claim_name!r} map to volume_id {volume_id!r} with conflicting definitions"
            )
        by_volume[volume_id] = mapping
        out[claim_name] = mapping
    return out


def volume_spec_conflict(mapping: AdxVolumeMapping, spec: Any) -> str:
    """比对 ensure 返回的卷定义与期望映射；一致返回空串，否则返回冲突原因。"""
    if not isinstance(spec, dict):
        return "ensure response is missing the volume spec"
    source = spec.get("source")
    if not isinstance(source, dict):
        return "volume spec is missing the directory source"
    expected = mapping.ensure_body()
    for key, value in expected["source"].items():
        if source.get(key) != value:
            return f"{key} mismatch"
    for key in ("id", "access_mode", "create_options"):
        if spec.get(key) != expected.get(key):
            return f"{key} mismatch"
    if spec.get("create_if_missing") is not mapping.create_if_missing:
        return "create_if_missing mismatch"
    return ""
