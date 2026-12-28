"""模板编辑：名称和描述写入现表，其余配置写入当前用户草稿。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.config_version.common import canonical_hash, json_safe
from manager_server.core.config_version.template_snapshots import (
    capture_template_ref_snapshot,
)
from manager_server.core.template.agent_template import AgentTemplateService
from manager_server.core.template.service_config_template import ServiceConfigTemplateService
from manager_server.core.template.template_ref_guard import assert_template_refs_exist
from manager_server.models.config_version_models import (
    TEMPLATE_TYPE_AGENT,
    TEMPLATE_TYPE_SERVICE,
)
from manager_server.schemas.template_schemas import (
    AgentTemplateUpdateBody,
    ServiceConfigTemplateUpdateBody,
)

CATALOG_FIELDS = frozenset({"template_name", "description"})
_IGNORE_VERSIONED_KEYS = frozenset(
    {
        "id",
        "created_at",
        "updated_at",
        "reference_count",
        "bound_containers",
        "main_image",
        "template_name",
        "description",
    }
)


def overlay_template_view(live: dict[str, Any] | Any, draft: dict[str, Any] | None) -> dict[str, Any]:
    if hasattr(live, "model_dump"):
        payload = live.model_dump(mode="json")
    elif isinstance(live, dict):
        payload = dict(live)
    else:
        payload = dict(live)
    if not draft:
        return payload
    snapshot = draft.get("ref_snapshot") if isinstance(draft, dict) else None
    if not isinstance(snapshot, dict):
        return payload
    merged = dict(payload)
    for key, value in snapshot.items():
        if key in {"id", "created_at", "reference_count"} or key in CATALOG_FIELDS:
            continue
        merged[key] = value
    if draft.get("updated_at"):
        merged["updated_at"] = draft.get("updated_at")
    merged["template_name"] = payload.get("template_name")
    merged["description"] = payload.get("description")
    return merged


def catalog_fields_from(payload: dict[str, Any] | None) -> dict[str, Any]:
    source = payload or {}
    catalog: dict[str, Any] = {}
    if "template_name" in source and source.get("template_name") is not None:
        catalog["template_name"] = source.get("template_name")
    if "description" in source:
        catalog["description"] = source.get("description")
    return catalog


def stamp_catalog_fields(snapshot: dict[str, Any], live: dict[str, Any]) -> dict[str, Any]:
    stamped = dict(snapshot)
    stamped["template_name"] = live.get("template_name")
    stamped["description"] = live.get("description")
    return stamped


def versioned_snapshot_view(snapshot: dict[str, Any] | None) -> dict[str, Any]:
    source = snapshot or {}
    return {
        key: json_safe(value)
        for key, value in source.items()
        if key not in _IGNORE_VERSIONED_KEYS
    }


async def apply_catalog_fields(
    handler: DBHandler,
    template_type: str,
    template_id: str,
    catalog: dict[str, Any],
) -> None:
    updates = catalog_fields_from(catalog)
    if not updates:
        return
    live = await capture_template_ref_snapshot(handler, template_type, template_id)
    pending = {
        key: value
        for key, value in updates.items()
        if live.get(key) != value
    }
    if not pending:
        return
    if template_type == TEMPLATE_TYPE_AGENT:
        await AgentTemplateService(handler).update(
            template_id, AgentTemplateUpdateBody(**pending)
        )
        return
    if template_type == TEMPLATE_TYPE_SERVICE:
        await ServiceConfigTemplateService(handler).update(
            template_id, ServiceConfigTemplateUpdateBody(**pending)
        )
        return
    raise ValueError(f"unsupported template_type: {template_type}")


async def reconcile_template_catalog(
    handler: DBHandler,
    template_type: str,
    template_id: str,
    user_id: str,
) -> dict[str, Any] | None:
    """把旧草稿里的名称/描述提升到现表，并丢掉只改了目录字段的草稿。"""
    from manager_server.core.config_version.template_version_service import (
        TemplateVersionService,
    )

    service = TemplateVersionService(handler)
    draft = await service.get_draft(template_type, template_id, user_id)
    if draft is None:
        return None
    snapshot = dict(draft.get("ref_snapshot") or {})
    live = await capture_template_ref_snapshot(handler, template_type, template_id)
    catalog = catalog_fields_from(snapshot)
    pending = {
        key: value
        for key, value in catalog.items()
        if live.get(key) != value
    }
    # 旧草稿曾把名称/描述写进版本草稿；现表仍是旧值时，把目录字段提升到现表。
    if pending:
        await apply_catalog_fields(handler, template_type, template_id, pending)
        live = await capture_template_ref_snapshot(handler, template_type, template_id)
        if canonical_hash(versioned_snapshot_view(snapshot)) == canonical_hash(
            versioned_snapshot_view(live)
        ):
            await service.delete_draft(template_type, template_id, user_id)
            return None
    stamped = stamp_catalog_fields(snapshot, live)
    if stamped != snapshot:
        return await service.save_draft(
            template_type,
            template_id,
            user_id,
            ref_snapshot=stamped,
            data=draft.get("data"),
        )
    return draft


async def overlay_current_user_draft(
    handler: DBHandler,
    template_type: str,
    template_id: str,
    user_id: str,
    live: dict[str, Any] | Any,
) -> dict[str, Any]:
    draft = await reconcile_template_catalog(handler, template_type, template_id, user_id)
    if template_type == TEMPLATE_TYPE_AGENT:
        live_row = await AgentTemplateService(handler).get(template_id)
    else:
        live_row = await ServiceConfigTemplateService(handler).get(template_id)
    if live_row is None:
        live_row = live
    return overlay_template_view(live_row, draft)


async def overlay_list_items(
    handler: DBHandler,
    template_type: str,
    user_id: str,
    items: list[Any],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items:
        payload = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        template_id = str(payload.get("template_id") or "")
        if not template_id:
            out.append(payload)
            continue
        out.append(
            await overlay_current_user_draft(
                handler, template_type, template_id, user_id, payload
            )
        )
    return out


async def save_template_patch_as_draft(
    handler: DBHandler,
    template_type: str,
    template_id: str,
    user_id: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    from manager_server.core.config_version.template_version_service import (
        TemplateVersionService,
    )

    service = TemplateVersionService(handler)
    await reconcile_template_catalog(handler, template_type, template_id, user_id)
    catalog = catalog_fields_from(updates)
    versioned = {
        key: value
        for key, value in updates.items()
        if key not in CATALOG_FIELDS
    }
    if catalog:
        await apply_catalog_fields(handler, template_type, template_id, catalog)

    live = await capture_template_ref_snapshot(handler, template_type, template_id)
    if versioned:
        draft = await service.get_draft(template_type, template_id, user_id)
        snapshot = dict((draft or {}).get("ref_snapshot") or live)
        for key, value in versioned.items():
            if value is None and key in {"enabled", "template_ref"}:
                continue
            snapshot[key] = value
        snapshot = stamp_catalog_fields(snapshot, live)
        if template_type == TEMPLATE_TYPE_AGENT and snapshot.get("template_ref") is not None:
            await assert_template_refs_exist(handler, snapshot.get("template_ref") or {})
        if canonical_hash(versioned_snapshot_view(snapshot)) == canonical_hash(
            versioned_snapshot_view(live)
        ):
            await service.delete_draft(template_type, template_id, user_id)
        else:
            await service.save_draft(
                template_type,
                template_id,
                user_id,
                ref_snapshot=snapshot,
            )
    elif catalog:
        draft = await service.get_draft(template_type, template_id, user_id)
        if draft is not None:
            snapshot = stamp_catalog_fields(dict(draft.get("ref_snapshot") or live), live)
            await service.save_draft(
                template_type,
                template_id,
                user_id,
                ref_snapshot=snapshot,
                data=draft.get("data"),
            )

    if template_type == TEMPLATE_TYPE_AGENT:
        live_row = await AgentTemplateService(handler).get(template_id)
    else:
        live_row = await ServiceConfigTemplateService(handler).get(template_id)
    if live_row is None:
        raise LookupError(f"{template_type} not found: {template_id}")
    saved = await service.get_draft(template_type, template_id, user_id)
    return overlay_template_view(live_row, saved)


async def apply_published_template_to_live(
    handler: DBHandler,
    template_type: str,
    template_id: str,
    ref_snapshot: dict[str, Any],
) -> None:
    snapshot = dict(ref_snapshot or {})
    snapshot.pop("template_id", None)
    for key in CATALOG_FIELDS:
        snapshot.pop(key, None)
    if template_type == TEMPLATE_TYPE_AGENT:
        body = AgentTemplateUpdateBody(
            template_ref=snapshot.get("template_ref"),
            enabled=snapshot.get("enabled"),
            data=snapshot.get("data"),
        )
        await AgentTemplateService(handler).update(template_id, body)
        return
    if template_type == TEMPLATE_TYPE_SERVICE:
        allowed = set(ServiceConfigTemplateUpdateBody.model_fields) - CATALOG_FIELDS
        payload = {key: snapshot[key] for key in allowed if key in snapshot}
        await ServiceConfigTemplateService(handler).update(
            template_id, ServiceConfigTemplateUpdateBody(**payload)
        )
