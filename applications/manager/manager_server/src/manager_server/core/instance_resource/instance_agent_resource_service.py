"""实例 Agent 授权 instance_agent_resource 业务逻辑（授权即实例化）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.agent_template import AgentTemplateService
from manager_server.core.template.push_agent_template_to_gateway import (
    build_agent_resource_gateway_payload,
    delete_agent_resource_from_gateway,
    sync_agent_resource_to_gateway,
    unload_agent_template_if_unreferenced,
)
from manager_server.infrastructure.common import resolve_order_by
from manager_server.infrastructure.errors import AppError, ErrorCodes
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.match_expr import merge_match_exprs
from manager_server.infrastructure.resource_id import is_valid_resource_id
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, strip_optional, utc_now
from manager_server.core.instance_access import auto_bind_from_match_expr
from manager_server.models.instance_resource_models import INSTANCE_AGENT_RESOURCE_TABLE_DEF
from manager_server.models.template_models import AGENT_TEMPLATE_TABLE_DEF

_log = get_logger(__name__)
_GRANT = INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name
_AGENT_TPL = AGENT_TEMPLATE_TABLE_DEF.table_name
_CAP = 100_000
_ALLOWED_GRANT_SORT_FIELDS = frozenset(
    {
        "resource_id",
        "resource_name",
        "granted_by",
        "expires_at",
        "enabled",
        "updated_at",
        "ref_template_id",
    }
)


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
        "granted_by": _g(row, "granted_by"),
        "expires_at": iso_datetime(_g(row, "expires_at")),
        "enabled": bool(_g(row, "enabled", True)),
        "data": _g(row, "data"),
        "created_at": iso_datetime(_g(row, "created_at")),
        "updated_at": iso_datetime(_g(row, "updated_at")),
    }


def grant_expired(expires_at: Any) -> bool:
    if expires_at is None:
        return False
    if isinstance(expires_at, str):
        try:
            expires_at = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            return False
    if not isinstance(expires_at, datetime):
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= utc_now()


class InstanceAgentResourceService:
    """实例 Agent 授权（instance_agent_resource）。"""

    def __init__(self, handler: DBHandler) -> None:
        self._h = handler
        self._tpl = AgentTemplateService(handler)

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
            raise LookupError(f"instance agent resource not found: {rid}")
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
            granted_by=granted_by,
            enabled=enabled,
            expires_at=expires_at,
            data=data,
        )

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
        granted_by: str | None = None,
        enabled: bool = True,
        expires_at: datetime | None = None,
        data: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if not await self._tpl.exists(template_id):
            raise ValueError(f"agent_template not found: {template_id}")
        normalized_resource_id = (resource_id or "").strip() or None
        before_template_refs = await self._h.list_records(
            _GRANT,
            {"jiuwenclaw_id": jiuwenclaw_id, "ref_template_id": template_id},
            limit=_CAP,
            offset=0,
        )
        before_resource_ids = {
            str(_g(r, "resource_id") or "").strip()
            for r in before_template_refs
            if _g(r, "resource_id")
        }
        was_first_for_template = len(before_resource_ids) == 0
        # 更新按 resource_id 定位（支持改绑模板）；创建无 existing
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
        old_template_id = (
            (previous_template_id or "").strip()
            or (str(_g(existing[0], "ref_template_id") or "").strip() if existing else "")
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
            "granted_by": granted_by_norm,
            "expires_at": expires_at,
            "enabled": enabled,
            "data": data,
            "created_at": created_at,
            "updated_at": now,
        }

        # 先推 Gateway，成功后再写 Manager，避免 Manager 有数据而 Gateway 缺失
        await sync_agent_resource_to_gateway(
            self._h,
            jiuwenclaw_id,
            resolved_resource_id,
            template_id,
            was_first_for_template=was_first_for_template,
            resource_payload=build_agent_resource_gateway_payload(
                resource_id=resolved_resource_id,
                ref_template_id=template_id,
                resource_name=resolved_name,
                resource_desc=resolved_desc,
                match_expr=merged_expr,
                granted_by=granted_by_norm,
                enabled=enabled,
                expires_at=iso_datetime(expires_at),
                data=data,
            ),
        )

        if normalized_resource_id:
            await _delete_where(
                self._h,
                _GRANT,
                {"jiuwenclaw_id": jiuwenclaw_id, "resource_id": normalized_resource_id},
                "id",
            )
        await self._h.create(_GRANT, grant_row)
        await auto_bind_from_match_expr(self._h, jiuwenclaw_id, merged_expr)
        # 改绑：旧模板若已无引用，从 Gateway 卸载（不删当前 resource）。
        # Manager 已落库：卸载失败只告警，避免接口 500 导致前端重试却再也清不掉旧模板。
        if old_template_id and old_template_id != template_id:
            try:
                await unload_agent_template_if_unreferenced(
                    self._h, jiuwenclaw_id, old_template_id
                )
            except Exception as exc:  # noqa: BLE001
                _log.warning(
                    "[InstanceResource] unload old agent template failed after rebind "
                    "jiuwenclaw_id=%s resource_id=%s old_template_id=%s: %s",
                    jiuwenclaw_id,
                    resolved_resource_id,
                    old_template_id,
                    exc,
                )
        _log.info(
            "[InstanceResource] instance_agent_resource.write",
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
        ref_template_id = str(_g(rows[0], "ref_template_id") or "")
        remaining_after = 0
        if ref_template_id:
            sibling_rows = await self._h.list_records(
                _GRANT,
                {"jiuwenclaw_id": jiuwenclaw_id, "ref_template_id": ref_template_id},
                limit=_CAP,
                offset=0,
            )
            remaining_ids = {
                str(_g(r, "resource_id") or "").strip()
                for r in sibling_rows
                if _g(r, "resource_id")
            }
            remaining_ids.discard(rid)
            remaining_after = len(remaining_ids)

        await delete_agent_resource_from_gateway(
            self._h,
            jiuwenclaw_id,
            rid,
            ref_template_id=ref_template_id,
            remaining_resources_after=remaining_after,
        )
        for r in rows:
            await self._h.delete(_GRANT, {"id": _g(r, "id")})
        _log.info(
            "[InstanceResource] instance_agent_resource.remove",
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
        grouped: dict[str, str] = {}
        for r in rows:
            rid = str(_g(r, "resource_id") or "").strip()
            if rid:
                grouped[rid] = str(_g(r, "ref_template_id") or "")

        # 按模板统计删除前的 resource 集合，推 Gateway 时传入删除后剩余数
        all_for_template = await self._h.list_records(
            _GRANT,
            {"jiuwenclaw_id": jiuwenclaw_id, "ref_template_id": template_id},
            limit=_CAP,
            offset=0,
        )
        all_ids = {
            str(_g(r, "resource_id") or "").strip()
            for r in all_for_template
            if _g(r, "resource_id")
        }
        for rid, ref_template_id in grouped.items():
            remaining_ids = set(all_ids)
            remaining_ids.discard(rid)
            await delete_agent_resource_from_gateway(
                self._h,
                jiuwenclaw_id,
                rid,
                ref_template_id=ref_template_id,
                remaining_resources_after=len(remaining_ids),
            )
            all_ids.discard(rid)

        for r in rows:
            await self._h.delete(_GRANT, {"id": _g(r, "id")})
        _log.info(
            "[InstanceResource] instance_agent_resource.remove_from_instance",
            jiuwenclaw_id=jiuwenclaw_id,
            template_id=template_id,
            resource_id=resource_id,
            rows=len(rows),
        )
        return len(rows) > 0

    async def delete_by_template(self, template_id: str) -> None:
        await _delete_where(self._h, _GRANT, {"ref_template_id": template_id}, "id")

    async def list_instance_agent_resources(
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
        """按 ``instance_agent_resource`` 行返回（一 resource_id 一行，对齐表结构）。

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
        )
        rows = await self._h.list_records(
            _GRANT,
            {"jiuwenclaw_id": jiuwenclaw_id},
            limit=_CAP,
            offset=0,
            order_by=order_by,
        )
        items = [grant_out(r) for r in rows]

        # template_id → template_name（仅搜索/排序用）
        tpl_name_by_id: dict[str, str] = {}
        need_tpl_names = bool((search or "").strip()) or requested_sort == "template_name"
        if need_tpl_names:
            tpl_rows = await self._h.list_records(
                _AGENT_TPL, {}, limit=_CAP, offset=0
            )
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
                ]
                if any(kw in s.lower() for s in parts):
                    matched.append(x)
            items = matched

        if requested_sort == "template_name":
            reverse = (sort_order or "asc").strip().lower() == "desc"
            items.sort(
                key=lambda x: tpl_name_by_id.get(
                    str(x.get("ref_template_id") or ""), ""
                ).lower(),
                reverse=reverse,
            )
        elif requested_sort == "resource_name":
            reverse = (sort_order or "asc").strip().lower() == "desc"
            items.sort(
                key=lambda x: str(x.get("resource_name") or "").lower(),
                reverse=reverse,
            )

        total = len(items)
        page = max(page, 1)
        page_size = min(max(page_size, 1), 200)
        offset = (page - 1) * page_size
        items = items[offset:offset + page_size]
        return {"items": items, "total": total, "page": page, "page_size": page_size}
