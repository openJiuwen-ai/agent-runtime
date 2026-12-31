"""集群工作台编辑：读写当前用户草稿，不改现有配置表。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.application_config.log_masking_rule import (
    assert_unique_enabled_log_masking_priorities,
)
from manager_server.core.application_config.memory_service import MemoryService
from manager_server.core.config_version.cluster_snapshots import (
    capture_cluster_snapshots,
    empty_admission,
    empty_other_config,
)
from manager_server.core.config_version.cluster_version_service import ClusterConfigVersionService
from manager_server.core.config_version.common import as_dict, as_list, json_safe
from manager_server.core.config_version.template_version_service import resolve_bind_version
from manager_server.core.instance.instance_service import InstanceService
from manager_server.core.instance_access.instance_grant_service import (
    SUBJECT_USER,
    normalize_login_policy,
)
from manager_server.core.template.agent_template import AgentTemplateService
from manager_server.core.template.service_config_template import ServiceConfigTemplateService
from manager_server.infrastructure.errors import AppError, ErrorCodes
from manager_server.infrastructure.match_expr import merge_match_exprs
from manager_server.infrastructure.resource_id import is_valid_resource_id
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, strip_optional, utc_now
from manager_server.models.config_version_models import (
    TEMPLATE_TYPE_AGENT,
    TEMPLATE_TYPE_SERVICE,
)
from manager_server.models.instance_resource_models import (
    INSTANCE_AGENT_RESOURCE_TABLE_DEF,
    INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
)


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return iso_datetime(value)
    return value


def _now() -> str:
    return iso_datetime(utc_now()) or ""


def _is_listed_admin_quota_policy(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    source = str(item.get("source") or "manual").strip().lower()
    if source == "approval":
        return False
    return not str(item.get("source_order_num") or "").strip()


class ClusterDraftOps:
    def __init__(self, handler: DBHandler, cluster_id: str, user_id: str) -> None:
        self._h = handler
        self._cluster_id = cluster_id
        self._user_id = user_id
        self._svc = ClusterConfigVersionService(handler)

    async def working_snapshots(self) -> dict[str, Any]:
        draft = await self._svc.get_draft(self._cluster_id, self._user_id)
        if draft is not None:
            other = as_dict(draft.get("other_config_snapshot")) or empty_other_config()
            if "memory_service" not in other:
                other = dict(other)
                other["memory_service"] = await MemoryService(self._h).snapshot_profiles(
                    self._cluster_id
                )
            return {
                "basic_snapshot": as_dict(draft.get("basic_snapshot")),
                "admission_snapshot": as_dict(draft.get("admission_snapshot")) or empty_admission(),
                "agent_resource_snapshot": as_list(draft.get("agent_resource_snapshot")),
                "runtime_resource_snapshot": as_list(draft.get("runtime_resource_snapshot")),
                "other_config_snapshot": other,
            }
        return await capture_cluster_snapshots(self._h, self._cluster_id)

    async def save_snapshots(self, snapshots: dict[str, Any]) -> dict[str, Any]:
        return await self._svc.save_draft(
            self._cluster_id,
            self._user_id,
            snapshots=snapshots,
        )

    async def mutate(self, mutator) -> dict[str, Any]:
        snapshots = await self.working_snapshots()
        mutator(snapshots)
        await self.save_snapshots(snapshots)
        return snapshots

    async def get_instance(self) -> dict[str, Any]:
        live = await InstanceService(self._h).get(self._cluster_id)
        if live is None:
            raise LookupError("instance not found")
        payload = live.model_dump(mode="json") if hasattr(live, "model_dump") else dict(live)
        basic = as_dict((await self.working_snapshots()).get("basic_snapshot"))
        for key in (
            "cluster_name",
            "description",
            "namespace",
            "space_id",
            "gateway_host",
            "runtime_host",
            "data",
        ):
            if key in basic:
                payload[key] = basic.get(key)
        return payload

    async def patch_instance(self, updates: dict[str, Any]) -> dict[str, Any]:
        def _apply(snapshots: dict[str, Any]) -> None:
            basic = as_dict(snapshots.get("basic_snapshot"))
            for key, value in updates.items():
                if key in {
                    "cluster_name",
                    "description",
                    "namespace",
                    "space_id",
                    "gateway_host",
                    "runtime_host",
                    "data",
                }:
                    basic[key] = value
            snapshots["basic_snapshot"] = basic

        await self.mutate(_apply)
        return await self.get_instance()

    @staticmethod
    def _grant_items(snapshots: dict[str, Any], subject_type: str) -> list[dict[str, Any]]:
        admission = as_dict(snapshots.get("admission_snapshot")) or empty_admission()
        key = "users" if subject_type == SUBJECT_USER else "orgs"
        return [item for item in as_list(admission.get(key)) if isinstance(item, dict)]

    async def list_grants(self, subject_type: str) -> list[dict[str, Any]]:
        return self._grant_items(await self.working_snapshots(), subject_type)

    async def bind_grants(
        self,
        subject_type: str,
        ids: list[str],
        *,
        granted_by: str | None,
        login_policy: str,
        expires_at: datetime | None,
        enabled: bool,
    ) -> dict[str, Any]:
        policy = normalize_login_policy(login_policy)
        added: list[str] = []
        skipped: list[str] = []

        def _apply(snapshots: dict[str, Any]) -> None:
            admission = as_dict(snapshots.get("admission_snapshot")) or empty_admission()
            key = "users" if subject_type == SUBJECT_USER else "orgs"
            items = [item for item in as_list(admission.get(key)) if isinstance(item, dict)]
            existing = {str(item.get("subject_id") or "") for item in items}
            now = _now()
            for raw in ids:
                sid = str(raw or "").strip()
                if not sid:
                    continue
                if sid in existing:
                    skipped.append(sid)
                    continue
                items.append(
                    {
                        "cluster_id": self._cluster_id,
                        "subject_type": subject_type,
                        "subject_id": sid,
                        "granted_by": granted_by,
                        "login_policy": policy,
                        "expires_at": _iso(expires_at),
                        "enabled": bool(enabled),
                        "created_at": now,
                        "updated_at": now,
                    }
                )
                existing.add(sid)
                added.append(sid)
            admission[key] = items
            snapshots["admission_snapshot"] = admission

        await self.mutate(_apply)
        return {"added": added, "skipped": skipped}

    async def update_grant(
        self,
        subject_type: str,
        subject_id: str,
        *,
        enabled: bool | None,
        login_policy: str | None,
        expires_at: datetime | None,
        clear_expires_at: bool,
        granted_by: str | None,
    ) -> dict[str, Any] | None:
        found: dict[str, Any] | None = None

        def _apply(snapshots: dict[str, Any]) -> None:
            nonlocal found
            admission = as_dict(snapshots.get("admission_snapshot")) or empty_admission()
            key = "users" if subject_type == SUBJECT_USER else "orgs"
            items = [item for item in as_list(admission.get(key)) if isinstance(item, dict)]
            for item in items:
                if str(item.get("subject_id") or "") != subject_id:
                    continue
                if enabled is not None:
                    item["enabled"] = bool(enabled)
                if login_policy is not None:
                    item["login_policy"] = normalize_login_policy(login_policy)
                if clear_expires_at:
                    item["expires_at"] = None
                elif expires_at is not None:
                    item["expires_at"] = _iso(expires_at)
                if granted_by:
                    item["granted_by"] = granted_by
                item["updated_at"] = _now()
                found = dict(item)
                break
            admission[key] = items
            snapshots["admission_snapshot"] = admission

        await self.mutate(_apply)
        return found

    async def unbind_grants(self, subject_type: str, ids: list[str]) -> dict[str, Any]:
        wanted = {str(item or "").strip() for item in ids if str(item or "").strip()}
        removed: list[str] = []

        def _apply(snapshots: dict[str, Any]) -> None:
            admission = as_dict(snapshots.get("admission_snapshot")) or empty_admission()
            key = "users" if subject_type == SUBJECT_USER else "orgs"
            kept = []
            for item in as_list(admission.get(key)):
                if not isinstance(item, dict):
                    continue
                sid = str(item.get("subject_id") or "")
                if sid in wanted:
                    removed.append(sid)
                    continue
                kept.append(item)
            admission[key] = kept
            snapshots["admission_snapshot"] = admission

        await self.mutate(_apply)
        return {"removed": removed}

    @staticmethod
    def _resource_key(runtime: bool) -> str:
        return "runtime_resource_snapshot" if runtime else "agent_resource_snapshot"

    @staticmethod
    def _filter_resources(
        items: list[dict[str, Any]],
        *,
        page: int,
        page_size: int,
        search: str | None,
        enabled: bool | None,
        sort_by: str | None,
        sort_order: str | None,
    ) -> dict[str, Any]:
        rows = [dict(item) for item in items if isinstance(item, dict)]
        if enabled is not None:
            rows = [item for item in rows if bool(item.get("enabled", True)) is enabled]
        kw = (search or "").strip().lower()
        if kw:
            matched: list[dict[str, Any]] = []
            search_fields = (
                "resource_id",
                "resource_name",
                "resource_desc",
                "ref_template_id",
                "granted_by",
            )
            for item in rows:
                if any(kw in str(item.get(field) or "").lower() for field in search_fields):
                    matched.append(item)
            rows = matched
        field = (sort_by or "").strip()
        if field:
            reverse = (sort_order or "asc").strip().lower() == "desc"
            rows.sort(key=lambda item: str(item.get(field) or "").lower(), reverse=reverse)
        total = len(rows)
        page = max(page, 1)
        page_size = min(max(page_size, 1), 200)
        offset = (page - 1) * page_size
        return {
            "items": rows[offset:offset + page_size],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def list_resources(self, runtime: bool, **kwargs: Any) -> dict[str, Any]:
        snapshots = await self.working_snapshots()
        items = [
            item
            for item in as_list(snapshots.get(self._resource_key(runtime)))
            if isinstance(item, dict)
        ]
        return self._filter_resources(items, **kwargs)

    async def _assert_resource_id_free(self, runtime: bool, resource_id: str) -> None:
        table = (
            INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name
            if runtime
            else INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name
        )
        existing = await self._h.list_records(table, {"resource_id": resource_id}, limit=1, offset=0)
        if existing:
            raise AppError(
                ErrorCodes.RESOURCE_ID_ALREADY_EXISTS,
                status_code=409,
                resource_id=resource_id,
            )
        snapshots = await self.working_snapshots()
        for item in as_list(snapshots.get(self._resource_key(runtime))):
            if isinstance(item, dict) and str(item.get("resource_id") or "") == resource_id:
                raise AppError(
                    ErrorCodes.RESOURCE_ID_ALREADY_EXISTS,
                    status_code=409,
                    resource_id=resource_id,
                )

    async def write_resource(
        self,
        runtime: bool,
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
        ref_version: str | None = None,
        update: bool = False,
    ) -> list[dict[str, Any]]:
        if not match_exprs:
            raise ValueError("match_exprs must not be empty")
        if runtime:
            if await ServiceConfigTemplateService(self._h).get(template_id) is None:
                raise ValueError(f"service_config_template not found: {template_id}")
        elif not await AgentTemplateService(self._h).exists(template_id):
            raise ValueError(f"agent_template not found: {template_id}")

        rid = (resource_id or "").strip() or None
        if rid and not update:
            if not is_valid_resource_id(rid):
                raise AppError(ErrorCodes.RESOURCE_ID_INVALID, status_code=400, resource_id=rid)
            await self._assert_resource_id_free(runtime, rid)
        if update and not rid:
            raise ValueError("resource_id is required")

        snapshots = await self.working_snapshots()
        key = self._resource_key(runtime)
        items = [dict(item) for item in as_list(snapshots.get(key)) if isinstance(item, dict)]
        existing = next((item for item in items if str(item.get("resource_id") or "") == (rid or "")), None)
        if update and existing is None:
            raise LookupError(f"instance resource not found: {rid}")
        resolved_id = rid or new_uuid4()
        old_template_id = str((existing or {}).get("ref_template_id") or "").strip()
        keep_existing = bool(existing and old_template_id == template_id)
        fallback_version = None
        if keep_existing:
            fallback_version = str((existing or {}).get("ref_version") or "").strip() or None
        resolved_version = await resolve_bind_version(
            self._h,
            TEMPLATE_TYPE_SERVICE if runtime else TEMPLATE_TYPE_AGENT,
            template_id,
            ref_version,
            fallback_existing=fallback_version,
            keep_existing=keep_existing,
        )
        if runtime and enabled:
            for item in items:
                if str(item.get("resource_id") or "") == resolved_id:
                    continue
                if bool(item.get("enabled", True)) and int(item.get("priority") or 0) == int(priority):
                    raise ValueError("priority already used by an enabled policy in this cluster")
        now = _now()
        row = {
            "cluster_id": self._cluster_id,
            "resource_id": resolved_id,
            "resource_name": (resource_name or "").strip()
            or str((existing or {}).get("resource_name") or "").strip()
            or resolved_id,
            "resource_desc": strip_optional(resource_desc),
            "ref_template_id": template_id,
            "ref_version": resolved_version,
            "match_expr": merge_match_exprs(match_exprs),
            "granted_by": strip_optional(granted_by),
            "expires_at": _iso(expires_at),
            "enabled": bool(enabled),
            "data": data,
            "created_at": (existing or {}).get("created_at") or now,
            "updated_at": now,
        }
        if runtime:
            row["priority"] = int(priority)
            if not str(row["resource_name"] or "").strip():
                raise ValueError("resource_name is required")
        items = [item for item in items if str(item.get("resource_id") or "") != resolved_id]
        items.append(row)
        snapshots[key] = items
        await self.save_snapshots(snapshots)
        return [item for item in items if str(item.get("ref_template_id") or "") == template_id]

    async def remove_resource(self, runtime: bool, resource_id: str) -> bool:
        rid = str(resource_id or "").strip()
        if not rid:
            return False
        snapshots = await self.working_snapshots()
        key = self._resource_key(runtime)
        items = [item for item in as_list(snapshots.get(key)) if isinstance(item, dict)]
        kept = [item for item in items if str(item.get("resource_id") or "") != rid]
        if len(kept) == len(items):
            return False
        snapshots[key] = kept
        await self.save_snapshots(snapshots)
        return True

    async def other(self) -> dict[str, Any]:
        return as_dict((await self.working_snapshots()).get("other_config_snapshot")) or empty_other_config()

    async def memory_service_profiles(self) -> list[Any]:
        return as_list((await self.other()).get("memory_service"))

    async def save_memory_service_profiles(self, profiles: list[Any]) -> list[Any]:
        return await self.set_other_key("memory_service", profiles)

    async def set_other_key(self, key: str, value: Any) -> Any:
        snapshots = await self.working_snapshots()
        other = as_dict(snapshots.get("other_config_snapshot")) or empty_other_config()
        other[key] = json_safe(value)
        snapshots["other_config_snapshot"] = other
        await self.save_snapshots(snapshots)
        return other[key]

    async def list_log_masking(self, *, enabled: bool | None = None, search: str | None = None) -> dict[str, Any]:
        items = [
            item
            for item in as_list((await self.other()).get("log_masking_rules"))
            if isinstance(item, dict)
        ]
        if enabled is not None:
            items = [item for item in items if bool(item.get("enabled", True)) is enabled]
        kw = (search or "").strip().lower()
        if kw:
            items = [
                item
                for item in items
                if any(kw in str(item.get(field) or "").lower() for field in ("rule_id", "rule_name", "pattern"))
            ]
        return {"items": items}

    async def get_log_masking(self, rule_id: str) -> dict[str, Any] | None:
        for item in as_list((await self.other()).get("log_masking_rules")):
            if isinstance(item, dict) and str(item.get("rule_id") or "") == rule_id:
                return item
        return None

    async def upsert_log_masking(self, payload: dict[str, Any], *, create: bool) -> dict[str, Any]:
        other = await self.other()
        items = [dict(item) for item in as_list(other.get("log_masking_rules")) if isinstance(item, dict)]
        rule_id = str(payload.get("rule_id") or new_uuid4())
        now = _now()
        existing = next((item for item in items if str(item.get("rule_id") or "") == rule_id), None)
        if not create and existing is None:
            raise LookupError("log masking rule not found")
        row = dict(existing or {})
        row.update(payload)
        row["rule_id"] = rule_id
        row["cluster_id"] = self._cluster_id
        row["created_at"] = row.get("created_at") or now
        row["updated_at"] = now
        items = [item for item in items if str(item.get("rule_id") or "") != rule_id]
        items.append(row)
        assert_unique_enabled_log_masking_priorities(items)
        await self.set_other_key("log_masking_rules", items)
        return row

    async def delete_log_masking(self, rule_id: str) -> None:
        other = await self.other()
        items = [
            item
            for item in as_list(other.get("log_masking_rules"))
            if isinstance(item, dict) and str(item.get("rule_id") or "") != rule_id
        ]
        await self.set_other_key("log_masking_rules", items)

    async def list_workspace_quota(self, query: Any) -> dict[str, Any]:
        items = [
            item
            for item in as_list((await self.other()).get("workspace_quota_policies"))
            if _is_listed_admin_quota_policy(item)
        ]
        if getattr(query, "enabled", None) is not None:
            items = [item for item in items if bool(item.get("enabled", True)) is query.enabled]
        page = max(int(getattr(query, "page", 1) or 1), 1)
        page_size = min(max(int(getattr(query, "page_size", 20) or 20), 1), 200)
        total = len(items)
        offset = (page - 1) * page_size
        return {"items": items[offset:offset + page_size], "total": total, "page": page, "page_size": page_size}

    async def upsert_workspace_quota(self, payload: dict[str, Any], *, policy_id: str | None = None) -> dict[str, Any]:
        other = await self.other()
        items = [
            dict(item)
            for item in as_list(other.get("workspace_quota_policies"))
            if isinstance(item, dict)
        ]
        pid = (policy_id or payload.get("policy_id") or new_uuid4()).strip()
        existing = next((item for item in items if str(item.get("policy_id") or "") == pid), None)
        if policy_id and existing is None:
            raise LookupError("workspace quota policy not found")
        row = dict(existing or {})
        row.update({key: value for key, value in payload.items() if value is not None or key in payload})
        row["policy_id"] = pid
        row["cluster_id"] = self._cluster_id
        row["enabled"] = bool(row.get("enabled", True))
        row["updated_at"] = _now()
        row["created_at"] = row.get("created_at") or row["updated_at"]
        items = [item for item in items if str(item.get("policy_id") or "") != pid]
        items.append(row)
        await self.set_other_key("workspace_quota_policies", items)
        return row

    async def delete_workspace_quota(self, policy_id: str) -> None:
        other = await self.other()
        items = [
            item
            for item in as_list(other.get("workspace_quota_policies"))
            if isinstance(item, dict) and str(item.get("policy_id") or "") != policy_id
        ]
        await self.set_other_key("workspace_quota_policies", items)

    async def list_named_policies(self, key: str) -> dict[str, Any]:
        items = [item for item in as_list((await self.other()).get(key)) if isinstance(item, dict)]
        return {"items": items, "total": len(items)}

    async def upsert_named_policy(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        other = await self.other()
        items = [dict(item) for item in as_list(other.get(key)) if isinstance(item, dict)]
        pid = str(payload.get("policy_id") or new_uuid4())
        existing = next((item for item in items if str(item.get("policy_id") or "") == pid), None)
        row = dict(existing or {})
        row.update(payload)
        row["policy_id"] = pid
        row["cluster_id"] = self._cluster_id
        row["updated_at"] = _now()
        items = [item for item in items if str(item.get("policy_id") or "") != pid]
        items.append(row)
        await self.set_other_key(key, items)
        return row

    async def delete_named_policy(self, key: str, policy_id: str) -> None:
        other = await self.other()
        items = [
            item
            for item in as_list(other.get(key))
            if isinstance(item, dict) and str(item.get("policy_id") or "") != policy_id
        ]
        if len(items) == len(as_list(other.get(key))):
            raise ValueError("policy not found")
        await self.set_other_key(key, items)


def draft_ops(handler: DBHandler, cluster_id: str, user_id: str) -> ClusterDraftOps:
    return ClusterDraftOps(handler, cluster_id, user_id)
