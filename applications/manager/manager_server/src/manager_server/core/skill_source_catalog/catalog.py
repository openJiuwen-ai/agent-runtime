"""Resolve a configured skill source and search its catalog through SPI."""

from __future__ import annotations

import asyncio
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.skill_source_catalog.bootstrap import ensure_skill_source
from manager_server.core.skill_source_catalog.loader import load_skill_source_extensions
from manager_server.infrastructure.config import settings
from manager_server.infrastructure.logger import get_logger
from manager_server.models.template_models import SOURCE_CONFIG_TEMPLATE_TABLE_DEF

_log = get_logger(__name__)

_SOURCE_TABLE = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
_LIST_ALL_CAP = 10_000
_DEFAULT_PAGE_SIZE = 20
_MAX_PAGE_SIZE = 100
_SEARCH_TIMEOUT_SECONDS = 30.0


def _text(value: Any) -> str:
    return str(value or "").strip()


def _empty_catalog(source_id: str, error: str, *, page: int, page_size: int) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "items": [],
        "page": page,
        "page_size": page_size,
        "count": 0,
        "total": None,
        "next_page": None,
        "error": error,
    }


def _candidate_item(candidate: Any) -> dict[str, Any] | None:
    skill_id = _text(getattr(candidate, "skill_id", ""))
    version_id = _text(getattr(candidate, "version_id", ""))
    name = _text(getattr(candidate, "name", "")) or skill_id
    if not skill_id or not version_id or not name:
        return None
    display_name = _text(getattr(candidate, "display_name", "")) or name
    description = _text(getattr(candidate, "short_description", ""))
    version = _text(getattr(candidate, "version", ""))
    raw_versions = getattr(candidate, "all_versions", ()) or ()
    all_versions = [_text(item) for item in raw_versions if _text(item)]
    if version_id not in all_versions:
        all_versions = [version_id, *all_versions]
    return {
        "skill_id": skill_id,
        "version_id": version_id,
        "name": name,
        "display_name": display_name,
        "description": description,
        "version": version,
        "all_versions": all_versions,
    }


async def _find_skill_source(handler: DBHandler, source_id: str) -> Any | None:
    rows = await handler.list_records(
        _SOURCE_TABLE,
        {"kind": "skill"},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    matched = []
    for row in rows:
        entry = getattr(row, "source_entry", None)
        if not isinstance(entry, dict):
            continue
        if _text(entry.get("source_id")) == source_id:
            matched.append(row)
    if not matched:
        return None
    enabled = [row for row in matched if bool(getattr(row, "enabled", True))]
    return (enabled or matched)[0]


def _source_config_from_row(row: Any, source_id: str) -> Any:
    ensure_skill_source()
    from agent_gateway.extensions.sdk.skill_source import DownloadPolicy, SourceConfig

    entry = dict(getattr(row, "source_entry", None) or {})
    # 与 AgentServer 一致：env:// 引用原样交给扩展解析
    endpoint = _text(entry.get("endpoint_ref"))
    auth_ref = _text(entry.get("auth_ref")) or None
    caps = entry.get("capabilities") or ["search"]
    policy_raw = entry.get("download_policy") if isinstance(entry.get("download_policy"), dict) else {}
    hosts = tuple(
        _text(host) for host in (policy_raw.get("allowed_hosts") or []) if _text(host)
    )
    options = entry.get("options") if isinstance(entry.get("options"), dict) else {}
    return SourceConfig(
        source_id=source_id,
        provider_type=_text(entry.get("provider_type")),
        enabled=bool(getattr(row, "enabled", True)),
        priority=int(entry.get("priority") or 0),
        endpoint_ref=endpoint or None,
        auth_ref=auth_ref,
        capabilities=frozenset(_text(item) for item in caps if _text(item)),
        download_policy=DownloadPolicy(allowed_hosts=hosts) if hosts else None,
        options=options,
        verify_ssl=bool(entry.get("verify_ssl", True)),
        allow_insecure_http=bool(entry.get("allow_insecure_http", False)),
    )


def _provider_type_item(provider_type: str, extension: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "provider_type": provider_type,
        "default_source_id": "",
        "default_display_name": "",
        "default_endpoint_ref": "",
        "capabilities": [],
        "default_allowed_hosts": [],
    }
    hook = getattr(extension, "default_source_config", None)
    if hook is None:
        return item
    try:
        default = hook()
        if default is None:
            return item
        options = getattr(default, "options", None) or {}
        policy = getattr(default, "download_policy", None)
        item.update(
            default_source_id=_text(getattr(default, "source_id", "")),
            default_display_name=_text(options.get("display_name")),
            default_endpoint_ref=_text(getattr(default, "endpoint_ref", "")),
            capabilities=sorted(
                _text(cap) for cap in (getattr(default, "capabilities", None) or ()) if _text(cap)
            ),
            default_allowed_hosts=[
                _text(host) for host in (getattr(policy, "allowed_hosts", None) or ()) if _text(host)
            ],
        )
    except Exception:  # noqa: BLE001
        _log.warning("skill source default config unavailable", provider_type=provider_type, exc_info=True)
    return item


async def list_skill_source_provider_types() -> dict[str, Any]:
    """List provider types registered by skill source extensions loaded in Manager."""
    try:
        extensions = await load_skill_source_extensions()
    except Exception:  # noqa: BLE001
        _log.warning("skill source extensions unavailable", exc_info=True)
        extensions = {}
    return {"items": [_provider_type_item(name, ext) for name, ext in extensions.items()]}


async def fetch_skill_source_catalog(
    handler: DBHandler,
    *,
    source_id: str,
    q: str = "",
    page: int = 1,
    page_size: int = _DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """Search one configured skill source and return catalog rows for the admin UI."""
    source_id = _text(source_id)
    page = max(int(page or 1), 1)
    page_size = min(max(int(page_size or _DEFAULT_PAGE_SIZE), 1), _MAX_PAGE_SIZE)
    if not source_id:
        return _empty_catalog("", "source_id is required", page=page, page_size=page_size)

    row = await _find_skill_source(handler, source_id)
    if row is None:
        return _empty_catalog(source_id, "skill source not found", page=page, page_size=page_size)
    if not bool(getattr(row, "enabled", True)):
        return _empty_catalog(source_id, "skill source is disabled", page=page, page_size=page_size)

    try:
        config = _source_config_from_row(row, source_id)
    except Exception:  # noqa: BLE001
        _log.warning("skill source catalog config invalid", source_id=source_id, exc_info=True)
        return _empty_catalog(source_id, "skill source config invalid", page=page, page_size=page_size)

    if not config.provider_type:
        return _empty_catalog(source_id, "provider_type is missing", page=page, page_size=page_size)
    extensions = await load_skill_source_extensions()
    extension = extensions.get(config.provider_type)
    if extension is None:
        return _empty_catalog(
            source_id,
            f"provider_type is not registered: {config.provider_type}",
            page=page,
            page_size=page_size,
        )

    provider = None
    try:
        ensure_skill_source()
        from agent_gateway.extensions.sdk.skill_source import (
            ProviderInvocationContext,
            SkillSearchRequest,
        )

        provider = extension.create_provider(config)
        start = getattr(provider, "start", None)
        if start is not None:
            await start()
        timeout = float(
            getattr(settings, "team_skills_hub_timeout", _SEARCH_TIMEOUT_SECONDS)
            or _SEARCH_TIMEOUT_SECONDS
        )
        result = await asyncio.wait_for(
            provider.search(
                SkillSearchRequest(q=_text(q), page=page, page_size=page_size),
                ProviderInvocationContext(request_id=f"manager-catalog-{source_id}"),
            ),
            timeout=max(timeout, 1.0),
        )
    except Exception:  # noqa: BLE001
        _log.warning("skill source catalog search failed", source_id=source_id, exc_info=True)
        return _empty_catalog(
            source_id,
            "catalog unavailable",
            page=page,
            page_size=page_size,
        )
    finally:
        close = getattr(provider, "close", None) if provider is not None else None
        if close is not None:
            try:
                await close()
            except Exception:  # noqa: BLE001
                _log.warning("skill source provider close failed", source_id=source_id, exc_info=True)

    items = []
    for candidate in getattr(result, "items", ()) or ():
        mapped = _candidate_item(candidate)
        if mapped is not None:
            items.append(mapped)
    total = getattr(result, "total", None)
    next_page = getattr(result, "next_page", None)
    return {
        "source_id": source_id,
        "items": items,
        "page": page,
        "page_size": page_size,
        "count": len(items),
        "total": total,
        "next_page": next_page,
        "error": "",
    }
