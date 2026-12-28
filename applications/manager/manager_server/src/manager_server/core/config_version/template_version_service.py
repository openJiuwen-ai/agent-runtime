"""Agent / 运行时模板草稿、发布、历史与删除。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.config_version.common import (
    LIST_CAP,
    canonical_hash,
    check_publish_version,
    json_safe,
    max_config_version,
    next_config_version,
    row_get,
    sort_versions_desc,
)
from manager_server.core.config_version.template_draft_edit import (
    apply_catalog_fields,
    apply_published_template_to_live,
    catalog_fields_from,
    reconcile_template_catalog,
    stamp_catalog_fields,
)
from manager_server.core.config_version.template_snapshots import (
    capture_template_ref_snapshot,
    expand_template_snapshot,
    template_exists,
)
from manager_server.infrastructure.utils import iso_datetime, utc_now
from manager_server.models.instance_resource_models import (
    INSTANCE_AGENT_RESOURCE_TABLE_DEF,
    INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
)
from manager_server.models.config_version_models import (
    CLUSTER_CONFIG_DRAFT_TABLE_DEF,
    CLUSTER_CONFIG_VERSION_TABLE_DEF,
    RESOURCE_TEMPLATE_DRAFT_TABLE_DEF,
    RESOURCE_TEMPLATE_VERSION_TABLE_DEF,
    SNAPSHOT_VERSION_DEFAULT,
    TEMPLATE_TYPES,
)

_VERSION_TABLE = RESOURCE_TEMPLATE_VERSION_TABLE_DEF.table_name
_DRAFT_TABLE = RESOURCE_TEMPLATE_DRAFT_TABLE_DEF.table_name


def _require_type(template_type: str) -> str:
    value = str(template_type or "").strip()
    if value not in TEMPLATE_TYPES:
        raise ValueError(f"unsupported template_type: {template_type}")
    return value


def version_out(row: Any, *, include_snapshot: bool = True) -> dict[str, Any]:
    payload = {
        "template_type": row_get(row, "template_type"),
        "template_id": row_get(row, "template_id"),
        "version": row_get(row, "version"),
        "description": row_get(row, "description"),
        "snapshot_version": row_get(row, "snapshot_version"),
        "snapshot_hash": row_get(row, "snapshot_hash"),
        "data": row_get(row, "data"),
        "created_at": iso_datetime(row_get(row, "created_at")),
        "created_by": row_get(row, "created_by"),
        "updated_at": iso_datetime(row_get(row, "updated_at")),
        "updated_by": row_get(row, "updated_by"),
    }
    if include_snapshot:
        payload["ref_snapshot"] = row_get(row, "ref_snapshot")
        payload["snapshot"] = row_get(row, "snapshot")
    return payload


def draft_out(row: Any) -> dict[str, Any]:
    return {
        "template_type": row_get(row, "template_type"),
        "template_id": row_get(row, "template_id"),
        "user_id": row_get(row, "user_id"),
        "base_version": row_get(row, "base_version"),
        "ref_snapshot": row_get(row, "ref_snapshot"),
        "data": row_get(row, "data"),
        "created_at": iso_datetime(row_get(row, "created_at")),
        "created_by": row_get(row, "created_by"),
        "updated_at": iso_datetime(row_get(row, "updated_at")),
        "updated_by": row_get(row, "updated_by"),
    }


class TemplateVersionService:
    def __init__(self, handler: DBHandler) -> None:
        self._h = handler

    async def list_versions(self, template_type: str, template_id: str) -> list[dict[str, Any]]:
        kind = _require_type(template_type)
        rows = await self._h.list_records(
            _VERSION_TABLE,
            {"template_type": kind, "template_id": template_id},
            limit=LIST_CAP,
            offset=0,
        )
        return sort_versions_desc(
            [version_out(row, include_snapshot=False) for row in rows]
        )

    async def get_version(
        self, template_type: str, template_id: str, version: str
    ) -> dict[str, Any] | None:
        kind = _require_type(template_type)
        row = await self._h.get(
            _VERSION_TABLE,
            {"template_type": kind, "template_id": template_id, "version": version},
        )
        return version_out(row) if row is not None else None

    async def latest_version(self, template_type: str, template_id: str) -> str | None:
        items = await self.list_versions(template_type, template_id)
        return max_config_version(items)

    async def head(
        self, template_type: str, template_id: str, user_id: str
    ) -> dict[str, Any]:
        kind = _require_type(template_type)
        versions = await self.list_versions(kind, template_id)
        draft = await reconcile_template_catalog(self._h, kind, template_id, user_id)
        latest = max_config_version(versions)
        return {
            "template_type": kind,
            "template_id": template_id,
            "latest_version": latest,
            "next_version": next_config_version(versions),
            "draft": draft,
            "versions": versions,
        }

    async def get_draft(
        self, template_type: str, template_id: str, user_id: str
    ) -> dict[str, Any] | None:
        kind = _require_type(template_type)
        row = await self._h.get(
            _DRAFT_TABLE,
            {"template_type": kind, "template_id": template_id, "user_id": user_id},
        )
        return draft_out(row) if row is not None else None

    async def save_draft(
        self,
        template_type: str,
        template_id: str,
        user_id: str,
        *,
        ref_snapshot: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        kind = _require_type(template_type)
        if not await template_exists(self._h, kind, template_id):
            raise LookupError(f"{kind} not found: {template_id}")
        snapshot = json_safe(ref_snapshot) if isinstance(ref_snapshot, dict) else None
        if not snapshot:
            snapshot = await capture_template_ref_snapshot(self._h, kind, template_id)
        else:
            catalog = catalog_fields_from(snapshot)
            if catalog:
                await apply_catalog_fields(self._h, kind, template_id, catalog)
            live = await capture_template_ref_snapshot(self._h, kind, template_id)
            snapshot = stamp_catalog_fields(snapshot, live)
        now = utc_now()
        existing = await self._h.get(
            _DRAFT_TABLE,
            {"template_type": kind, "template_id": template_id, "user_id": user_id},
        )
        latest = await self.latest_version(kind, template_id)
        if existing is None:
            await self._h.create(
                _DRAFT_TABLE,
                {
                    "template_type": kind,
                    "template_id": template_id,
                    "user_id": user_id,
                    "base_version": latest,
                    "ref_snapshot": snapshot,
                    "data": data,
                    "created_at": now,
                    "created_by": user_id,
                    "updated_at": now,
                    "updated_by": user_id,
                },
            )
        else:
            await self._h.update(
                _DRAFT_TABLE,
                {"id": row_get(existing, "id")},
                {
                    "ref_snapshot": snapshot,
                    "data": data if data is not None else row_get(existing, "data"),
                    "updated_at": now,
                    "updated_by": user_id,
                },
            )
        saved = await self.get_draft(kind, template_id, user_id)
        if saved is None:
            raise RuntimeError("template draft missing after save")
        return saved

    async def delete_draft(self, template_type: str, template_id: str, user_id: str) -> bool:
        kind = _require_type(template_type)
        existing = await self._h.get(
            _DRAFT_TABLE,
            {"template_type": kind, "template_id": template_id, "user_id": user_id},
        )
        if existing is None:
            return False
        return bool(await self._h.delete(_DRAFT_TABLE, {"id": row_get(existing, "id")}))

    async def publish(
        self,
        template_type: str,
        template_id: str,
        user_id: str,
        *,
        version: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        kind = _require_type(template_type)
        if not await template_exists(self._h, kind, template_id):
            raise LookupError(f"{kind} not found: {template_id}")
        existing_versions = await self.list_versions(kind, template_id)
        resolved = check_publish_version(version or next_config_version(existing_versions), existing_versions)
        draft = await reconcile_template_catalog(self._h, kind, template_id, user_id)
        if draft is None:
            raise ValueError("draft is required to publish")
        live = await capture_template_ref_snapshot(self._h, kind, template_id)
        ref_snapshot = stamp_catalog_fields(dict(draft.get("ref_snapshot") or {}), live)
        snapshot = await expand_template_snapshot(self._h, kind, ref_snapshot)
        now = utc_now()
        await self._h.create(
            _VERSION_TABLE,
            {
                "template_type": kind,
                "template_id": template_id,
                "version": resolved,
                "description": (description or "").strip() or None,
                "ref_snapshot": ref_snapshot,
                "snapshot": snapshot,
                "snapshot_version": SNAPSHOT_VERSION_DEFAULT,
                "snapshot_hash": canonical_hash(ref_snapshot, snapshot),
                "created_at": now,
                "created_by": user_id,
                "updated_at": now,
                "updated_by": user_id,
            },
        )
        await self.delete_draft(kind, template_id, user_id)
        await apply_published_template_to_live(self._h, kind, template_id, ref_snapshot)
        created = await self.get_version(kind, template_id, resolved)
        if created is None:
            raise RuntimeError("template version missing after publish")
        return created

    async def delete_version(
        self, template_type: str, template_id: str, version: str
    ) -> None:
        kind = _require_type(template_type)
        row = await self._h.get(
            _VERSION_TABLE,
            {"template_type": kind, "template_id": template_id, "version": version},
        )
        if row is None:
            raise LookupError(f"template version not found: {template_id}@{version}")
        if await self.is_bound(kind, template_id, version):
            raise ValueError("bound template version cannot be deleted")
        await self._h.delete(_VERSION_TABLE, {"id": row_get(row, "id")})

    async def is_bound(self, template_type: str, template_id: str, version: str) -> bool:
        table = (
            INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name
            if template_type == "agent_template"
            else INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name
        )
        rows = await self._h.list_records(
            table, {"ref_template_id": template_id}, limit=LIST_CAP, offset=0
        )
        for row in rows:
            if str(row_get(row, "reserve1") or "").strip() == version:
                return True
        snapshot_key = (
            "agent_resource_snapshot"
            if template_type == "agent_template"
            else "runtime_resource_snapshot"
        )
        for table_name in (
            CLUSTER_CONFIG_VERSION_TABLE_DEF.table_name,
            CLUSTER_CONFIG_DRAFT_TABLE_DEF.table_name,
        ):
            cluster_rows = await self._h.list_records(
                table_name, {}, limit=LIST_CAP, offset=0
            )
            for cluster_row in cluster_rows:
                items = row_get(cluster_row, snapshot_key) or []
                if not isinstance(items, list):
                    continue
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if (
                        str(item.get("ref_template_id") or "") == template_id
                        and str(item.get("ref_version") or "") == version
                    ):
                        return True
        return False


async def resolve_bind_version(
    handler: DBHandler,
    template_type: str,
    template_id: str,
    ref_version: str | None,
    *,
    fallback_existing: str | None = None,
    keep_existing: bool = False,
) -> str | None:
    requested = (ref_version or "").strip() or None
    service = TemplateVersionService(handler)
    if requested:
        found = await service.get_version(template_type, template_id, requested)
        if found is None:
            raise ValueError(f"template version not found: {template_id}@{requested}")
        return requested
    if keep_existing:
        return (fallback_existing or "").strip() or None
    if fallback_existing:
        return fallback_existing
    return await service.latest_version(template_type, template_id)
