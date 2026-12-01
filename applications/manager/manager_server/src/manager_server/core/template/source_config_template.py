"""源配置模板 source_config_template 业务逻辑。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.push_template_to_gateway import (
    assert_template_deletable,
    assert_template_not_referenced,
    count_agent_template_reference_counts,
    delete_template_on_referencing_gateways,
    update_template_on_referencing_gateways,
)
from manager_server.infrastructure.common import resolve_order_by
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, utc_now
from manager_server.models.template_models import SOURCE_CONFIG_TEMPLATE_TABLE_DEF
from manager_server.schemas.template_schemas import (
    SourceConfigTemplateCreateBody,
    SourceConfigTemplateListQuery,
    SourceConfigTemplateOut,
    SourceConfigTemplateUpdateBody,
)
from manager_server.schemas.template_slot_schemas import SOURCE_CONFIG_SLOT

_TABLE = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
_LIST_ALL_CAP = 10_000
_ALLOWED_SORT_FIELDS = frozenset({
    "template_name",
    "description",
    "kind",
    "updated_at",
})


def _matches_search(row: Any, query: str) -> bool:
    needle = query.strip().lower()
    if not needle:
        return True
    source_entry = getattr(row, "source_entry", None)
    source_id = ""
    provider_type = ""
    if isinstance(source_entry, dict):
        source_id = str(source_entry.get("source_id", "") or "")
        provider_type = str(source_entry.get("provider_type", "") or "")
    fields = [
        str(getattr(row, "template_id", "") or ""),
        str(getattr(row, "template_name", "") or ""),
        str(getattr(row, "description", "") or ""),
        str(getattr(row, "kind", "") or ""),
        source_id,
        provider_type,
    ]
    return any(needle in field.lower() for field in fields)


def row_to_out(row: Any, *, reference_count: int = 0) -> SourceConfigTemplateOut:
    return SourceConfigTemplateOut(
        id=row.id,
        template_id=str(row.template_id),
        template_name=row.template_name,
        description=row.description,
        kind=row.kind,
        source_entry=row.source_entry,
        enabled=row.enabled,
        reference_count=reference_count,
        data=row.data,
        created_at=iso_datetime(row.created_at),
        updated_at=iso_datetime(row.updated_at),
    )


class SourceConfigTemplateService:
    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def _reference_counts(self) -> dict[str, int]:
        return await count_agent_template_reference_counts(
            self._handler, slot_keys=frozenset({SOURCE_CONFIG_SLOT})
        )

    @staticmethod
    def _build_row_for_create(
        body: SourceConfigTemplateCreateBody, *, template_id: str
    ) -> dict[str, Any]:
        return {
            "template_id": template_id,
            "template_name": body.template_name,
            "description": body.description,
            "kind": body.kind,
            "source_entry": body.source_entry,
            "enabled": body.enabled,
            "data": body.data,
        }

    async def create(self, body: SourceConfigTemplateCreateBody) -> SourceConfigTemplateOut:
        template_uuid = new_uuid4()
        row = self._build_row_for_create(body, template_id=template_uuid)
        now = utc_now()
        payload = dict(row)
        payload.setdefault("created_at", now)
        payload.setdefault("updated_at", now)
        created = await self._handler.create(_TABLE, payload)
        return row_to_out(created)

    async def get(self, template_id: str) -> SourceConfigTemplateOut | None:
        row = await self._handler.get(_TABLE, {"template_id": template_id})
        if row is None:
            return None
        counts = await self._reference_counts()
        return row_to_out(row, reference_count=counts.get(str(row.template_id), 0))

    async def list_templates(self, query: SourceConfigTemplateListQuery) -> dict[str, Any]:
        page = max(query.page, 1)
        page_size = min(max(query.page_size, 1), 200)
        filters: dict[str, Any] = {}
        if query.enabled is not None:
            filters["enabled"] = query.enabled
        if query.kind:
            filters["kind"] = query.kind

        reference_counts = await self._reference_counts()
        order_by = resolve_order_by(
            query.sort_by, query.sort_order, allowed_sort_fields=_ALLOWED_SORT_FIELDS
        )
        search_query = (query.search or "").strip()
        if search_query:
            rows = await self._handler.list_records(
                _TABLE,
                filters,
                limit=_LIST_ALL_CAP,
                offset=0,
                order_by=order_by,
            )
            items = [
                row_to_out(
                    r, reference_count=reference_counts.get(str(r.template_id), 0)
                ).model_dump(mode="json")
                for r in rows
                if _matches_search(r, search_query)
            ]
            total = len(items)
            offset = (page - 1) * page_size
            page_items = items[offset:offset + page_size]
            return {
                "items": page_items,
                "total": total,
                "page": page,
                "page_size": page_size,
            }

        offset = (page - 1) * page_size
        rows = await self._handler.list_records(
            _TABLE,
            filters,
            limit=page_size,
            offset=offset,
            order_by=order_by,
        )
        total = await self._handler.count_records(_TABLE, filters)
        items = [
            row_to_out(r, reference_count=reference_counts.get(str(r.template_id), 0)).model_dump(
                mode="json"
            )
            for r in rows
        ]
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def update(
        self,
        template_id: str,
        body: SourceConfigTemplateUpdateBody,
    ) -> SourceConfigTemplateOut | None:
        updates = body.model_dump(exclude_unset=True)

        if not updates:
            row = await self._handler.get(_TABLE, {"template_id": template_id})
            if row is None:
                return None
            counts = await self._reference_counts()
            return row_to_out(row, reference_count=counts.get(str(row.template_id), 0))

        existing = await self._handler.get(_TABLE, {"template_id": template_id})
        if existing is None:
            return None

        if updates.get("enabled") is False and bool(getattr(existing, "enabled", True)):
            await assert_template_not_referenced(
                self._handler, template_id, "source_config_templates", action="disable"
            )

        await update_template_on_referencing_gateways(
            self._handler,
            "source_config_templates",
            template_id,
            updates,
        )
        payload = dict(updates)
        payload["updated_at"] = utc_now()
        row = await self._handler.update(
            _TABLE, {"template_id": template_id}, payload
        )
        if row is None:
            return None
        counts = await self._reference_counts()
        return row_to_out(row, reference_count=counts.get(str(row.template_id), 0))

    async def delete(self, template_id: str) -> bool:
        row = await self._handler.get(_TABLE, {"template_id": template_id})
        if row is None:
            return False
        await assert_template_deletable(self._handler, template_id, "source_config_templates")
        await delete_template_on_referencing_gateways(
            self._handler,
            "source_config_templates",
            template_id,
        )
        return await self._handler.delete(_TABLE, {"template_id": template_id})
