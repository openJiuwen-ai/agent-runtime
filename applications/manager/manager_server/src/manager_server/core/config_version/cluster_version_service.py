"""集群配置草稿、发布、历史、删除与下发。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.application_config.log_masking_rule import (
    assert_unique_enabled_log_masking_priorities,
)
from manager_server.core.application_config.memory_service import MemoryService
from manager_server.core.config_version.cluster_snapshots import (
    apply_cluster_snapshots,
    capture_cluster_snapshots,
    empty_admission,
    empty_other_config,
)
from manager_server.core.config_version.common import (
    LIST_CAP,
    as_dict,
    as_list,
    canonical_hash,
    check_publish_version,
    is_secret_field,
    json_safe,
    max_config_version,
    next_config_version,
    row_get,
    sort_versions_desc,
)
from manager_server.core.config_version.template_version_service import TemplateVersionService
from manager_server.core.instance.instance_data_lifecycle import (
    sync_data_to_gateway,
)
from manager_server.core.instance_resource.runtime_config_sync import sync_runtime_config
from manager_server.core.template.push_template_to_gateway import (
    AGENT_TEMPLATES_KIND,
    _create_template_on_gateway,
)
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.utils import iso_datetime, utc_now
from manager_server.models.instance_resource_models import (
    INSTANCE_AGENT_RESOURCE_TABLE_DEF,
    INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
)
from manager_server.models.config_version_models import (
    CLUSTER_CONFIG_DRAFT_TABLE_DEF,
    CLUSTER_CONFIG_VERSION_TABLE_DEF,
    SNAPSHOT_VERSION_DEFAULT,
    TEMPLATE_TYPE_AGENT,
    TEMPLATE_TYPE_SERVICE,
)

_log = get_logger(__name__)
_VERSION_TABLE = CLUSTER_CONFIG_VERSION_TABLE_DEF.table_name
_DRAFT_TABLE = CLUSTER_CONFIG_DRAFT_TABLE_DEF.table_name
_SNAPSHOT_KEYS = (
    "basic_snapshot",
    "admission_snapshot",
    "agent_resource_snapshot",
    "runtime_resource_snapshot",
    "other_config_snapshot",
)


def version_out(row: Any, *, include_snapshot: bool = True) -> dict[str, Any]:
    payload = {
        "cluster_id": row_get(row, "cluster_id"),
        "version": row_get(row, "version"),
        "description": row_get(row, "description"),
        "snapshot_version": row_get(row, "snapshot_version"),
        "snapshot_hash": row_get(row, "snapshot_hash"),
        "is_effective": bool(row_get(row, "is_effective", False)),
        "effective_at": iso_datetime(row_get(row, "effective_at")),
        "effective_by": row_get(row, "effective_by"),
        "data": row_get(row, "data"),
        "created_at": iso_datetime(row_get(row, "created_at")),
        "created_by": row_get(row, "created_by"),
        "updated_at": iso_datetime(row_get(row, "updated_at")),
        "updated_by": row_get(row, "updated_by"),
    }
    if include_snapshot:
        for key in _SNAPSHOT_KEYS:
            payload[key] = row_get(row, key)
    return payload


def draft_out(row: Any) -> dict[str, Any]:
    payload = {
        "cluster_id": row_get(row, "cluster_id"),
        "user_id": row_get(row, "user_id"),
        "base_version": row_get(row, "base_version"),
        "snapshot_version": row_get(row, "snapshot_version"),
        "data": row_get(row, "data"),
        "created_at": iso_datetime(row_get(row, "created_at")),
        "created_by": row_get(row, "created_by"),
        "updated_at": iso_datetime(row_get(row, "updated_at")),
        "updated_by": row_get(row, "updated_by"),
    }
    for key in _SNAPSHOT_KEYS:
        payload[key] = row_get(row, key)
    return payload


def _normalize_snapshots(raw: dict[str, Any] | None, fallback: dict[str, Any]) -> dict[str, Any]:
    source = raw if isinstance(raw, dict) else {}
    out = dict(fallback)
    for key in _SNAPSHOT_KEYS:
        if key in source and source.get(key) is not None:
            out[key] = json_safe(source.get(key))
    if not isinstance(out.get("admission_snapshot"), dict):
        out["admission_snapshot"] = empty_admission()
    if not isinstance(out.get("agent_resource_snapshot"), list):
        out["agent_resource_snapshot"] = []
    if not isinstance(out.get("runtime_resource_snapshot"), list):
        out["runtime_resource_snapshot"] = []
    if not isinstance(out.get("other_config_snapshot"), dict):
        out["other_config_snapshot"] = empty_other_config()
    else:
        other = dict(out["other_config_snapshot"])
        fallback_other = as_dict(fallback.get("other_config_snapshot")) or {}
        if "memory_service" not in other and "memory_service" in fallback_other:
            other["memory_service"] = fallback_other.get("memory_service")
            out["other_config_snapshot"] = other
    if not isinstance(out.get("basic_snapshot"), dict):
        out["basic_snapshot"] = {}
    return out


class ClusterConfigVersionService:
    def __init__(self, handler: DBHandler) -> None:
        self._h = handler

    async def list_versions(self, cluster_id: str) -> list[dict[str, Any]]:
        rows = await self._h.list_records(
            _VERSION_TABLE, {"cluster_id": cluster_id}, limit=LIST_CAP, offset=0
        )
        return sort_versions_desc(
            [version_out(row, include_snapshot=False) for row in rows]
        )

    async def get_version(self, cluster_id: str, version: str) -> dict[str, Any] | None:
        row = await self._h.get(_VERSION_TABLE, {"cluster_id": cluster_id, "version": version})
        return version_out(row) if row is not None else None

    async def get_draft(self, cluster_id: str, user_id: str) -> dict[str, Any] | None:
        row = await self._h.get(
            _DRAFT_TABLE, {"cluster_id": cluster_id, "user_id": user_id}
        )
        return draft_out(row) if row is not None else None

    async def head(self, cluster_id: str, user_id: str) -> dict[str, Any]:
        versions = await self.list_versions(cluster_id)
        draft = await self.get_draft(cluster_id, user_id)
        effective = next((item["version"] for item in versions if item.get("is_effective")), None)
        return {
            "cluster_id": cluster_id,
            "latest_version": max_config_version(versions),
            "next_version": next_config_version(versions),
            "effective_version": effective,
            "draft": draft,
            "versions": versions,
        }

    async def save_draft(
        self,
        cluster_id: str,
        user_id: str,
        *,
        snapshots: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        versions = await self.list_versions(cluster_id)
        latest = max_config_version(versions)
        now = utc_now()
        existing = await self._h.get(
            _DRAFT_TABLE, {"cluster_id": cluster_id, "user_id": user_id}
        )
        if existing is not None:
            fallback = {
                "basic_snapshot": row_get(existing, "basic_snapshot"),
                "admission_snapshot": row_get(existing, "admission_snapshot"),
                "agent_resource_snapshot": row_get(existing, "agent_resource_snapshot"),
                "runtime_resource_snapshot": row_get(existing, "runtime_resource_snapshot"),
                "other_config_snapshot": row_get(existing, "other_config_snapshot"),
            }
        else:
            fallback = await capture_cluster_snapshots(self._h, cluster_id)
        merged = _normalize_snapshots(snapshots, fallback)
        payload = {
            "basic_snapshot": merged["basic_snapshot"],
            "admission_snapshot": merged["admission_snapshot"],
            "agent_resource_snapshot": merged["agent_resource_snapshot"],
            "runtime_resource_snapshot": merged["runtime_resource_snapshot"],
            "other_config_snapshot": merged["other_config_snapshot"],
            "snapshot_version": SNAPSHOT_VERSION_DEFAULT,
            "data": data,
            "updated_at": now,
            "updated_by": user_id,
        }
        if existing is None:
            payload.update(
                {
                    "cluster_id": cluster_id,
                    "user_id": user_id,
                    "base_version": latest,
                    "created_at": now,
                    "created_by": user_id,
                }
            )
            await self._h.create(_DRAFT_TABLE, payload)
        else:
            if data is None:
                payload["data"] = row_get(existing, "data")
            await self._h.update(_DRAFT_TABLE, {"id": row_get(existing, "id")}, payload)
        saved = await self.get_draft(cluster_id, user_id)
        if saved is None:
            raise RuntimeError("cluster draft missing after save")
        return saved

    async def delete_draft(self, cluster_id: str, user_id: str) -> bool:
        existing = await self._h.get(
            _DRAFT_TABLE, {"cluster_id": cluster_id, "user_id": user_id}
        )
        if existing is None:
            return False
        return bool(await self._h.delete(_DRAFT_TABLE, {"id": row_get(existing, "id")}))

    async def publish(
        self,
        cluster_id: str,
        user_id: str,
        *,
        version: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        existing_versions = await self.list_versions(cluster_id)
        resolved = check_publish_version(
            version or next_config_version(existing_versions), existing_versions
        )
        draft = await self.get_draft(cluster_id, user_id)
        if draft is None:
            raise ValueError("draft is required to publish")
        snapshots = {key: draft.get(key) for key in _SNAPSHOT_KEYS}
        other = as_dict(snapshots.get("other_config_snapshot")) or empty_other_config()
        if "memory_service" not in other:
            other = dict(other)
            other["memory_service"] = await MemoryService(self._h).snapshot_profiles(cluster_id)
            snapshots["other_config_snapshot"] = other
        assert_unique_enabled_log_masking_priorities(
            as_list(other.get("log_masking_rules"))
        )
        now = utc_now()
        await self._h.create(
            _VERSION_TABLE,
            {
                "cluster_id": cluster_id,
                "version": resolved,
                "description": (description or "").strip() or None,
                "basic_snapshot": snapshots["basic_snapshot"],
                "admission_snapshot": snapshots["admission_snapshot"],
                "agent_resource_snapshot": snapshots["agent_resource_snapshot"],
                "runtime_resource_snapshot": snapshots["runtime_resource_snapshot"],
                "other_config_snapshot": snapshots["other_config_snapshot"],
                "snapshot_version": SNAPSHOT_VERSION_DEFAULT,
                "snapshot_hash": canonical_hash(
                    snapshots["basic_snapshot"],
                    snapshots["admission_snapshot"],
                    snapshots["agent_resource_snapshot"],
                    snapshots["runtime_resource_snapshot"],
                    snapshots["other_config_snapshot"],
                ),
                "is_effective": False,
                "created_at": now,
                "created_by": user_id,
                "updated_at": now,
                "updated_by": user_id,
            },
        )
        await self.delete_draft(cluster_id, user_id)
        created = await self.get_version(cluster_id, resolved)
        if created is None:
            raise RuntimeError("cluster version missing after publish")
        return created

    async def delete_version(self, cluster_id: str, version: str) -> None:
        row = await self._h.get(_VERSION_TABLE, {"cluster_id": cluster_id, "version": version})
        if row is None:
            raise LookupError(f"cluster version not found: {cluster_id}@{version}")
        if bool(row_get(row, "is_effective", False)):
            raise ValueError("effective cluster version cannot be deleted")
        await self._h.delete(_VERSION_TABLE, {"id": row_get(row, "id")})

    async def deploy(self, cluster_id: str, version: str, user_id: str) -> dict[str, Any]:
        row = await self._h.get(_VERSION_TABLE, {"cluster_id": cluster_id, "version": version})
        if row is None:
            raise LookupError(f"cluster version not found: {cluster_id}@{version}")
        previous = await capture_cluster_snapshots(self._h, cluster_id)
        snapshots = {key: row_get(row, key) for key in _SNAPSHOT_KEYS}
        try:
            await apply_cluster_snapshots(
                self._h, cluster_id, snapshots, actor_id=user_id
            )
            await self._publish_memory_service(cluster_id, snapshots, user_id)
            await sync_data_to_gateway(self._h, cluster_id)
            await self._overlay_pinned_templates(cluster_id)
            await self._sync_runtime_with_pins(cluster_id)
        except Exception:
            _log.warning(
                "[ConfigVersion] deploy failed cluster_id=%s version=%s; restoring live tables",
                cluster_id,
                version,
                exc_info=True,
            )
            try:
                await apply_cluster_snapshots(
                    self._h, cluster_id, previous, actor_id=user_id
                )
                await self._publish_memory_service(cluster_id, previous, user_id)
                await sync_data_to_gateway(self._h, cluster_id)
                await self._overlay_pinned_templates(cluster_id)
                await self._sync_runtime_with_pins(cluster_id)
            except Exception as restore_exc:  # noqa: BLE001
                _log.exception(
                    "[ConfigVersion] restore after failed deploy failed cluster_id=%s: %s",
                    cluster_id,
                    restore_exc,
                )
            raise

        now = utc_now()
        rows = await self._h.list_records(
            _VERSION_TABLE, {"cluster_id": cluster_id}, limit=LIST_CAP, offset=0
        )
        for item in rows:
            item_version = str(row_get(item, "version") or "")
            is_target = item_version == version
            await self._h.update(
                _VERSION_TABLE,
                {"id": row_get(item, "id")},
                {
                    "is_effective": is_target,
                    "effective_at": now if is_target else None,
                    "effective_by": user_id if is_target else None,
                    "updated_at": now,
                    "updated_by": user_id,
                },
            )
        deployed = await self.get_version(cluster_id, version)
        if deployed is None:
            raise RuntimeError("cluster version missing after deploy")
        return deployed

    async def _publish_memory_service(
        self, cluster_id: str, snapshots: dict[str, Any], user_id: str
    ) -> None:
        other = as_dict(snapshots.get("other_config_snapshot")) or {}
        if "memory_service" not in other:
            return
        await MemoryService(self._h).publish_if_needed(cluster_id, user_id)

    async def _overlay_pinned_templates(self, cluster_id: str) -> None:
        rows = await self._h.list_records(
            INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name,
            {"cluster_id": cluster_id},
            limit=LIST_CAP,
            offset=0,
        )
        versions = TemplateVersionService(self._h)
        pushed: set[tuple[str, str]] = set()
        for row in rows:
            template_id = str(row_get(row, "ref_template_id") or "").strip()
            ref_version = str(row_get(row, "reserve1") or "").strip()
            if not template_id or not ref_version:
                continue
            key = (template_id, ref_version)
            if key in pushed:
                continue
            pinned = await versions.get_version(TEMPLATE_TYPE_AGENT, template_id, ref_version)
            if pinned is None:
                raise ValueError(f"pinned agent template version missing: {template_id}@{ref_version}")
            ref_snapshot = as_dict(pinned.get("ref_snapshot"))
            live = await self._h.get("agent_template", {"template_id": template_id})
            payload = {
                "template_id": template_id,
                "template_name": row_get(live, "template_name", ref_snapshot.get("template_name")),
                "description": row_get(live, "description", ref_snapshot.get("description")),
                "template_ref": ref_snapshot.get("template_ref") or {},
                "enabled": ref_snapshot.get("enabled", True),
                "data": ref_snapshot.get("data"),
            }
            await _create_template_on_gateway(cluster_id, AGENT_TEMPLATES_KIND, payload)
            expanded = as_dict(pinned.get("snapshot"))
            await self._overlay_expanded_templates(cluster_id, expanded)
            pushed.add(key)

    async def _overlay_expanded_templates(
        self, cluster_id: str, expanded: dict[str, Any]
    ) -> None:
        from manager_server.core.template.push_template_to_gateway import (
            TEMPLATE_KIND_SPECS,
            _build_sync_payloads,
        )

        slot_to_kind = {
            slot: kind
            for kind, spec in TEMPLATE_KIND_SPECS.items()
            for slot in spec.slot_keys
        }
        for slot, items in expanded.items():
            kind = slot_to_kind.get(str(slot))
            if not kind or not isinstance(items, list):
                continue
            spec = TEMPLATE_KIND_SPECS[kind]
            for item in items:
                if not isinstance(item, dict):
                    continue
                template_id = str(
                    item.get(spec.id_field) or item.get("template_id") or ""
                ).strip()
                if not template_id:
                    continue
                payload = await self._payload_for_pinned_template(
                    kind, template_id, item, _build_sync_payloads
                )
                await _create_template_on_gateway(cluster_id, kind, payload)

    async def _payload_for_pinned_template(
        self,
        kind: str,
        template_id: str,
        frozen: dict[str, Any],
        build_sync_payloads: Any,
    ) -> dict[str, Any]:
        """把冻结快照补成 Gateway 可接收的完整模板载荷。

        历史快照只保存了展示字段，模型类模板缺少 ``api_base`` / ``api_key`` /
        ``model_provider``。下发时以当前模板表的完整同步载荷为底，再覆盖快照中的
        非密钥字段；密钥不进版本表，始终取现有模板。
        """
        payloads, skipped = await build_sync_payloads(self._h, kind, {template_id})
        if skipped:
            detail = skipped.get(template_id) or next(iter(skipped.values()))
            raise ValueError(f"pinned template cannot sync: {kind}/{template_id}: {detail}")
        if not payloads:
            raise ValueError(f"pinned template missing: {kind}/{template_id}")
        payload = dict(payloads[0])
        for key, value in frozen.items():
            if is_secret_field(key):
                continue
            payload[key] = value
        return payload

    async def _sync_runtime_with_pins(self, cluster_id: str) -> None:
        rows = await self._h.list_records(
            INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name,
            {"cluster_id": cluster_id},
            limit=LIST_CAP,
            offset=0,
        )
        versions = TemplateVersionService(self._h)
        template_overrides: dict[str, Any] = {}
        container_overrides: dict[str, dict[str, Any]] = {}
        for row in rows:
            template_id = str(row_get(row, "ref_template_id") or "").strip()
            ref_version = str(row_get(row, "reserve1") or "").strip()
            if not template_id or not ref_version:
                continue
            pinned = await versions.get_version(
                TEMPLATE_TYPE_SERVICE, template_id, ref_version
            )
            if pinned is None:
                raise ValueError(
                    f"pinned service template version missing: {template_id}@{ref_version}"
                )
            ref_snapshot = as_dict(pinned.get("ref_snapshot"))
            live = await self._h.get(
                "service_config_template", {"template_id": template_id}
            )
            if live is not None:
                ref_snapshot["template_name"] = row_get(
                    live, "template_name", ref_snapshot.get("template_name")
                )
                ref_snapshot["description"] = row_get(
                    live, "description", ref_snapshot.get("description")
                )
            template_overrides[template_id] = SimpleNamespace(
                **{**ref_snapshot, "template_id": template_id}
            )
            expanded = as_dict(pinned.get("snapshot"))
            for container in as_list(expanded.get("containers")):
                if isinstance(container, dict) and container.get("container_id"):
                    container_overrides[str(container["container_id"])] = container
        await sync_runtime_config(
            self._h,
            cluster_id,
            template_overrides=template_overrides or None,
            container_overrides=container_overrides or None,
        )
