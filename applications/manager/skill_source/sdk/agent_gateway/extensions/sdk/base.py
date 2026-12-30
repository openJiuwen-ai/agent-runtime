# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""扩展 SDK 基类（契约层）。

``initialize``/``shutdown`` 为抽象契约；metadata/config 的 YAML 读取为自包含实现，
函数内惰性 import 仅延迟加载 pyyaml。

归属：``e2a`` 只含纯数据结构，扩展基类与接口 ABC 由 gateway /
AgentServer 实现侧各持一份副本（见协议包 ``__init__`` 的边界说明）；
``jiuwenswarm.extensions.sdk`` 惰性转发本模块，两仓共享同一份类身份。
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

from agent_gateway.extensions.sdk._response_body import read_response_body_capped
from agent_gateway.extensions.types import ExtensionConfig, ExtensionMetadata

MANIFEST_FILENAME = "extension.yaml"


def _verification_result_to_dict(
    *,
    verified: bool,
    content_sha256: str,
    algorithm: str | None,
    scope: str | None,
    key_id: str | None,
    verified_at: str | None,
    metadata: Mapping[str, Any],
) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "verified": verified,
        "content_sha256": content_sha256,
        "algorithm": algorithm,
        "scope": scope,
        "key_id": key_id,
        "verified_at": verified_at,
        "metadata": dict(metadata),
    }
    return {
        key: value
        for key, value in raw.items()
        if value is not None and value != {}
    }


def _prune_empty_fields(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Drop ``None`` and empty tuple / list / dict values, keeping the key order.

    Catalogue cards and details share this rule; ``0`` / ``False`` / ``""`` stay.
    """
    result: dict[str, Any] = {}
    for key, value in raw.items():
        if value is None or value in ((), [], {}):
            continue
        result[key] = value
    return result


def _manifest_path(root: Path) -> Path | None:
    p = root / MANIFEST_FILENAME
    return p if p.exists() else None


@dataclass(frozen=True)
class DownloadPolicy:
    """Platform download limits plus optional source-private knobs.

    Host allow-listing (``allowed_hosts``) is enforced by the **platform
    install path** (fail-closed when empty after merging Provider defaults).
    The SPI default ``download_artifact`` does not re-check hosts: it pulls the
    already-approved ``download_url`` under ``max_bytes`` / ``timeout_seconds``.
    ``metadata`` is ignored by the default implementation; Providers that
    override download may read source-private keys from it.
    """

    allowed_hosts: tuple[str, ...] = ()
    max_bytes: int = 64 * 1024 * 1024
    timeout_seconds: float = 60.0
    metadata: Mapping[str, Any] = field(default_factory=dict)


class _ArtifactSourceProviderBase(ABC):
    """Shared lifecycle and default artifact download/verification for Source SPIs."""

    source_id: str
    provider_type: str
    display_name: str
    capabilities: frozenset[str]

    # Provider-declared default download host allow-list. Consumed by the
    # platform SourceRegistry merge into the SPI's ``*SourceConfig.download_policy``
    # (management allowed_hosts win); SPI default download_artifact does not
    # re-check hosts. When both are empty the install path fail-closes.
    download_allowed_hosts: tuple[str, ...] = ()
    verify_ssl: bool = True
    # Opt-in plaintext HTTP for default download_artifact. Cleartext downloads
    # are MITM-replaceable; catalogue checksums from the same channel do not
    # restore integrity. Keep False unless the source truly cannot serve HTTPS.
    allow_insecure_http: bool = False

    _source_kind: str
    _download_policy_cls: Callable[[], Any]
    _download_error_cls: Callable[[str, str], Exception]
    _verify_error_cls: Callable[[str, str], Exception]

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def download_artifact(
        self,
        descriptor: Any,
        download_policy: Any = None,
    ) -> bytes:
        """Download artifact bytes for an already platform-approved URL.

        Host allow-listing is the platform install path's job. Default accepts
        HTTPS only; plaintext ``http://`` is rejected unless this Provider sets
        ``allow_insecure_http=True``. Also forbids redirects and URL userinfo,
        enforces size/timeout via streaming read (peak memory capped by
        ``max_bytes``), requires a ZIP payload, and checks ``content_sha256``
        when present. Response ``Content-Length`` may fail fast when larger
        than ``max_bytes``. Transport and HTTP status failures raise the SPI's
        ``*DownloadError(network_error)`` instead of raw ``httpx`` exceptions.
        """
        error_type = self._download_error_cls
        download_url = str(descriptor.download_url or "").strip()
        parsed = urlparse(download_url)
        allowed_schemes = {"https", "http"} if self.allow_insecure_http else {"https"}
        if parsed.scheme not in allowed_schemes or not parsed.hostname:
            raise error_type(
                "invalid_download_url",
                (
                    "下载 URL 必须是 HTTPS 地址"
                    if not self.allow_insecure_http
                    else "下载 URL 必须是 HTTP 或 HTTPS 地址"
                ),
            )
        if parsed.username or parsed.password:
            raise error_type(
                "invalid_download_url",
                "下载 URL 不能包含用户信息",
            )

        policy = download_policy or self._download_policy_cls()
        timeout = max(
            30.0,
            policy.timeout_seconds or type(policy).timeout_seconds,
        )
        try:
            async with httpx.AsyncClient(
                timeout=timeout, follow_redirects=False, verify=self.verify_ssl
            ) as client, client.stream("GET", download_url) as resp:
                if resp.is_redirect:
                    raise error_type(
                        "redirect_forbidden",
                        "下载不支持自动跳转，请提供最终制品地址",
                    )
                resp.raise_for_status()
                body = await read_response_body_capped(
                    resp, policy.max_bytes, error_type
                )
        except httpx.HTTPError as exc:
            raise error_type(
                "network_error",
                f"下载网络失败: {exc}",
            ) from exc

        if not body:
            raise error_type("empty_content", "下载内容为空")
        if len(body) < 4 or not body.startswith(b"PK"):
            raise error_type("not_zip", "下载内容不是 ZIP 文件")

        expected_sha256 = str(descriptor.content_sha256 or "").strip().lower()
        if expected_sha256 and hashlib.sha256(body).hexdigest().lower() != expected_sha256:
            raise error_type(
                "checksum_mismatch",
                "下载文件校验失败（SHA256 不匹配）",
            )

        try:
            with zipfile.ZipFile(io.BytesIO(body), "r") as zf:
                if zf.testzip() is not None:
                    raise error_type("zip_corrupt", "下载 ZIP 文件已损坏")
        except zipfile.BadZipFile as exc:
            raise error_type(
                "invalid_zip",
                "下载内容不是有效 ZIP 文件",
            ) from exc
        return body

    async def verify_artifact(
        self,
        descriptor: Any,
        content: bytes,
    ) -> Any:
        """Verify downloaded artifact bytes before installation.

        Generic SPI default (no source-specific signing contract):
        - Does not re-check ``content_sha256`` (that belongs to download).
        - When no ``signature`` is present, return ``None`` (skip).
        - When a ``signature`` is present, raise and require the Provider to
          override.
        """
        _ = content
        signature = str(descriptor.signature or "").strip()
        if not signature:
            return None

        raise self._verify_error_cls(
            "artifact_signature_unsupported",
            (
                f"{self._source_kind} source {self.source_id} received a signed artifact but "
                "the generic verify_artifact default has no signing contract; "
                "override verify_artifact on the Provider"
            ),
        )


class BaseExtension(ABC):
    _metadata_cache: Optional[ExtensionMetadata] = None
    _extension_dir: Optional[Path] = None
    _config_cache: Optional[dict] = None

    @abstractmethod
    async def initialize(self, config: ExtensionConfig) -> None:
        """扩展初始化

        Args:
            config: 扩展配置对象，包含全局配置和 logger
                   扩展可通过 self._load_config_from_yaml() 加载自己的 config.yaml
        """
        pass

    @abstractmethod
    async def shutdown(self) -> None:
        """扩展关闭

        用于释放扩展占用的资源
        """
        pass

    @property
    def metadata(self) -> ExtensionMetadata:
        """扩展元数据

        默认从扩展目录下的 extension.yaml 加载，如果文件不存在或解析失败，
        子类可以覆盖此属性提供自定义实现。

        Returns:
            包含扩展信息的 ExtensionMetadata 对象
        """
        if self._metadata_cache is not None:
            return self._metadata_cache

        self._metadata_cache = self._load_metadata_from_yaml()
        return self._metadata_cache

    def _load_metadata_from_yaml(self) -> ExtensionMetadata:
        """从扩展目录的清单 YAML 加载元数据"""
        import yaml

        root = self._get_extension_dir()
        if root is None:
            raise ValueError(
                "无法确定扩展目录，请在子类中设置目录或调用 set_extension_dir，或覆盖 metadata 属性"
            )

        yaml_path = _manifest_path(root)
        if yaml_path is None:
            raise FileNotFoundError(
                f"扩展元数据文件不存在（期望 {MANIFEST_FILENAME}）: {root}"
            )

        with open(yaml_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

        return ExtensionMetadata(
            id=data.get("id", ""),
            name=data.get("name", ""),
            version=data.get("version", ""),
            description=data.get("description", ""),
            author=data.get("author", ""),
            min_jiuwenswarm_version=data.get("min_jiuwenswarm_version", ""),
            dependencies=data.get("dependencies", {}),
            config_schema=data.get("config_schema"),
            package_type=str(data.get("package_type", "extension")),
            permissions=tuple(
                str(item) for item in data.get("permissions", [])
                if str(item).strip()
            ),
            frontend=tuple(
                dict(item)
                for item in data.get("frontend", [])
                if isinstance(item, dict)
            ),
        )

    def _get_extension_dir(self) -> Optional[Path]:
        """获取扩展包根目录路径"""
        if self._extension_dir is not None:
            return self._extension_dir

        import inspect

        cls = type(self)
        module = inspect.getmodule(cls)
        if module and hasattr(module, "__file__") and module.__file__:
            candidate = Path(module.__file__).parent
            if _manifest_path(candidate) is not None:
                return candidate

        return None

    def set_extension_dir(self, path: Path) -> None:
        """手动设置扩展根目录（含清单 YAML）"""
        self._extension_dir = path
        self._metadata_cache = None
        self._config_cache = None

    def _load_config_from_yaml(self) -> dict:
        """从扩展目录的 config.yaml 加载配置

        Returns:
            配置字典，如果文件不存在则返回空字典
        """
        if self._config_cache is not None:
            return self._config_cache

        import yaml

        root = self._get_extension_dir()
        if root is None:
            return {}

        config_path = root / "config.yaml"
        if not config_path.exists():
            return {}

        with open(config_path, "r", encoding="utf-8") as f:
            self._config_cache = yaml.safe_load(f) or {}

        return self._config_cache


__all__ = ["MANIFEST_FILENAME", "BaseExtension"]
