"""模板草稿/版本快照采集与依赖展开。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.config_version.common import (
    json_safe,
    row_get,
    strip_secrets,
)
from manager_server.core.template.agent_template import AgentTemplateService
from manager_server.core.template.push_template_to_gateway import (
    TEMPLATE_KIND_SPECS,
    _resolve_row_to_sync,
)
from manager_server.core.template.service_config_container import (
    load_row_by_container_id,
    row_to_wire,
)
from manager_server.core.template.service_config_template import ServiceConfigTemplateService
from manager_server.core.template.template_ref_guard import iter_literal_template_refs
from manager_server.models.config_version_models import (
    TEMPLATE_TYPE_AGENT,
    TEMPLATE_TYPE_SERVICE,
)
from manager_server.models.template_models import (
    AGENT_TEMPLATE_TABLE_DEF,
    SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
)


def _dump_model(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if hasattr(value, "model_dump"):
        dumped = value.model_dump(mode="json")
        return dumped if isinstance(dumped, dict) else {}
    if isinstance(value, dict):
        return json_safe(value)
    return {}


async def capture_template_ref_snapshot(
    handler: DBHandler,
    template_type: str,
    template_id: str,
) -> dict[str, Any]:
    if template_type == TEMPLATE_TYPE_AGENT:
        row = await AgentTemplateService(handler).get(template_id)
        if row is None:
            raise LookupError(f"agent_template not found: {template_id}")
        snapshot = {
            "template_id": row.get("template_id"),
            "template_name": row.get("template_name"),
            "description": row.get("description"),
            "template_ref": row.get("template_ref") or {},
            "enabled": row.get("enabled"),
            "data": row.get("data"),
        }
        return json_safe(snapshot)
    if template_type == TEMPLATE_TYPE_SERVICE:
        row = await ServiceConfigTemplateService(handler).get(template_id)
        if row is None:
            raise LookupError(f"service_config_template not found: {template_id}")
        dumped = _dump_model(row)
        dumped.pop("id", None)
        dumped.pop("created_at", None)
        dumped.pop("updated_at", None)
        dumped.pop("reference_count", None)
        dumped.pop("bound_containers", None)
        dumped.pop("main_image", None)
        return json_safe(dumped)
    raise ValueError(f"unsupported template_type: {template_type}")


async def expand_template_snapshot(
    handler: DBHandler,
    template_type: str,
    ref_snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    if template_type == TEMPLATE_TYPE_AGENT:
        expanded: dict[str, list[dict[str, Any]]] = {}
        template_ref = ref_snapshot.get("template_ref") or {}
        for slot, _kind, template_id in iter_literal_template_refs(template_ref):
            spec = TEMPLATE_KIND_SPECS.get(_kind)
            if spec is None:
                continue
            row = await handler.get(spec.table_name, {spec.id_field: template_id})
            if row is None:
                continue
            # 冻结完整下发字段，密钥仍不进版本快照；下发时再从现有模板表补回。
            item = dict(_resolve_row_to_sync(_kind)(row))
            item.setdefault(spec.id_field, row_get(row, spec.id_field))
            expanded.setdefault(slot, []).append(strip_secrets(item))
        return expanded or None
    if template_type == TEMPLATE_TYPE_SERVICE:
        containers: list[dict[str, Any]] = []
        main_id = str(ref_snapshot.get("main_container_id") or "").strip()
        sidecar_ids = ref_snapshot.get("sidecar_container_ids") or []
        init_ids = ref_snapshot.get("init_sidecar_container_ids") or []
        wanted: list[str] = []
        if main_id:
            wanted.append(main_id)
        if isinstance(sidecar_ids, list):
            wanted.extend(str(item) for item in sidecar_ids if str(item).strip())
        if isinstance(init_ids, list):
            wanted.extend(str(item) for item in init_ids if str(item).strip())
        seen: set[str] = set()
        for container_id in wanted:
            if container_id in seen:
                continue
            seen.add(container_id)
            row = await load_row_by_container_id(handler, container_id)
            if row is None:
                continue
            containers.append(strip_secrets(row_to_wire(row)))
        return {"containers": containers} if containers else None
    return None


async def template_exists(handler: DBHandler, template_type: str, template_id: str) -> bool:
    if template_type == TEMPLATE_TYPE_AGENT:
        table = AGENT_TEMPLATE_TABLE_DEF.table_name
    elif template_type == TEMPLATE_TYPE_SERVICE:
        table = SERVICE_CONFIG_TEMPLATE_TABLE_DEF.table_name
    else:
        return False
    return await handler.get(table, {"template_id": template_id}) is not None
