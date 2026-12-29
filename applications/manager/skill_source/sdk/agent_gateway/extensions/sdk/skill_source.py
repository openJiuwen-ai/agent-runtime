# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Public Skill Source SPI used by extensions.

真源在本模块；``jiuwenswarm/extensions/sdk/skill_source.py`` 为转发别名。
Providers translate a remote catalogue protocol into the common models below.
They deliberately do not install, update, or remove workspace files.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx  # noqa: F401 - re-exported module binding for downstream test monkeypatching

from agent_gateway.extensions.sdk.base import (
    BaseExtension,
    DownloadPolicy,
    _ArtifactSourceProviderBase,
    _prune_empty_fields,
    _verification_result_to_dict,
)

SKILL_CAPABILITIES = frozenset(
    {"search", "get_artifact", "check_updates", "get_detail"}
)


@dataclass(frozen=True)
class SkillRef:
    source_id: str
    skill_id: str


@dataclass(frozen=True)
class SourceConfig:
    source_id: str
    provider_type: str
    enabled: bool = True
    priority: int = 0
    endpoint_ref: str | None = None
    auth_ref: str | None = None
    capabilities: frozenset[str] = frozenset()
    download_policy: DownloadPolicy | None = None
    options: Mapping[str, Any] = field(default_factory=dict)
    verify_ssl: bool = True
    # Opt-in plaintext HTTP for Provider default download_artifact. Keep False
    # unless the source truly cannot serve HTTPS (MITM risk on cleartext).
    allow_insecure_http: bool = False


@dataclass(frozen=True)
class SourceDescriptor:
    source_id: str
    provider_type: str
    display_name: str
    enabled: bool
    priority: int
    capabilities: frozenset[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "provider_type": self.provider_type,
            "display_name": self.display_name,
            "enabled": self.enabled,
            "priority": self.priority,
            "capabilities": sorted(self.capabilities),
        }


@dataclass(frozen=True)
class SkillSearchRequest:
    q: str = ""
    page: int = 1
    page_size: int = 20
    filters: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SkillCandidate:
    """Catalogue card for search results.

    Shared display fields with Connector Candidate / Detail: ``display_name``,
    ``short_description``, ``icon_uri``, ``tags``, ``category_name``. Market
    extras such as ``owner_display_name`` / ``download_count`` / ``asset_type``
    / ``updated_at`` belong in ``metadata``, not as first-class fields.
    """

    source_id: str
    skill_id: str
    version_id: str
    name: str
    display_name: str = ""
    short_description: str | None = None
    version: str | None = None
    icon_uri: str = ""
    tags: tuple[str, ...] = ()
    category_name: str = ""
    all_versions: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        raw: dict[str, Any] = {
            "source_id": self.source_id,
            "skill_id": self.skill_id,
            "version_id": self.version_id,
            "name": self.name,
            "display_name": self.display_name,
            "short_description": self.short_description,
            "version": self.version,
            "icon_uri": self.icon_uri,
            "tags": list(self.tags),
            "category_name": self.category_name,
            "all_versions": list(self.all_versions),
            "metadata": dict(self.metadata),
        }
        return _prune_empty_fields(raw)


@dataclass(frozen=True)
class SkillSearchResult:
    """One search page. Aligned with ``ConnectorSearchResult``.

    ``page`` / ``page_size`` stay on the request (and host RPC echo).
    """

    items: tuple[SkillCandidate, ...]
    total: int | None = None
    next_page: int | None = None


@dataclass(frozen=True)
class SkillDetail:
    """Catalogue detail for one skill (optional ``get_detail`` capability).

    Display fields align with ``SkillCandidate`` / Connector Detail:
    ``display_name``, ``short_description``, ``icon_uri``, ``tags``,
    ``category_name``, plus detail-only ``detail_description`` / ``changelog``.
    """

    source_id: str
    skill_id: str
    name: str
    display_name: str
    version_id: str = ""
    short_description: str | None = None
    detail_description: str = ""
    changelog: str = ""
    icon_uri: str = ""
    tags: tuple[str, ...] = ()
    category_name: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        raw: dict[str, Any] = {
            "source_id": self.source_id,
            "skill_id": self.skill_id,
            "name": self.name,
            "display_name": self.display_name,
            "version_id": self.version_id,
            "short_description": self.short_description,
            "detail_description": self.detail_description,
            "changelog": self.changelog,
            "icon_uri": self.icon_uri,
            "tags": list(self.tags),
            "category_name": self.category_name,
            "metadata": dict(self.metadata),
        }
        return _prune_empty_fields(raw)


@dataclass(frozen=True)
class InstalledArtifact:
    source_id: str
    skill_id: str
    version_id: str
    version: str | None = None
    fingerprint: str | None = None


@dataclass(frozen=True)
class SkillUpdateStatus:
    """Update check outcome for one installed skill.

    Field shape aligns with ``ConnectorUpdateStatus``.
    """

    skill_ref: SkillRef
    current_version_id: str
    latest_version_id: str | None
    has_update: bool
    latest_version: str | None = None
    fingerprint_matched: bool | None = None
    accessible: bool | None = None
    remote_status: str = "unknown"
    error_code: str | None = None


@dataclass(frozen=True)
class ArtifactDescriptor:
    """Remote artifact metadata used by download and verify.

    Identity is flat (``source_id`` / ``skill_id`` / ``version_id``), matching
    ``SkillCandidate`` / ``InstalledArtifact``. Content integrity uses
    ``content_sha256`` only (aligned with Connector SPI). Providers that still
    see Hub ``checksum_sha256`` / ``artifact_sha256`` should map them into
    ``content_sha256`` at the boundary.
    """

    source_id: str
    skill_id: str
    version_id: str
    download_url: str
    content_sha256: str | None = None
    signature: str | None = None
    signature_algorithm: str | None = None
    signature_encoding: str | None = None
    signature_scope: str | None = None
    key_id: str | None = None
    fingerprint: str | None = None
    content_length: int | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


class SkillCapabilityError(RuntimeError):
    """Raised when a Provider does not support the requested capability."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class SkillArtifactVerificationError(RuntimeError):
    """Raised when default or provider verification rejects an artifact."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class SkillDownloadError(RuntimeError):
    """Raised when default or provider download rejects an artifact URL/body."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SkillVerificationResult:
    """Outcome of a successful skill artifact verification.

    Aligned with ``ConnectorVerificationResult``: ``verified=True`` means a
    signature was checked and accepted. Optional algorithm/scope/key_id record
    what the artifact declared and the verifier accepted (not the platform
    policy itself). Source-private audit knobs belong in ``metadata``.
    """

    verified: bool
    content_sha256: str
    algorithm: str | None = None
    scope: str | None = None
    key_id: str | None = None
    verified_at: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return _verification_result_to_dict(
            verified=self.verified,
            content_sha256=self.content_sha256,
            algorithm=self.algorithm,
            scope=self.scope,
            key_id=self.key_id,
            verified_at=self.verified_at,
            metadata=self.metadata,
        )


@dataclass(frozen=True)
class ProviderInvocationContext:
    """Per-call context passed into Skill Source SPI methods.

    ``user_id`` / ``group_id`` / ``bot_id`` are optional terminal-identity
    hints. When present, Providers may use them only for authorization and
    quota decisions. Do not log, persist, forward to third parties, or copy
    them into search filters / catalogue query parameters. The platform host
    decides whether to populate these fields; absence means identity is not
    in scope for the call.
    """

    request_id: str
    trace_id: str | None = None
    authorization_scope: str | None = None
    credential_ref: str | None = None
    user_id: str | None = None
    group_id: str | None = None
    bot_id: str | None = None


class SkillSourceProvider(_ArtifactSourceProviderBase):
    """Remote catalogue adapter. Workspace mutation is intentionally absent."""

    _source_kind = "skill"
    _download_policy_cls = DownloadPolicy
    _download_error_cls = SkillDownloadError
    _verify_error_cls = SkillArtifactVerificationError

    @abstractmethod
    async def search(
        self,
        request: SkillSearchRequest,
        context: ProviderInvocationContext,
    ) -> SkillSearchResult:
        raise NotImplementedError

    async def get_detail(
        self,
        skill_ref: SkillRef,
        version_id: str,
        context: ProviderInvocationContext,
    ) -> SkillDetail:
        """Return skill detail for one version when the source supports ``get_detail``.

        Same identity shape as ``get_artifact``: caller supplies ``version_id``.
        """
        raise SkillCapabilityError(
            "capability_unsupported",
            f"skill source {self.source_id} does not support get_detail",
        )

    async def check_updates(
        self,
        installed: Sequence[InstalledArtifact],
        context: ProviderInvocationContext,
    ) -> Sequence[SkillUpdateStatus]:
        """Return update status for the full same-source ``installed`` batch.

        Implementations that advertise ``check_updates`` must override this and
        process the list as a batch: prefer one bulk/list remote call, or
        bounded-concurrency per-id lookups when the market only exposes
        single-id APIs. Do not document or ship a serial for-each-search as the
        normative pattern. The generic default raises
        ``SkillCapabilityError`` (aligned with ``get_detail`` / Connector).
        """
        del installed, context
        raise SkillCapabilityError(
            "capability_unsupported",
            f"skill source {self.source_id} does not support check_updates",
        )

    @abstractmethod
    async def get_artifact(
        self,
        skill_ref: SkillRef,
        version_id: str,
        context: ProviderInvocationContext,
    ) -> ArtifactDescriptor:
        raise NotImplementedError


class SkillSourceExtension(BaseExtension, ABC):
    """Factory registered by a trusted extension package."""

    provider_type: str

    @abstractmethod
    def create_provider(self, config: SourceConfig) -> SkillSourceProvider:
        raise NotImplementedError

    def default_source_config(self) -> SourceConfig | None:
        """Return the default source offered by this extension, or None.

        是否提供默认源由扩展包自行决定（例如内置参考源在企业版默认关闭）。
        返回 None 表示该扩展不提供默认源；提供时平台在启动和管理面配置
        重载时经 bind_extension 注册。配置来源（skill_sources）的 enabled
        不受此钩子影响，仍由配置驱动。
        """
        return None
