"""A2UI 模板 a2ui_template 业务逻辑。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.sqlalchemy_handler import SQLAlchemyHandler
from sqlalchemy import func, or_, select

from manager_server.core.template.push_template_to_gateway import (
    assert_template_deletable,
    assert_template_not_referenced,
    count_agent_template_reference_counts,
    delete_template_on_referencing_gateways,
    update_template_on_referencing_gateways,
)
from manager_server.infrastructure.common import resolve_order_by
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, utc_now
from manager_server.models.template_models import A2UI_TEMPLATE_TABLE_DEF
from manager_server.schemas.a2ui_fields import (
    A2UI_BOOL_FIELDS,
    normalize_a2ui_protocol_version,
    normalize_a2ui_switches,
    pin_fixed_a2ui_switches,
    validate_a2ui_data,
)
from manager_server.schemas.template_schemas import (
    A2uiTemplateCreateBody,
    A2uiTemplateListQuery,
    A2uiTemplateOut,
    A2uiTemplateUpdateBody,
)
from manager_server.schemas.template_slot_schemas import A2UI_SLOT

_TABLE = A2UI_TEMPLATE_TABLE_DEF.table_name
_KIND = "a2ui_templates"
_ALLOWED_SORT_FIELDS = frozenset({
    "template_name",
    "description",
    "updated_at",
})


def _escape_like(value: str) -> str:
    """转义 LIKE 通配符，避免用户输入的 %/_ 被当成模式。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _matches_search(row: Any, query: str) -> bool:
    needle = query.strip().lower()
    if not needle:
        return True
    fields = [
        str(getattr(row, "template_id", "") or ""),
        str(getattr(row, "template_name", "") or ""),
        str(getattr(row, "description", "") or ""),
    ]
    return any(needle in field.lower() for field in fields)


def _row_get(row: Any, key: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(key)
    return getattr(row, key, None)


def row_to_out(row: Any, *, reference_count: int = 0) -> A2uiTemplateOut:
    return A2uiTemplateOut(
        id=_row_get(row, "id"),
        template_id=str(_row_get(row, "template_id")),
        template_name=_row_get(row, "template_name"),
        description=_row_get(row, "description"),
        enabled=_row_get(row, "enabled"),
        reference_count=reference_count,
        a2ui_enabled=bool(_row_get(row, "a2ui_enabled")),
        protocol_version=str(_row_get(row, "protocol_version") or "0.8"),
        stream_validation_enabled=bool(_row_get(row, "stream_validation_enabled")),
        dev_smoke_tools_enabled=bool(_row_get(row, "dev_smoke_tools_enabled")),
        data=_row_get(row, "data"),
        created_at=iso_datetime(_row_get(row, "created_at")),
        updated_at=iso_datetime(_row_get(row, "updated_at")),
    )


class A2uiTemplateService:
    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def _reference_counts(self) -> dict[str, int]:
        """被引用数：在 Agent 模板 a2ui 槽位引用本类模板的 Agent 模板数。"""
        return await count_agent_template_reference_counts(
            self._handler, slot_keys=frozenset({A2UI_SLOT})
        )

    @staticmethod
    def _build_row_for_create(
        body: A2uiTemplateCreateBody, *, template_id: str
    ) -> dict[str, Any]:
        row = {
            "template_id": template_id,
            "template_name": body.template_name,
            "description": body.description,
            "enabled": body.enabled,
            "a2ui_enabled": body.a2ui_enabled,
            "protocol_version": normalize_a2ui_protocol_version(body.protocol_version),
            "stream_validation_enabled": body.stream_validation_enabled,
            "dev_smoke_tools_enabled": body.dev_smoke_tools_enabled,
            "data": validate_a2ui_data(body.data),
        }
        pin_fixed_a2ui_switches(row)
        return row

    async def create(self, body: A2uiTemplateCreateBody) -> A2uiTemplateOut:
        template_uuid = new_uuid4()
        row = self._build_row_for_create(body, template_id=template_uuid)
        now = utc_now()
        payload = dict(row)
        payload.setdefault("created_at", now)
        payload.setdefault("updated_at", now)
        created = await self._handler.create(_TABLE, payload)
        return row_to_out(created)

    async def get(self, template_id: str) -> A2uiTemplateOut | None:
        row = await self._handler.get(_TABLE, {"template_id": template_id})
        if row is None:
            return None
        counts = await self._reference_counts()
        return row_to_out(row, reference_count=counts.get(str(row.template_id), 0))

    async def _list_with_sql_search(
        self,
        *,
        filters: dict[str, Any],
        search_query: str,
        order_by: list[tuple[str, bool]],
        limit: int,
        offset: int,
    ) -> tuple[list[Any], int]:
        """把 template_id/name/description 模糊匹配下推到 SQL LIKE，再分页。"""
        handler = self._handler
        if not isinstance(handler, SQLAlchemyHandler):
            raise TypeError("A2UI SQL search requires a SQLAlchemy database handler")
        table = handler.get_table(_TABLE)
        pattern = f"%{_escape_like(search_query.lower())}%"
        search_clause = or_(
            func.lower(table.c.template_id).like(pattern, escape="\\"),
            func.lower(table.c.template_name).like(pattern, escape="\\"),
            func.lower(func.coalesce(table.c.description, "")).like(
                pattern, escape="\\"
            ),
        )
        where_clauses = [search_clause]
        for key, value in filters.items():
            where_clauses.append(table.c[key] == value)

        count_stmt = select(func.count()).select_from(table).where(*where_clauses)
        list_stmt = select(table).where(*where_clauses)
        for field, is_desc in order_by:
            column = table.c[field]
            list_stmt = list_stmt.order_by(column.desc() if is_desc else column.asc())
        list_stmt = list_stmt.offset(offset).limit(limit)

        async with handler.session_factory() as session:
            total = int((await session.execute(count_stmt)).scalar_one())
            rows = list((await session.execute(list_stmt)).mappings().all())
        return rows, total

    async def list_templates(self, query: A2uiTemplateListQuery) -> dict[str, Any]:
        page = max(query.page, 1)
        page_size = min(max(query.page_size, 1), 200)
        filters: dict[str, Any] = {}
        if query.enabled is not None:
            filters["enabled"] = query.enabled

        reference_counts = await self._reference_counts()
        order_by = resolve_order_by(
            query.sort_by, query.sort_order, allowed_sort_fields=_ALLOWED_SORT_FIELDS
        )
        search_query = (query.search or "").strip()
        offset = (page - 1) * page_size
        if search_query and isinstance(self._handler, SQLAlchemyHandler) and (
            self._handler.session_factory is not None
        ):
            rows, total = await self._list_with_sql_search(
                filters=filters,
                search_query=search_query,
                order_by=order_by,
                limit=page_size,
                offset=offset,
            )
        elif search_query:
            # 非 SQLAlchemy handler（如单测内存库）退回进程内过滤；分批扫完再分页。
            matched: list[Any] = []
            scan_offset = 0
            batch_size = 1_000
            while True:
                batch = await self._handler.list_records(
                    _TABLE,
                    filters,
                    limit=batch_size,
                    offset=scan_offset,
                    order_by=order_by,
                )
                if not batch:
                    break
                matched.extend(row for row in batch if _matches_search(row, search_query))
                if len(batch) < batch_size:
                    break
                scan_offset += batch_size
            total = len(matched)
            rows = matched[offset:offset + page_size]
        else:
            rows = await self._handler.list_records(
                _TABLE,
                filters,
                limit=page_size,
                offset=offset,
                order_by=order_by,
            )
            total = await self._handler.count_records(_TABLE, filters)

        items = [
            row_to_out(
                r,
                reference_count=reference_counts.get(
                    str(_row_get(r, "template_id") or ""), 0
                ),
            ).model_dump(mode="json")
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
        body: A2uiTemplateUpdateBody,
    ) -> A2uiTemplateOut | None:
        updates = body.model_dump(exclude_unset=True)
        # exclude_unset 会保留显式 null；这些列不允许被清空，剔除以免写库踩坑。
        # description / data 可为 null，因此不在此列。
        for key in (
            "template_name",
            "enabled",
            "a2ui_enabled",
            "protocol_version",
            "stream_validation_enabled",
            "dev_smoke_tools_enabled",
        ):
            if updates.get(key) is None:
                updates.pop(key, None)
        bool_patch = {k: updates[k] for k in A2UI_BOOL_FIELDS if k in updates}
        if bool_patch:
            updates.update(normalize_a2ui_switches(bool_patch))
        if "protocol_version" in updates:
            updates["protocol_version"] = normalize_a2ui_protocol_version(
                updates["protocol_version"]
            )
        if "data" in updates:
            updates["data"] = validate_a2ui_data(updates["data"])
        if updates:
            pin_fixed_a2ui_switches(updates)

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
                self._handler, template_id, _KIND, action="disable"
            )

        await update_template_on_referencing_gateways(
            self._handler,
            _KIND,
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
        await assert_template_deletable(self._handler, template_id, _KIND)
        await delete_template_on_referencing_gateways(
            self._handler,
            _KIND,
            template_id,
        )
        return await self._handler.delete(_TABLE, {"template_id": template_id})
