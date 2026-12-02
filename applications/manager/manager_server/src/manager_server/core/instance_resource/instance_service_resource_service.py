"""实例服务资源授权 instance_service_resource 业务逻辑（授权即实例化）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.service_config_template import ServiceConfigTemplateService
from manager_server.core.instance_access import auto_bind_from_match_expr
from manager_server.core.instance_resource.runtime_config_sync import sync_runtime_config
from manager_server.core.template.push_template_to_runtime import (
    record_service_template_ref_on_runtime,
    unrecord_service_template_ref_on_runtime,
)
from manager_server.infrastructure.common import resolve_order_by
from manager_server.infrastructure.errors import AppError, ErrorCodes
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.match_expr import merge_match_exprs
from manager_server.infrastructure.resource_id import is_valid_resource_id
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, strip_optional, utc_now
from manager_server.models.instance_resource_models import INSTANCE_SERVICE_RESOURCE_TABLE_DEF
from manager_server.models.template_models import SERVICE_CONFIG_TEMPLATE_TABLE_DEF

_log = get_logger(__name__)
_GRANT = INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name
_SVC_TPL = SERVICE_CONFIG_TEMPLATE_TABLE_DEF.table_name
_CAP = 100_000
_ALLOWED_GRANT_SORT_FIELDS = frozenset(
    {
        "resource_id",
        "resource_name",
        "priority",
        "granted_by",
        "expires_at",
        "enabled",
        "updated_at",
        "ref_template_id",
    }
)
_DEFAULT_GRANT_ORDER_BY: list[tuple[str, bool]] = [
    ("priority", False),
    ("id", False),
]


def _g(row: Any, key: str, default: Any = None) -> Any:
    return getattr(row, key, default)


async def _delete_where(
    handler: DBHandler, table: str, filters: dict[str, Any], pk_field: str
) -> None:
    rows = await handler.list_records(table, filters, limit=_CAP, offset=0)
    for r in rows:
        await handler.delete(table, {pk_field: _g(r, pk_field)})


def grant_out(row: Any) -> dict[str, Any]:
    expr = _g(row, "match_expr")
    if expr is None:
        expr = []
    return {
        "id": _g(row, "id"),
        "jiuwenclaw_id": _g(row, "jiuwenclaw_id"),
        "resource_id": _g(row, "resource_id"),
        "resource_name": _g(row, "resource_name"),
        "resource_desc": _g(row, "resource_desc"),
        "ref_template_id": _g(row, "ref_template_id"),
        "match_expr": expr,
        "priority": int(_g(row, "priority", 0) or 0),
        "granted_by": _g(row, "granted_by"),
        "expires_at": iso_datetime(_g(row, "expires_at")),
        "enabled": bool(_g(row, "enabled", True)),
        "data": _g(row, "data"),
        "created_at": iso_datetime(_g(row, "created_at")),
        "updated_at": iso_datetime(_g(row, "updated_at")),
    }


class InstanceServiceResourceService:
    """实例服务资源授权（instance_service_resource）。"""

    def __init__(self, handler: DBHandler) -> None:
        self._h = handler
        self._tpl = ServiceConfigTemplateService(handler)

    async def _refresh_agent_clients(self, jiuwenclaw_id: str, resource_rows: list[Any]) -> None:
        from manager_server.core.agent_definition.keycloak_client import refresh_gateway_agent_clients

        try:
            await refresh_gateway_agent_clients(self._h, jiuwenclaw_id, runtime_resources=resource_rows)
        except Exception as exc:
            raise ValueError("failed to refresh Agent credentials on Gateway; please retry") from exc

    async def list_grants(self, template_id: str, jiuwenclaw_id: str | None = None) -> list[dict[str, Any]]:
        filters: dict[str, Any] = {"ref_template_id": template_id}
        if jiuwenclaw_id:
            filters["jiuwenclaw_id"] = jiuwenclaw_id
        rows = await self._h.list_records(_GRANT, filters, limit=_CAP, offset=0)
        return [grant_out(r) for r in rows]

    async def create_resource(
        self,
        jiuwenclaw_id: str,
        template_id: str,
        match_exprs: list[Any],
        *,
        resource_id: str | None = None,
        resource_name: str | None = None,
        resource_desc: str | None = None,
        priority: int = 0,
        granted_by: str | None = None,
        enabled: bool = True,
        expires_at: datetime | None = None,
        data: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if not match_exprs:
            raise ValueError("match_exprs must not be empty")
        rid = (resource_id or "").strip() or None
        if rid:
            if not is_valid_resource_id(rid):
                raise AppError(
                    ErrorCodes.RESOURCE_ID_INVALID,
                    status_code=400,
                    resource_id=rid,
                )
            # resource_id 全局唯一；创建时若已存在则拒绝，避免误覆盖
            existing = await self._h.list_records(
                _GRANT, {"resource_id": rid}, limit=1, offset=0
            )
            if existing:
                raise AppError(
                    ErrorCodes.RESOURCE_ID_ALREADY_EXISTS,
                    status_code=409,
                    resource_id=rid,
                )
        return await self._write_grants(
            jiuwenclaw_id,
            template_id,
            match_exprs,
            resource_id=rid,
            resource_name=resource_name,
            resource_desc=resource_desc,
            priority=priority,
            granted_by=granted_by,
            enabled=enabled,
            expires_at=expires_at,
            data=data,
        )

    async def update_resource(
        self,
        jiuwenclaw_id: str,
        resource_id: str,
        match_exprs: list[Any],
        *,
        ref_template_id: str | None = None,
        resource_name: str | None = None,
        resource_desc: str | None = None,
        priority: int = 0,
        granted_by: str | None = None,
        enabled: bool = True,
        expires_at: datetime | None = None,
        data: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        rid = str(resource_id).strip()
        if not rid:
            raise ValueError("resource_id is required")
        if not match_exprs:
            raise ValueError("match_exprs must not be empty")
        existing = await self._h.list_records(
            _GRANT,
            {"jiuwenclaw_id": jiuwenclaw_id, "resource_id": rid},
            limit=_CAP,
            offset=0,
        )
        if not existing:
            raise LookupError(f"instance service resource not found: {rid}")
        old_template_id = str(_g(existing[0], "ref_template_id") or "").strip()
        template_id = (ref_template_id or "").strip() or old_template_id
        if not template_id:
            raise ValueError("ref_template_id is required")
        return await self._write_grants(
            jiuwenclaw_id,
            template_id,
            match_exprs,
            resource_id=rid,
            previous_template_id=old_template_id,
            resource_name=resource_name,
            resource_desc=resource_desc,
            priority=priority,
            granted_by=granted_by,
            enabled=enabled,
            expires_at=expires_at,
            data=data,
        )

    async def _list_instance_rows(self, jiuwenclaw_id: str) -> list[Any]:
        return await self._h.list_records(
            _GRANT,
            {"jiuwenclaw_id": jiuwenclaw_id},
            limit=_CAP,
            offset=0,
        )

    async def _assert_unique_enabled_priority(
        self,
        *,
        jiuwenclaw_id: str,
        priority: int,
        enabled: bool,
        exclude_resource_id: str | None = None,
    ) -> None:
        """同一集群内，启用中的运行时授权 priority 不可重复。停用行不参与校验。"""
        if not enabled:
            return
        rows = await self._h.list_records(
            _GRANT,
            {"jiuwenclaw_id": jiuwenclaw_id, "enabled": True},
            limit=_CAP,
            offset=0,
        )
        for row in rows:
            rid = str(_g(row, "resource_id") or "").strip()
            if exclude_resource_id and rid == exclude_resource_id:
                continue
            if int(_g(row, "priority", 0) or 0) == int(priority):
                raise ValueError(
                    "priority already used by an enabled policy in this cluster"
                )

    @staticmethod
    def _project_upsert(
        current: list[Any],
        resource_id: str,
        new_row: dict[str, Any],
    ) -> list[Any]:
        rid = str(resource_id).strip()
        kept = [row for row in current if str(_g(row, "resource_id") or "").strip() != rid]
        return [*kept, new_row]

    @staticmethod
    def _project_without(current: list[Any], resource_id: str) -> list[Any]:
        rid = str(resource_id).strip()
        return [row for row in current if str(_g(row, "resource_id") or "").strip() != rid]

    async def _write_grants(
        self,
        jiuwenclaw_id: str,
        template_id: str,
        match_exprs: list[Any],
        *,
        resource_id: str | None = None,
        previous_template_id: str | None = None,
        resource_name: str | None = None,
        resource_desc: str | None = None,
        priority: int = 0,
        granted_by: str | None = None,
        enabled: bool = True,
        expires_at: datetime | None = None,
        data: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if await self._tpl.get(template_id) is None:
            raise ValueError(f"service_config_template not found: {template_id}")
        normalized_resource_id = (resource_id or "").strip() or None
        # 更新按 resource_id 定位（支持改绑模板）
        existing: list[Any] = []
        if normalized_resource_id:
            existing = await self._h.list_records(
                _GRANT,
                {"jiuwenclaw_id": jiuwenclaw_id, "resource_id": normalized_resource_id},
                limit=_CAP,
                offset=0,
            )
        resolved_resource_id = normalized_resource_id or new_uuid4()
        existing_name = str(_g(existing[0], "resource_name") or "").strip() if existing else ""
        resolved_name = (resource_name or "").strip() or existing_name or None
        # 更新为整份覆盖：空描述表示清空，不再回退到旧值
        resolved_desc = strip_optional(resource_desc)
        if not resolved_name:
            raise ValueError("resource_name is required")
        old_template_id = (
            (previous_template_id or "").strip()
            or (str(_g(existing[0], "ref_template_id") or "").strip() if existing else "")
        )

        await self._assert_unique_enabled_priority(
            jiuwenclaw_id=jiuwenclaw_id,
            priority=int(priority),
            enabled=bool(enabled),
            exclude_resource_id=resolved_resource_id if normalized_resource_id else None,
        )

        merged_expr = merge_match_exprs(match_exprs)
        now = utc_now()
        granted_by_norm = strip_optional(granted_by)
        created_at = _g(existing[0], "created_at") if existing else None
        if created_at is None:
            created_at = now
        grant_row = {
            "jiuwenclaw_id": jiuwenclaw_id,
            "resource_id": resolved_resource_id,
            "resource_name": resolved_name,
            "resource_desc": resolved_desc,
            "ref_template_id": template_id,
            "match_expr": merged_expr,
            "priority": int(priority),
            "granted_by": granted_by_norm,
            "expires_at": expires_at,
            "enabled": enabled,
            "data": data,
            "created_at": created_at,
            "updated_at": now,
        }

        # 先 sync Runtime（目标态），成功后再写 Manager / 引用索引
        current = await self._list_instance_rows(jiuwenclaw_id)
        before_resource_ids: set[str] = set()
        for r in current:
            if str(_g(r, "ref_template_id") or "").strip() != template_id:
                continue
            rid = str(_g(r, "resource_id") or "").strip()
            if rid:
                before_resource_ids.add(rid)
        is_new_for_template = resolved_resource_id not in before_resource_ids
        projected = self._project_upsert(current, resolved_resource_id, grant_row)
        try:
            await sync_runtime_config(
                self._h, jiuwenclaw_id, resource_rows=projected
            )
        except Exception as exc:
            raise ValueError(f"failed to sync to runtime: {exc}") from exc

        await self._refresh_agent_clients(jiuwenclaw_id, projected)

        if normalized_resource_id:
            await _delete_where(
                self._h,
                _GRANT,
                {"jiuwenclaw_id": jiuwenclaw_id, "resource_id": normalized_resource_id},
                "id",
            )
        await self._h.create(_GRANT, grant_row)
        await auto_bind_from_match_expr(self._h, jiuwenclaw_id, merged_expr)
        if is_new_for_template:
            await record_service_template_ref_on_runtime(
                self._h, jiuwenclaw_id, template_id
            )
        # 改绑：仅当本实例已无其它 resource 引用旧模板时才 unrecord，
        # 避免 R1/R2 同绑 tpl-old 时改绑 R1 把仍被 R2 使用的旧模板索引清掉。
        if old_template_id and old_template_id != template_id:
            remaining = await self._h.list_records(
                _GRANT,
                {"jiuwenclaw_id": jiuwenclaw_id, "ref_template_id": old_template_id},
                limit=_CAP,
                offset=0,
            )
            still_referenced = any(
                str(_g(r, "resource_id") or "").strip()
                not in {"", resolved_resource_id}
                for r in remaining
            )
            if not still_referenced:
                await unrecord_service_template_ref_on_runtime(
                    self._h, jiuwenclaw_id, old_template_id
                )
        _log.info(
            "[InstanceResource] instance_service_resource.write",
            jiuwenclaw_id=jiuwenclaw_id,
            template_id=template_id,
            previous_template_id=old_template_id or None,
            resource_id=resolved_resource_id,
            n=1,
        )
        return await self.list_grants(template_id, jiuwenclaw_id)

    async def remove_resource(self, jiuwenclaw_id: str, resource_id: str) -> bool:
        rid = str(resource_id).strip()
        if not rid:
            return False
        filters = {"jiuwenclaw_id": jiuwenclaw_id, "resource_id": rid}
        rows = await self._h.list_records(_GRANT, filters, limit=_CAP, offset=0)
        if not rows:
            return False

        current = await self._list_instance_rows(jiuwenclaw_id)
        projected = self._project_without(current, rid)
        ref_template_id = str(_g(rows[0], "ref_template_id") or "").strip()
        try:
            await sync_runtime_config(
                self._h, jiuwenclaw_id, resource_rows=projected
            )
        except Exception as exc:
            raise ValueError(f"failed to sync to runtime: {exc}") from exc

        await self._refresh_agent_clients(jiuwenclaw_id, projected)

        for r in rows:
            await self._h.delete(_GRANT, {"id": _g(r, "id")})
        if ref_template_id:
            siblings = await self._h.list_records(
                _GRANT,
                {"jiuwenclaw_id": jiuwenclaw_id, "ref_template_id": ref_template_id},
                limit=_CAP,
                offset=0,
            )
            still_referenced = any(
                str(_g(r, "resource_id") or "").strip() not in {"", rid}
                for r in siblings
            )
            if not still_referenced:
                await unrecord_service_template_ref_on_runtime(
                    self._h, jiuwenclaw_id, ref_template_id
                )
        _log.info(
            "[InstanceResource] instance_service_resource.remove",
            jiuwenclaw_id=jiuwenclaw_id,
            resource_id=rid,
            rows=len(rows),
        )
        return True

    async def remove_from_instance(
        self, jiuwenclaw_id: str, template_id: str, *, resource_id: str | None = None
    ) -> bool:
        filters: dict[str, Any] = {"jiuwenclaw_id": jiuwenclaw_id, "ref_template_id": template_id}
        if resource_id:
            filters["resource_id"] = resource_id
        rows = await self._h.list_records(_GRANT, filters, limit=_CAP, offset=0)
        if not rows:
            return False

        remove_ids = {
            str(_g(r, "resource_id") or "").strip()
            for r in rows
            if _g(r, "resource_id")
        }
        # 每个 resource 对其 ref_template_id 贡献一条索引；按 (resource, template) 去重后扣减。
        unrecord_pairs = {
            (
                str(_g(r, "resource_id") or "").strip(),
                str(_g(r, "ref_template_id") or "").strip(),
            )
            for r in rows
            if _g(r, "resource_id") and _g(r, "ref_template_id")
        }
        current = await self._list_instance_rows(jiuwenclaw_id)
        projected = [
            row
            for row in current
            if str(_g(row, "resource_id") or "").strip() not in remove_ids
        ]
        try:
            await sync_runtime_config(
                self._h, jiuwenclaw_id, resource_rows=projected
            )
        except Exception as exc:
            raise ValueError(f"failed to sync to runtime: {exc}") from exc

        await self._refresh_agent_clients(jiuwenclaw_id, projected)

        for r in rows:
            await self._h.delete(_GRANT, {"id": _g(r, "id")})
        for _rid, tid in sorted(unrecord_pairs):
            await unrecord_service_template_ref_on_runtime(
                self._h, jiuwenclaw_id, tid
            )
        _log.info(
            "[InstanceResource] instance_service_resource.remove_from_instance",
            jiuwenclaw_id=jiuwenclaw_id,
            template_id=template_id,
            resource_id=resource_id,
            rows=len(rows),
        )
        return True

    async def delete_by_template(self, template_id: str) -> None:
        await _delete_where(self._h, _GRANT, {"ref_template_id": template_id}, "id")

    async def list_instance_resources(
        self,
        jiuwenclaw_id: str,
        *,
        page: int = 1,
        page_size: int = 20,
        search: str | None = None,
        enabled: bool | None = None,
        sort_by: str | None = None,
        sort_order: str | None = None,
    ) -> dict[str, Any]:
        """按 ``instance_service_resource`` 行返回（一 resource_id 一行，对齐表结构）。

        ``template_name`` 仅用于 search / sort，不写入响应体。
        """
        requested_sort = (sort_by or "").strip().lower()
        grant_sort_field = (
            "ref_template_id" if requested_sort == "template_name" else requested_sort
        )
        order_by = resolve_order_by(
            grant_sort_field,
            sort_order,
            allowed_sort_fields=_ALLOWED_GRANT_SORT_FIELDS,
            default_order_by=_DEFAULT_GRANT_ORDER_BY,
        )
        rows = await self._h.list_records(
            _GRANT,
            {"jiuwenclaw_id": jiuwenclaw_id},
            limit=_CAP,
            offset=0,
            order_by=order_by,
        )
        items = [grant_out(r) for r in rows]

        tpl_name_by_id: dict[str, str] = {}
        need_tpl_names = bool((search or "").strip()) or requested_sort == "template_name"
        if need_tpl_names:
            tpl_rows = await self._h.list_records(_SVC_TPL, {}, limit=_CAP, offset=0)
            tpl_name_by_id = {
                str(_g(r, "template_id") or ""): str(_g(r, "template_name") or "")
                for r in tpl_rows
                if _g(r, "template_id")
            }

        if enabled is not None:
            items = [x for x in items if bool(x.get("enabled", True)) is enabled]

        kw = (search or "").strip().lower()
        if kw:
            matched: list[dict[str, Any]] = []
            for x in items:
                tid = str(x.get("ref_template_id") or "")
                parts = [
                    str(x.get("resource_id") or ""),
                    str(x.get("resource_name") or ""),
                    str(x.get("resource_desc") or ""),
                    tid,
                    tpl_name_by_id.get(tid, ""),
                    str(x.get("granted_by") or ""),
                    str(x.get("priority") or ""),
                ]
                if any(kw in s.lower() for s in parts):
                    matched.append(x)
            items = matched

        if requested_sort == "template_name":
            reverse = (sort_order or "asc").strip().lower() == "desc"
            items.sort(
                key=lambda x: (
                    tpl_name_by_id.get(str(x.get("ref_template_id") or ""), "").lower(),
                    str(x.get("resource_id") or ""),
                ),
                reverse=reverse,
            )
        elif requested_sort == "priority" or not requested_sort:
            reverse = (
                (sort_order or "asc").strip().lower() == "desc"
                if requested_sort == "priority"
                else False
            )
            items.sort(
                key=lambda x: (
                    int(x.get("priority") or 0),
                    str(x.get("resource_id") or ""),
                ),
                reverse=reverse,
            )
        elif requested_sort == "resource_name":
            reverse = (sort_order or "asc").strip().lower() == "desc"
            items.sort(
                key=lambda x: (
                    str(x.get("resource_name") or "").lower(),
                    str(x.get("resource_id") or ""),
                ),
                reverse=reverse,
            )

        total = len(items)
        page = max(page, 1)
        page_size = min(max(page_size, 1), 200)
        offset = (page - 1) * page_size
        items = items[offset:offset + page_size]
        return {"items": items, "total": total, "page": page, "page_size": page_size}
