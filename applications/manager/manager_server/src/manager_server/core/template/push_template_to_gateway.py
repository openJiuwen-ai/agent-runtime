"""按 Agent 资源模板引用关系，将各类模板定向下发到 Gateway。"""

from __future__ import annotations

import importlib
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.template_ref import (
    normalize_template_ref,
    read_template_ref_from_row,
)
from manager_server.infrastructure.utils import utc_now
from manager_server.manager_config_push import (
    gateway_request,
    list_reachable_cluster_ids,
)
from manager_server.models.instance_resource_models import (
    INSTANCE_AGENT_RESOURCE_TABLE_DEF,
    INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
)
from manager_server.models.jid_template_ref_models import (
    JID_TEMPLATE_REF_TABLE_DEF,
)
from manager_server.models.template_models import (
    A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
    A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
    AGENT_TEMPLATE_TABLE_DEF,
    EMBEDDING_TEMPLATE_TABLE_DEF,
    EXTENSION_CONFIG_TEMPLATE_TABLE_DEF,
    MCP_TEMPLATE_TABLE_DEF,
    SOURCE_CONFIG_TEMPLATE_TABLE_DEF,
    MODEL_TEMPLATE_TABLE_DEF,
    EXPERT_PACKAGE_TEMPLATE_TABLE_DEF,
    PERMISSIONS_TEMPLATE_TABLE_DEF,
    EXECUTION_GUARD_TEMPLATE_TABLE_DEF,
    ADVANCED_CONFIG_TEMPLATE_TABLE_DEF,
    A2UI_TEMPLATE_TABLE_DEF,
    RECOMMENDATION_TEMPLATE_TABLE_DEF,
    REACT_TEMPLATE_TABLE_DEF,
    SKILL_PREBUILT_TEMPLATE_TABLE_DEF,
)
from manager_server.schemas.template_slot_schemas import (
    A2A_ACCESS_POLICY_SLOT,
    EMBEDDING_MODEL_SLOT,
    EXPERT_PACKAGE_SLOT,
    EXTENSION_CONFIG_SLOT,
    MCP_SLOT,
    SOURCE_CONFIG_SLOT,
    MODEL_TEMPLATE_SLOTS,
    EXECUTION_GUARD_SLOT,
    ADVANCED_CONFIG_SLOT,
    A2UI_SLOT,
    RECOMMENDATION_SLOT,
    PERMISSIONS_SLOT,
    REACT_SLOT,
    SERVICE_CONFIG_SLOT,
    SKILL_PREBUILT_SLOT,
)
from manager_server.core.template.compressor_model_resolver import (
    find_react_templates_referencing_model,
    resolve_react_body_models,
)

logger = get_logger(__name__)

_LIST_ALL_CAP = 10_000
_OR_SPLIT_PATTERN = re.compile(r"\s+or\s+", flags=re.IGNORECASE)
_MAPPING_DIM_PATTERN = re.compile(r"^\$\{(user|group)::([^}]+)\}$", re.IGNORECASE)

_JID_TEMPLATE_REF_TABLE = JID_TEMPLATE_REF_TABLE_DEF.table_name
_A2A_OUTBOUND_PROJECTION_SLOT = "a2a_outbound_projection"


def _id_set(value: Any) -> set[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return set()
    if not isinstance(value, list):
        return set()
    return {str(item) for item in value if item}


@dataclass(frozen=True)
class TemplateKindSpec:
    """一种可下发模板的元数据：WS config 段名、MDB 表名、``template_ref`` 槽位键。"""

    config_section: str
    table_name: str
    slot_keys: frozenset[str]
    id_field: str = "template_id"


AGENT_TEMPLATES_KIND = "agent_templates"

TEMPLATE_KIND_SPECS: dict[str, TemplateKindSpec] = {
    "a2a_outbound_templates": TemplateKindSpec(
        config_section="a2a_outbound_templates",
        table_name=A2A_OUTBOUND_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset(),
    ),
    "a2a_access_policies": TemplateKindSpec(
        config_section="a2a_access_policies",
        table_name=A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({A2A_ACCESS_POLICY_SLOT}),
        id_field="policy_id",
    ),
    "model_templates": TemplateKindSpec(
        config_section="model_templates",
        table_name=MODEL_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=MODEL_TEMPLATE_SLOTS,
    ),
    "embedding_templates": TemplateKindSpec(
        config_section="embedding_templates",
        table_name=EMBEDDING_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({EMBEDDING_MODEL_SLOT}),
    ),
    "skill_prebuilt_templates": TemplateKindSpec(
        config_section="skill_prebuilt_templates",
        table_name=SKILL_PREBUILT_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({SKILL_PREBUILT_SLOT}),
    ),
    "expert_package_templates": TemplateKindSpec(
        config_section="expert_package_templates",
        table_name=EXPERT_PACKAGE_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({EXPERT_PACKAGE_SLOT}),
    ),
    "permissions_templates": TemplateKindSpec(
        config_section="permissions_templates",
        table_name=PERMISSIONS_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({PERMISSIONS_SLOT}),
    ),
    "execution_guard_templates": TemplateKindSpec(
        config_section="execution_guard_templates",
        table_name=EXECUTION_GUARD_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({EXECUTION_GUARD_SLOT}),
    ),
    "advanced_config_templates": TemplateKindSpec(
        config_section="advanced_config_templates",
        table_name=ADVANCED_CONFIG_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({ADVANCED_CONFIG_SLOT}),
    ),
    "a2ui_templates": TemplateKindSpec(
        config_section="a2ui_templates",
        table_name=A2UI_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({A2UI_SLOT}),
    ),
    "recommendation_templates": TemplateKindSpec(
        config_section="recommendation_templates",
        table_name=RECOMMENDATION_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({RECOMMENDATION_SLOT}),
    ),
    "react_templates": TemplateKindSpec(
        config_section="react_templates",
        table_name=REACT_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({REACT_SLOT}),
    ),
    "extension_config_templates": TemplateKindSpec(
        config_section="extension_config_templates",
        table_name=EXTENSION_CONFIG_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({EXTENSION_CONFIG_SLOT}),
    ),
    "mcp_templates": TemplateKindSpec(
        config_section="mcp_templates",
        table_name=MCP_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({MCP_SLOT}),
    ),
    "source_config_templates": TemplateKindSpec(
        config_section="source_config_templates",
        table_name=SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset({SOURCE_CONFIG_SLOT}),
    ),
    # Agent 模板：被 instance_agent_resource.ref_template_id 引用，不走 jid_template_ref slot。
    AGENT_TEMPLATES_KIND: TemplateKindSpec(
        config_section=AGENT_TEMPLATES_KIND,
        table_name=AGENT_TEMPLATE_TABLE_DEF.table_name,
        slot_keys=frozenset(),
    ),
}

# 普通模板在前，agent 在后：全量 sync 时先落嵌套依赖，再落 agent 模板本身。
TEMPLATE_KIND_ORDER: tuple[str, ...] = tuple(TEMPLATE_KIND_SPECS.keys())
ORDINARY_TEMPLATE_KIND_ORDER: tuple[str, ...] = tuple(
    kind for kind in TEMPLATE_KIND_ORDER if kind != AGENT_TEMPLATES_KIND
)
_INDEXED_TEMPLATE_REF_SLOTS: frozenset[str] = frozenset(
    slot for kind in ORDINARY_TEMPLATE_KIND_ORDER for slot in TEMPLATE_KIND_SPECS[kind].slot_keys
)

_TEMPLATE_HTTP_PATHS: dict[str, str] = {
    "a2a_outbound_templates": "/api/v1/a2a-outbound-templates",
    "a2a_access_policies": "/api/v1/a2a-access-policies",
    "model_templates": "/api/v1/model-templates",
    "embedding_templates": "/api/v1/embedding-templates",
    "extension_config_templates": "/api/v1/extension-config-templates",
    "skill_prebuilt_templates": "/api/v1/skill-prebuilt-templates",
    "expert_package_templates": "/api/v1/expert-package-templates",
    "permissions_templates": "/api/v1/permissions-templates",
    "execution_guard_templates": "/api/v1/execution-guard-templates",
    "advanced_config_templates": "/api/v1/advanced-config-templates",
    "a2ui_templates": "/api/v1/a2ui-templates",
    "recommendation_templates": "/api/v1/recommendation-templates",
    "react_templates": "/api/v1/react-templates",
    "mcp_templates": "/api/v1/mcp-templates",
    "source_config_templates": "/api/v1/source-config-templates",
    AGENT_TEMPLATES_KIND: "/api/v1/agent-templates",
}
_PUSH_DROP_KEYS = frozenset({
    "id",
    "created_at",
    "updated_at",
    "cluster_id",
})
_PUSH_KIND_DROP_KEYS: dict[str, frozenset[str]] = {
    "expert_package_templates": frozenset({"revision"}),
}

_ROW_TO_OUT_MODULES: dict[str, str] = {
    "a2a_outbound_templates": "manager_server.core.template.a2a_outbound_template",
    "a2a_access_policies": "manager_server.core.template.a2a_access_policy_template",
    "model_templates": "manager_server.core.template.model_template",
    "embedding_templates": "manager_server.core.template.embedding_template",
    "skill_prebuilt_templates": "manager_server.core.template.skill_prebuilt_template",
    "expert_package_templates": "manager_server.core.template.expert_package_template",
    "permissions_templates": "manager_server.core.template.permissions_template",
    "execution_guard_templates": "manager_server.core.template.execution_guard_template",
    "advanced_config_templates": "manager_server.core.template.advanced_config_template",
    "a2ui_templates": "manager_server.core.template.a2ui_template",
    "recommendation_templates": "manager_server.core.template.recommendation_template",
    "react_templates": "manager_server.core.template.react_template",
    "extension_config_templates": "manager_server.core.template.extension_config_template",
    "mcp_templates": "manager_server.core.template.mcp_template",
    "source_config_templates": "manager_server.core.template.source_config_template",
    AGENT_TEMPLATES_KIND: "manager_server.core.template.agent_template",
}

# Agent 模板引用扫描分页大小（template_ref 被引用数统计）
_AGENT_REF_SCAN_PAGE_SIZE = 500

RowToSyncFn = Callable[[Any], dict[str, Any]]
RowToOutFn = Callable[[Any], Any]


def _normalize_kind(kind: str) -> str:
    normalized = str(kind or "").strip()
    if normalized not in TEMPLATE_KIND_SPECS:
        raise ValueError(
            f"unknown template kind {kind!r}; expected one of {sorted(TEMPLATE_KIND_SPECS)}"
        )
    return normalized


def _template_base_path(kind: str) -> str:
    return _TEMPLATE_HTTP_PATHS[_normalize_kind(kind)]


def _clean_template(template: dict[str, Any], kind: str) -> dict[str, Any]:
    drop = _PUSH_DROP_KEYS | _PUSH_KIND_DROP_KEYS.get(_normalize_kind(kind), frozenset())
    return {k: v for k, v in template.items() if k not in drop}


async def _create_template_on_gateway(
    cluster_id: str,
    kind: str,
    template: dict[str, Any],
    **kwargs: Any,
) -> dict[str, Any]:
    section = _normalize_kind(kind)
    payload = _clean_template(template, section)
    if section in {"a2a_outbound_templates", "a2a_access_policies"}:
        payload["updated_at"] = template.get("updated_at")
    return await gateway_request(
        cluster_id,
        "POST",
        _template_base_path(section),
        payload,
        **kwargs,
    )


async def _update_template_on_gateway(
    cluster_id: str,
    kind: str,
    template_id: str,
    updates: dict[str, Any],
    **kwargs: Any,
) -> dict[str, Any]:
    section = _normalize_kind(kind)
    tid = str(template_id or "").strip()
    if not tid:
        raise ValueError("template_id is required")
    return await gateway_request(
        cluster_id,
        "PATCH",
        f"{_template_base_path(section)}/{tid}",
        dict(updates),
        **kwargs,
    )


async def _delete_template_on_gateway(
    cluster_id: str,
    kind: str,
    template_id: str,
    **kwargs: Any,
) -> dict[str, Any]:
    tid = str(template_id or "").strip()
    if not tid:
        raise ValueError("template_id is required")
    return await gateway_request(
        cluster_id,
        "DELETE",
        f"{_template_base_path(kind)}/{tid}",
        {},
        **kwargs,
    )


async def _sync_templates_on_gateway(
    cluster_id: str,
    kind: str,
    templates: list[dict[str, Any]],
    **kwargs: Any,
) -> dict[str, Any]:
    section = _normalize_kind(kind)
    last: dict[str, Any] | None = None
    for idx, tmpl in enumerate(templates):
        if not isinstance(tmpl, dict):
            continue
        last = await _create_template_on_gateway(
            cluster_id,
            section,
            tmpl,
            **kwargs,
        )
    return last or {
        "success_flag": True,
        "result": {"synced": 0},
        "transport": "http",
    }


def extract_literal_template_ids_from_ref(ref: str) -> set[str]:
    """从单条 ``template_ref`` 原始字符串提取字面 ``template_id``（含 ``or`` 右侧回退）。"""
    text = str(ref or "").strip()
    if not text:
        return set()
    out: set[str] = set()
    for part in _OR_SPLIT_PATTERN.split(text):
        part = part.strip()
        if not part:
            continue
        if _MAPPING_DIM_PATTERN.fullmatch(part) or part.startswith("${"):
            continue
        out.add(part)
    return out


def slot_template_pairs_from_template_ref(template_ref: Any) -> set[tuple[str, str]]:
    """单条 ``template_ref`` 贡献的 ``(slot, template_id)`` 集合（每条引用每对至多计一次）。"""
    refs = normalize_template_ref(template_ref) if template_ref else {}
    out: set[tuple[str, str]] = set()
    for slot, raw_list in refs.items():
        slot_name = str(slot).strip()
        if not slot_name:
            continue
        for raw in raw_list:
            for tid in extract_literal_template_ids_from_ref(str(raw)):
                out.add((slot_name, tid))
    return out


def extract_template_ids_from_template_ref(
    template_ref: Any,
    *,
    slot_keys: frozenset[str] | None = None,
) -> set[str]:
    """从 ``template_ref`` 对象提取指定槽位下可能引用的 ``template_id`` 集合。"""
    pairs = slot_template_pairs_from_template_ref(template_ref)
    if slot_keys is None:
        return {tid for _, tid in pairs}
    return {tid for slot, tid in pairs if slot in slot_keys}


async def _count_slot_pairs_from_agent_resources(
    handler: DBHandler,
    cluster_id: str,
) -> Counter[tuple[str, str]]:
    """每个 Agent 模板对其 ``agent_template.template_ref`` 贡献一组 slot 引用。

    计数单位是 **Agent 模板**，与增量路径 ``_apply_slot_pair_delta`` 保持一致：同一模板
    在本实例绑定多个 Agent 资源也只计 1。否则 rebuild 会把 ``ref_count`` 写成资源数，
    后续逐个删除资源时每次只 -1，残留计数会让被引用模板永远删不掉。
    """
    counter: Counter[tuple[str, str]] = Counter()
    rows = await handler.list_records(
        INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name,
        {"cluster_id": cluster_id},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    seen_templates: set[str] = set()
    for row in rows:
        template_id = str(getattr(row, "ref_template_id", "") or "").strip()
        if not template_id or template_id in seen_templates:
            continue
        seen_templates.add(template_id)
        tpl_row = await handler.get(
            AGENT_TEMPLATE_TABLE_DEF.table_name,
            {"template_id": template_id},
        )
        if tpl_row is None:
            continue
        counter.update(slot_template_pairs_from_template_ref(read_template_ref_from_row(tpl_row)))
    return counter


async def _count_slot_pairs_from_service_resources(
    handler: DBHandler,
    cluster_id: str,
) -> Counter[tuple[str, str]]:
    """每个 ``resource_id`` 对其 ``ref_template_id`` 贡献一条 ``service_config`` 引用。"""
    counter: Counter[tuple[str, str]] = Counter()
    rows = await handler.list_records(
        INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name,
        {"cluster_id": cluster_id},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    seen: set[tuple[str, str]] = set()
    for row in rows:
        template_id = str(getattr(row, "ref_template_id", "") or "").strip()
        resource_id = str(getattr(row, "resource_id", "") or "").strip()
        if not template_id or not resource_id:
            continue
        dedupe_key = (template_id, resource_id)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        counter[(SERVICE_CONFIG_SLOT, template_id)] += 1
    return counter


async def _count_slot_pairs_for_gateway(
    handler: DBHandler,
    cluster_id: str,
) -> Counter[tuple[str, str]]:
    """合并 Gateway 普通模板引用与 Runtime 服务配置引用（同表、不同 slot）。"""
    counter = await _count_slot_pairs_from_agent_resources(handler, cluster_id)
    counter.update(await _count_slot_pairs_from_service_resources(handler, cluster_id))
    return counter


async def _slot_pairs_for_gateway(
    handler: DBHandler,
    cluster_id: str,
    *,
    slot_keys: frozenset[str],
) -> set[tuple[str, str]]:
    counter = await _count_slot_pairs_for_gateway(handler, cluster_id)
    return {pair for pair in counter if pair[0] in slot_keys}


async def collect_referenced_template_ids_for_gateway(
    handler: DBHandler,
    cluster_id: str,
    kind: str,
) -> set[str]:
    """汇总某 Gateway 需要同步的某类模板 ``template_id``。

    普通模板：从 Agent 资源绑定的 ``agent_template.template_ref`` 抽取。
    Agent 模板：从 ``instance_agent_resource.ref_template_id`` 抽取。
    """
    jid = str(cluster_id or "").strip()
    if not jid:
        return set()
    normalized = _normalize_kind(kind)
    if normalized == AGENT_TEMPLATES_KIND:
        return await _agent_template_ids_bound_on_gateway(handler, jid)
    if normalized == "a2a_outbound_templates":
        policy_ids = await collect_referenced_template_ids_for_gateway(
            handler, jid, "a2a_access_policies"
        )
        agent_rows = await handler.list_records(
            A2A_OUTBOUND_TEMPLATE_TABLE_DEF.table_name, {}, limit=_LIST_ALL_CAP, offset=0
        )
        all_ids = {str(getattr(row, "template_id", "")) for row in agent_rows}
        allowed: set[str] = set()
        for policy_id in policy_ids:
            policy = await handler.get(
                A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF.table_name, {"policy_id": policy_id}
            )
            if policy is None or not bool(getattr(policy, "enabled", False)):
                continue
            members = _id_set(getattr(policy, "member_template_ids", None))
            allowed.update(
                members if getattr(policy, "mode", "") == "allowlist" else all_ids - members
            )
        return allowed
    spec = TEMPLATE_KIND_SPECS[normalized]
    pairs = await _slot_pairs_for_gateway(handler, jid, slot_keys=spec.slot_keys)
    return {tid for _, tid in pairs}


async def _agent_template_ids_bound_on_gateway(
    handler: DBHandler,
    cluster_id: str,
) -> set[str]:
    rows = await handler.list_records(
        INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name,
        {"cluster_id": cluster_id},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    out: set[str] = set()
    for row in rows:
        tid = str(getattr(row, "ref_template_id", "") or "").strip()
        if tid:
            out.add(tid)
    return out


async def _cluster_ids_binding_agent_template(
    handler: DBHandler,
    template_id: str,
) -> set[str]:
    tid = str(template_id or "").strip()
    if not tid:
        return set()
    rows = await handler.list_records(
        INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name,
        {"ref_template_id": tid},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    out: set[str] = set()
    for row in rows:
        jid = str(getattr(row, "cluster_id", "") or "").strip()
        if jid:
            out.add(jid)
    return out


async def _count_agent_template_resource_references(
    handler: DBHandler,
    template_id: str,
) -> int:
    """统计绑定了指定 agent 模板的 distinct ``(cluster_id, resource_id)`` 数。"""
    tid = str(template_id or "").strip()
    if not tid:
        return 0
    rows = await handler.list_records(
        INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name,
        {"ref_template_id": tid},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    seen: set[tuple[str, str]] = set()
    for row in rows:
        jid = str(getattr(row, "cluster_id", "") or "").strip()
        rid = str(getattr(row, "resource_id", "") or "").strip()
        if jid and rid:
            seen.add((jid, rid))
    return len(seen)


async def _resolve_template_ref_lookup(
    handler: DBHandler,
    template_id: str,
    kind: str,
) -> tuple[str, frozenset[str], bool] | None:
    """解析模板引用查询上下文：``(template_id, slot_keys, use_jid_template_ref_index)``。"""
    tid = str(template_id or "").strip()
    if not tid:
        return None
    normalized = _normalize_kind(kind)
    if normalized == AGENT_TEMPLATES_KIND:
        # Agent 模板不进 jid_template_ref；引用只看 instance_agent_resource。
        return tid, frozenset(), False
    spec = TEMPLATE_KIND_SPECS[normalized]
    indexed = (await handler.count_records(_JID_TEMPLATE_REF_TABLE, {"template_id": tid})) > 0
    return tid, spec.slot_keys, indexed


async def _list_active_jid_template_ref_rows(
    handler: DBHandler,
    template_id: str,
    *,
    slot_keys: frozenset[str],
) -> list[Any]:
    """从 ``jid_template_ref`` 列出指定 ``template_id`` 的有效引用行。"""
    rows = await handler.list_records(
        _JID_TEMPLATE_REF_TABLE,
        {"template_id": template_id},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    matched: list[Any] = []
    for row in rows:
        slot = str(getattr(row, "slot", "") or "").strip()
        if slot not in slot_keys:
            continue
        if int(getattr(row, "ref_count", 0) or 0) <= 0:
            continue
        matched.append(row)
    return matched


async def _scan_agent_resource_references_for_template(
    handler: DBHandler,
    template_id: str,
    *,
    slot_keys: frozenset[str],
) -> tuple[set[str], int]:
    """扫描 Agent 资源引用，返回引用的 Gateway 集合与引用条数（索引未建立时回退）。"""
    jids: set[str] = set()
    count = 0
    resource_rows = await handler.list_records(
        INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name,
        {},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    seen: set[tuple[str, str, str]] = set()
    for row in resource_rows:
        ref_template_id = str(getattr(row, "ref_template_id", "") or "").strip()
        resource_id = str(getattr(row, "resource_id", "") or "").strip()
        jid = str(getattr(row, "cluster_id", "") or "").strip()
        if not ref_template_id or not resource_id or not jid:
            continue
        dedupe_key = (jid, ref_template_id, resource_id)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        tpl_row = await handler.get(
            AGENT_TEMPLATE_TABLE_DEF.table_name,
            {"template_id": ref_template_id},
        )
        if tpl_row is None:
            continue
        if template_id not in extract_template_ids_from_template_ref(
            read_template_ref_from_row(tpl_row),
            slot_keys=slot_keys,
        ):
            continue
        count += 1
        jids.add(jid)
    return jids, count


async def collect_referenced_cluster_ids_for_template(
    handler: DBHandler,
    template_id: str,
    kind: str,
) -> set[str]:
    """查找引用了指定 ``template_id`` 的全部 ``cluster_id``。

    普通模板：``jid_template_ref`` 或扫描 Agent 资源的 ``template_ref``。
    Agent 模板：``instance_agent_resource.ref_template_id``。
    """
    normalized = _normalize_kind(kind)
    if normalized == AGENT_TEMPLATES_KIND:
        return await _cluster_ids_binding_agent_template(handler, template_id)
    if normalized == "a2a_outbound_templates":
        rows = await _list_active_jid_template_ref_rows(
            handler, template_id, slot_keys=frozenset({_A2A_OUTBOUND_PROJECTION_SLOT})
        )
        return {
            str(getattr(row, "cluster_id", ""))
            for row in rows
            if getattr(row, "cluster_id", None)
        }

    lookup = await _resolve_template_ref_lookup(handler, template_id, normalized)
    if lookup is None:
        return set()
    tid, slot_keys, use_index = lookup
    if use_index:
        rows = await _list_active_jid_template_ref_rows(handler, tid, slot_keys=slot_keys)
        jids: set[str] = set()
        for row in rows:
            jid = str(getattr(row, "cluster_id", "") or "").strip()
            if jid:
                jids.add(jid)
        return jids
    jids, _ = await _scan_agent_resource_references_for_template(handler, tid, slot_keys=slot_keys)
    return jids


async def _reachable_gateway_cluster_ids(handler: DBHandler) -> set[str]:
    """已上报 ``gateway_endpoint`` 的实例集合（HTTP 可达目标）。"""
    return set(await list_reachable_cluster_ids(handler))


async def _referencing_reachable_jids(
    handler: DBHandler,
    kind: str,
    template_id: str,
) -> list[str]:
    """引用了该模板且已上报 endpoint 的 Gateway 列表。"""
    normalized = _normalize_kind(kind)
    tid = str(template_id or "").strip()
    if not tid:
        return []
    jids = await collect_referenced_cluster_ids_for_template(handler, tid, normalized)
    reachable = await _reachable_gateway_cluster_ids(handler)
    return sorted(jid for jid in jids if jid in reachable)


async def count_agent_template_reference_counts(
    handler: DBHandler,
    *,
    slot_keys: frozenset[str] | None = None,
) -> dict[str, int]:
    """统计各 ``template_id`` 被多少个 Agent 模板的 ``template_ref`` 引用。

    字面引用（含 ``or`` 右侧回退，忽略 ``${user/group/bot::}`` 运行时映射段），
    ``slot_keys`` 限定槽位，``None`` 表示全部槽位；同一 Agent 模板对同一 id 至多计一次。
    供各模板配置页展示“被引用数”（点击跳转 Agent 模板列表）。
    """
    counts: dict[str, int] = {}
    offset = 0
    while True:
        rows = await handler.list_records(
            AGENT_TEMPLATE_TABLE_DEF.table_name,
            {},
            limit=_AGENT_REF_SCAN_PAGE_SIZE,
            offset=offset,
            order_by=[("id", False)],
        )
        for row in rows:
            pairs = slot_template_pairs_from_template_ref(read_template_ref_from_row(row))
            if slot_keys is not None:
                pairs = {pair for pair in pairs if pair[0] in slot_keys}
            for tid in {tid for _, tid in pairs}:
                counts[tid] = counts.get(tid, 0) + 1
        if len(rows) < _AGENT_REF_SCAN_PAGE_SIZE:
            return counts
        offset += len(rows)


def _row_to_sync_payload(row: Any, *, row_to_out: RowToOutFn) -> dict[str, Any]:
    out = row_to_out(row)
    if hasattr(out, "model_dump"):
        data = out.model_dump(mode="json")
    else:
        data = dict(out)
    for key in ("id", "created_at", "updated_at", "reference_count"):
        data.pop(key, None)
    return data


def _resolve_row_to_sync(kind: str) -> RowToSyncFn:
    normalized = _normalize_kind(kind)
    module = importlib.import_module(_ROW_TO_OUT_MODULES[normalized])
    custom = getattr(module, "row_to_sync", None)
    if custom is not None:
        return custom
    row_to_out = getattr(module, "row_to_out", None) or module.agent_template_out
    return lambda row: _row_to_sync_payload(row, row_to_out=row_to_out)


async def _build_sync_payloads(
    handler: DBHandler,
    kind: str,
    template_ids: set[str],
    *,
    cluster_id: str | None = None,
    runtime_resources: list | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """构建同步载荷，返回 ``(payloads, skipped)``。

    ``skipped`` 记录因 react body 模型解析失败而被跳过的 ``template_id -> 错误信息``；
    调用方据此决定向上抛出或写入同步结果，避免网关缺模板却返回成功。
    """
    spec = TEMPLATE_KIND_SPECS[_normalize_kind(kind)]
    row_to_sync = _resolve_row_to_sync(kind)
    templates: list[dict[str, Any]] = []
    skipped: dict[str, str] = {}
    for template_id in sorted(template_ids):
        row = await handler.get(spec.table_name, {spec.id_field: template_id})
        if row is not None:
            payload = row_to_sync(row)
            if _normalize_kind(kind) == AGENT_TEMPLATES_KIND:
                from manager_server.core.agent_definition.keycloak_client import gateway_agent_data

                if not cluster_id:
                    raise ValueError("cluster_id is required for Agent credential dispatch")
                payload["data"] = await gateway_agent_data(
                    handler, template_id, payload.get("data"), cluster_id=cluster_id,
                    runtime_resources=runtime_resources,
                )
            if _normalize_kind(kind) == "a2a_outbound_templates":
                payload = await _with_a2a_network_policy(handler, payload)
            if _normalize_kind(kind) == "react_templates":
                # 门槛必须用原始行数据：row_to_out 会把 NULL/非 dict 的 data 兜底成空 dict，
                # 按 payload["body"] 判断会让跳过分支不可达，空 body 照样下发清空网关配置。
                if not isinstance(getattr(row, "data", None), dict):
                    logger.warning(
                        "[push_template] skip react template %s: data is null or not a dict",
                        payload.get("template_id"),
                    )
                    skipped[str(payload.get("template_id") or template_id)] = (
                        "react data is null or not a dict"
                    )
                    continue
                try:
                    payload["body"] = await resolve_react_body_models(handler, payload["body"])
                except ValueError as exc:
                    # 单条 react 模板的模型引用解析失败不中止整批同步，但需让调用方可观测。
                    logger.warning(
                        "[push_template] skip react template %s: %s",
                        payload.get("template_id"),
                        exc,
                    )
                    skipped[str(payload.get("template_id") or template_id)] = str(exc)
                    continue
            if _normalize_kind(kind) == AGENT_TEMPLATES_KIND:
                # Agent 模板下发前校验其 template_ref 引用的 react 模板可解析：
                # 任一 react 引用悬空都会让 Agent 运行期失败，跳过并让调用方可观测，
                # 避免网关出现悬空 template_ref（覆盖全量同步/ensure/upsert 全部路径）。
                ref_pairs = slot_template_pairs_from_template_ref(read_template_ref_from_row(row))
                react_ids = {i for slot, i in ref_pairs if slot == REACT_SLOT}
                try:
                    await _validate_react_templates_resolvable(
                        handler, react_ids, f"agent template {template_id}"
                    )
                except ValueError as exc:
                    logger.warning(
                        "[push_template] skip agent template %s: %s", template_id, exc
                    )
                    skipped[str(template_id)] = str(exc)
                    continue
            templates.append(payload)
    return templates, skipped


async def _with_a2a_network_policy(
    handler: DBHandler, payload: dict[str, Any], network_policy: dict[str, bool] | None = None,
) -> dict[str, Any]:
    from manager_server.core.template.a2a_discovery_settings import A2ADiscoverySettingsService

    if network_policy is None:
        network_policy = (await A2ADiscoverySettingsService(handler).get()).model_dump()
    return {**payload, "data": {**(payload.get("data") or {}), "network_policy": network_policy}}


async def sync_referenced_templates_to_gateway(
    handler: DBHandler,
    cluster_id: str,
) -> dict[str, dict[str, Any]]:
    """将某 Gateway 引用的全部模板类型 bulk 同步到 Config Receiver。"""
    jid = str(cluster_id or "").strip()
    if not jid:
        raise ValueError("cluster_id is required")

    results: dict[str, dict[str, Any]] = {}
    for kind in TEMPLATE_KIND_ORDER:
        normalized = _normalize_kind(kind)
        referenced_ids = await collect_referenced_template_ids_for_gateway(handler, jid, normalized)
        templates, skipped = await _build_sync_payloads(
            handler, normalized, referenced_ids, cluster_id=jid
        )
        result = await _sync_templates_on_gateway(jid, normalized, templates)
        if skipped:
            # 记录解析失败的模板，避免网关缺模板仍返回成功。
            result = {**result, "failed": skipped, "success_flag": False}
        results[kind] = result
    return results


async def _validate_react_templates_resolvable(
    handler: DBHandler, react_ids: set[str], owner: str
) -> None:
    """校验引用的 react 模板可解析，避免 Agent 模板带着悬空 template_ref 下发网关。"""
    for item_id in sorted(react_ids):
        react_row = await handler.get(
            REACT_TEMPLATE_TABLE_DEF.table_name, {"template_id": item_id}
        )
        if react_row is None:
            raise ValueError(f"react template {item_id} referenced by {owner} not found")
        data = getattr(react_row, "data", None)
        if not isinstance(data, dict):
            raise ValueError(f"react template {item_id} data is null or not a dict")
        try:
            await resolve_react_body_models(handler, data)
        except ValueError as exc:
            raise ValueError(
                f"react template {item_id} referenced by {owner} unresolvable: {exc}"
            ) from exc


async def update_template_on_referencing_gateways(
    handler: DBHandler,
    kind: str,
    template_id: str,
    updates: dict[str, Any],
    *,
    network_policy: dict[str, bool] | None = None,
    continue_on_error: bool = False,
    agent_client_overrides: dict | None = None,
) -> None:
    """向引用了该模板的可达 Gateway PATCH 更新。

    Agent 模板若变更 ``template_ref``，额外对每个引用实例做嵌套普通模板增量同步。
    """
    normalized = _normalize_kind(kind)
    tid = str(template_id or "").strip()
    if not tid:
        return
    if normalized == "a2a_outbound_templates":
        if "data" not in updates:
            row = await handler.get(A2A_OUTBOUND_TEMPLATE_TABLE_DEF.table_name, {"template_id": tid})
            updates = {**updates, "data": getattr(row, "data", None)}
        updates = await _with_a2a_network_policy(handler, updates, network_policy)

    # react 模板下发用「已解析模型」的 body；此处不原地改 updates，保证调用方落库仍存
    # model_template_id（引用），仅在本次推送里内联 model/model_client。
    push_updates = updates
    if normalized == "react_templates" and isinstance(updates.get("body"), dict):
        try:
            resolved_body = await resolve_react_body_models(handler, updates["body"])
        except ValueError as exc:
            # 解析失败（如 model_template_id 指向已删除的模型模板）时遵循 continue_on_error：
            # 仅记日志并跳过本次推送（resync 场景），否则向上抛出让调用方感知，不绕过该开关。
            if continue_on_error:
                logger.warning(
                    "[push_template] react body resolve failed template_id=%s: %s", tid, exc
                )
                return
            raise
        push_updates = {**updates, "body": resolved_body}

    reachable = set(await _referencing_reachable_jids(handler, normalized, tid))
    all_refs = await collect_referenced_cluster_ids_for_template(handler, tid, normalized)

    old_template_ref: Any | None = None
    new_template_ref = updates.get("template_ref")
    if (
        normalized == AGENT_TEMPLATES_KIND
        and "template_ref" in updates
        and new_template_ref is not None
    ):
        existing = await handler.get(AGENT_TEMPLATE_TABLE_DEF.table_name, {"template_id": tid})
        old_template_ref = read_template_ref_from_row(existing) if existing is not None else {}

    if old_template_ref is not None:
        # Agent 模板下发前校验其新 template_ref 引用的全部 react 模板可解析（不限新增）：
        # 网关 PATCH 会写入完整 template_ref，任一 react 引用悬空都会造成运行期失败。
        # 校验失败时与上方 react body 解析失败同语义：continue_on_error 则跳过本次推送，
        # 否则向上抛出让调用方感知（此时网关仍持有旧配置，可通过重试推送收敛）。
        react_pairs = slot_template_pairs_from_template_ref(new_template_ref)
        react_ids = {i for slot, i in react_pairs if slot == REACT_SLOT}
        try:
            await _validate_react_templates_resolvable(handler, react_ids, f"agent template {tid}")
        except ValueError as exc:
            if continue_on_error:
                logger.warning(
                    "[push_template] skip agent template %s: %s", tid, exc
                )
                return
            raise

    errors: list[Exception] = []
    for jid in sorted(all_refs):
        if jid not in reachable:
            logger.info(
                "[push_template] skip unreachable gateway cluster_id=%s "
                "kind=%s action=update template_id=%s",
                jid,
                normalized,
                tid,
            )
            continue
        added_pairs: set[tuple[str, str]] = set()
        removed_pairs: set[tuple[str, str]] = set()
        if old_template_ref is not None:
            old_pairs = slot_template_pairs_from_template_ref(old_template_ref)
            new_pairs = slot_template_pairs_from_template_ref(new_template_ref)
            added_pairs = new_pairs - old_pairs
            removed_pairs = old_pairs - new_pairs
            # Create newly referenced dependencies before the Agent starts using them.
            await _apply_slot_pair_delta(
                handler,
                jid,
                added=added_pairs,
                removed=set(),
            )
        try:
            gateway_updates = push_updates
            if normalized == AGENT_TEMPLATES_KIND and "data" in updates:
                from manager_server.core.agent_definition.keycloak_client import gateway_agent_data

                gateway_updates = {**push_updates, "data": await gateway_agent_data(
                    handler, tid, updates["data"], cluster_id=jid, overrides=agent_client_overrides,
                )}
            await _update_template_on_gateway(jid, normalized, tid, gateway_updates)
        except Exception as exc:
            # The Manager row is still unchanged. Roll back the provisional dependency
            # references so a retry cannot double-count them.
            if added_pairs:
                await _apply_slot_pair_delta(
                    handler,
                    jid,
                    added=set(),
                    removed=added_pairs,
                )
            if continue_on_error:
                if normalized == AGENT_TEMPLATES_KIND:
                    logger.warning("Agent template sync failed gateway=%s template_id=%s error_type=%s",
                                   jid, tid, type(exc).__name__)
                else:
                    logger.exception("Template sync failed gateway=%s kind=%s template_id=%s", jid, normalized, tid)
                errors.append(exc)
                continue
            raise
        if old_template_ref is not None:
            # Remove stale dependencies only after the Agent no longer references them.
            await _apply_slot_pair_delta(
                handler,
                jid,
                added=set(),
                removed=removed_pairs,
            )

    if errors:
        raise errors[0]


async def delete_template_on_referencing_gateways(
    handler: DBHandler,
    kind: str,
    template_id: str,
) -> None:
    """向引用了该模板的可达 Gateway DELETE 模板。"""
    normalized = _normalize_kind(kind)
    tid = str(template_id or "").strip()
    if not tid:
        return
    reachable = set(await _referencing_reachable_jids(handler, normalized, tid))
    all_refs = await collect_referenced_cluster_ids_for_template(handler, tid, normalized)
    for jid in sorted(all_refs):
        if jid not in reachable:
            logger.info(
                "[push_template] skip unreachable gateway cluster_id=%s "
                "kind=%s action=delete template_id=%s",
                jid,
                normalized,
                tid,
            )
            continue
        await _delete_template_on_gateway(jid, normalized, tid)


def _ref_pk(cluster_id: str, slot: str, template_id: str) -> dict[str, str]:
    return {
        "cluster_id": cluster_id,
        "slot": slot,
        "template_id": template_id,
    }


async def _adjust_ref_count(
    handler: DBHandler,
    cluster_id: str,
    slot: str,
    template_id: str,
    delta: int,
    *,
    now: Any,
) -> None:
    if delta == 0:
        return
    pk = _ref_pk(cluster_id, slot, template_id)
    row = await handler.get(_JID_TEMPLATE_REF_TABLE, pk)
    if delta > 0:
        if row is None:
            await handler.create(
                _JID_TEMPLATE_REF_TABLE,
                {
                    **pk,
                    "ref_count": delta,
                    "data": None,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            return
        await handler.update(
            _JID_TEMPLATE_REF_TABLE,
            pk,
            {
                "ref_count": int(getattr(row, "ref_count", 0) or 0) + delta,
                "updated_at": now,
            },
        )
        return

    if row is None:
        return
    new_count = int(getattr(row, "ref_count", 0) or 0) + delta
    if new_count <= 0:
        await handler.delete(_JID_TEMPLATE_REF_TABLE, pk)
        return
    await handler.update(
        _JID_TEMPLATE_REF_TABLE,
        pk,
        {"ref_count": new_count, "updated_at": now},
    )


async def _snapshot_template_totals(
    handler: DBHandler,
    cluster_id: str,
    template_ids: set[str],
) -> dict[str, int]:
    totals: dict[str, int] = dict.fromkeys(template_ids, 0)
    if not totals:
        return totals
    rows = await handler.list_records(
        _JID_TEMPLATE_REF_TABLE,
        {"cluster_id": cluster_id},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    for row in rows:
        tid = str(getattr(row, "template_id", "") or "").strip()
        if tid not in totals:
            continue
        count = int(getattr(row, "ref_count", 0) or 0)
        if count > 0:
            totals[tid] += count
    return totals


async def _desired_a2a_outbound_ids(handler: DBHandler, policy_ids: set[str]) -> set[str]:
    agent_rows = await handler.list_records(
        A2A_OUTBOUND_TEMPLATE_TABLE_DEF.table_name, {}, limit=_LIST_ALL_CAP, offset=0
    )
    all_ids = {str(getattr(row, "template_id", "")) for row in agent_rows}
    desired: set[str] = set()
    for policy_id in policy_ids:
        policy = await handler.get(
            A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF.table_name, {"policy_id": policy_id}
        )
        if policy is None or not bool(getattr(policy, "enabled", False)):
            continue
        members = _id_set(getattr(policy, "member_template_ids", None))
        desired.update(members if getattr(policy, "mode", "") == "allowlist" else all_ids - members)
    return desired


async def _reconcile_a2a_projection(
    handler: DBHandler,
    cluster_id: str,
    *,
    added: set[tuple[str, str]],
    removed: set[tuple[str, str]],
) -> None:
    if not any(slot == A2A_ACCESS_POLICY_SLOT for slot, _ in added | removed):
        return
    rows = await handler.list_records(
        _JID_TEMPLATE_REF_TABLE,
        {"cluster_id": cluster_id},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    policy_counts: Counter[str] = Counter()
    current: set[str] = set()
    for row in rows:
        slot = str(getattr(row, "slot", "") or "")
        tid = str(getattr(row, "template_id", "") or "")
        if slot == A2A_ACCESS_POLICY_SLOT:
            policy_counts[tid] += int(getattr(row, "ref_count", 0) or 0)
        elif slot == _A2A_OUTBOUND_PROJECTION_SLOT:
            current.add(tid)
    for slot, tid in added:
        if slot == A2A_ACCESS_POLICY_SLOT:
            policy_counts[tid] += 1
    for slot, tid in removed:
        if slot == A2A_ACCESS_POLICY_SLOT:
            policy_counts[tid] -= 1
    desired = await _desired_a2a_outbound_ids(
        handler, {tid for tid, count in policy_counts.items() if count > 0}
    )
    now = utc_now()
    for tid in sorted(desired - current):
        payloads, _ = await _build_sync_payloads(handler, "a2a_outbound_templates", {tid})
        if payloads:
            await _create_template_on_gateway(cluster_id, "a2a_outbound_templates", payloads[0])
            await _adjust_ref_count(
                handler, cluster_id, _A2A_OUTBOUND_PROJECTION_SLOT, tid, 1, now=now
            )
    for tid in sorted(current - desired):
        await _delete_template_on_gateway(cluster_id, "a2a_outbound_templates", tid)
        await _adjust_ref_count(
            handler, cluster_id, _A2A_OUTBOUND_PROJECTION_SLOT, tid, -1, now=now
        )


async def _resolve_template_kind(handler: DBHandler, template_id: str) -> str | None:
    """解析嵌套普通模板的 kind（不含 agent_templates）。"""
    for kind in ORDINARY_TEMPLATE_KIND_ORDER:
        spec = TEMPLATE_KIND_SPECS[kind]
        row = await handler.get(spec.table_name, {spec.id_field: template_id})
        if row is not None:
            return kind
    return None


async def _apply_slot_pair_delta(
    handler: DBHandler,
    cluster_id: str,
    *,
    added: set[tuple[str, str]],
    removed: set[tuple[str, str]],
    skip_runtime_update: bool = False,
) -> None:
    """按合计引用数差异向 Gateway 增量 create / delete，成功后更新 ``jid_template_ref``。

    Gateway 推送置于 Manager 引用计数更新之前：若推送失败则引用计数不变，重试时仍会
    触发 create/delete，避免「Manager 已记账、Gateway 缺模板」的不一致。
    """
    _ = skip_runtime_update
    jid = str(cluster_id or "").strip()
    if not jid or (not added and not removed):
        return

    added = {pair for pair in added if pair[0] in _INDEXED_TEMPLATE_REF_SLOTS}
    removed = {pair for pair in removed if pair[0] in _INDEXED_TEMPLATE_REF_SLOTS}
    affected_template_ids = {tid for _, tid in added | removed}
    if not affected_template_ids:
        return
    await _reconcile_a2a_projection(handler, jid, added=added, removed=removed)
    before_totals = await _snapshot_template_totals(handler, jid, affected_template_ids)

    tid_delta: Counter[str] = Counter()
    for _, tid in added:
        tid_delta[tid] += 1
    for _, tid in removed:
        tid_delta[tid] -= 1

    # 先解析全部载荷（含 react body 模型解析）：解析失败的模板仅告警并跳过（不创建、
    # 不更新其引用计数，留给重试触发），其余模板照常增删与计数——一处失败不应阻断整批引用变更。
    actions: list[tuple[str, str, dict[str, Any] | None]] = []
    skip_ref_tids: set[str] = set()
    for tid in sorted(affected_template_ids):
        before = before_totals[tid]
        after = before + tid_delta[tid]
        kind = await _resolve_template_kind(handler, tid)
        if kind is None:
            continue
        if before <= 0 < after:
            payloads, skipped = await _build_sync_payloads(handler, kind, {tid})
            if skipped:
                logger.warning(
                    "[push_template] skip unresolvable template(s) on slot delta: %s",
                    "; ".join(f"{tid}({err})" for tid, err in sorted(skipped.items())),
                )
                skip_ref_tids.add(tid)
                continue
            if not payloads:
                continue
            actions.append((tid, kind, payloads[0]))
        elif before > 0 >= after:
            actions.append((tid, kind, None))

    # 解析成功的模板统一做网关增删。
    for tid, kind, payload in actions:
        if payload is None:
            await _delete_template_on_gateway(jid, kind, tid)
        else:
            await _create_template_on_gateway(jid, kind, payload)

    now = utc_now()
    for slot, tid in removed:
        if tid in skip_ref_tids:
            continue
        await _adjust_ref_count(handler, jid, slot, tid, -1, now=now)
    for slot, tid in added:
        if tid in skip_ref_tids:
            continue
        await _adjust_ref_count(handler, jid, slot, tid, 1, now=now)


async def sync_gateway_templates_after_template_ref_change(
    handler: DBHandler,
    cluster_id: str,
    *,
    old_template_ref: Any,
    new_template_ref: Any,
    skip_runtime_update: bool = False,
) -> None:
    old_pairs = slot_template_pairs_from_template_ref(old_template_ref)
    new_pairs = slot_template_pairs_from_template_ref(new_template_ref)
    await _apply_slot_pair_delta(
        handler,
        cluster_id,
        added=new_pairs - old_pairs,
        removed=old_pairs - new_pairs,
        skip_runtime_update=skip_runtime_update,
    )


async def rebuild_jid_template_ref_for_gateway(
    handler: DBHandler,
    cluster_id: str,
) -> None:
    """从 Agent / Service 资源引用重建某实例的 ``jid_template_ref`` 索引。

    Gateway 普通模板槽位与 Runtime ``service_config`` 槽位同表共存。
    """
    jid = str(cluster_id or "").strip()
    if not jid:
        return

    existing = await handler.list_records(
        _JID_TEMPLATE_REF_TABLE,
        {"cluster_id": jid},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    for row in existing:
        await handler.delete(
            _JID_TEMPLATE_REF_TABLE,
            _ref_pk(
                jid,
                str(getattr(row, "slot", "") or ""),
                str(getattr(row, "template_id", "") or ""),
            ),
        )

    counter = await _count_slot_pairs_for_gateway(handler, jid)
    now = utc_now()
    for (slot, template_id), ref_count in sorted(counter.items()):
        if ref_count <= 0 or (
            slot != SERVICE_CONFIG_SLOT and slot not in _INDEXED_TEMPLATE_REF_SLOTS
        ):
            continue
        await handler.create(
            _JID_TEMPLATE_REF_TABLE,
            {
                "cluster_id": jid,
                "slot": slot,
                "template_id": template_id,
                "ref_count": ref_count,
                "data": None,
                "created_at": now,
                "updated_at": now,
            },
        )
    policy_ids = {
        template_id
        for (slot, template_id), ref_count in counter.items()
        if slot == A2A_ACCESS_POLICY_SLOT and ref_count > 0
    }
    for template_id in sorted(await _desired_a2a_outbound_ids(handler, policy_ids)):
        await handler.create(
            _JID_TEMPLATE_REF_TABLE,
            {
                "cluster_id": jid,
                "slot": _A2A_OUTBOUND_PROJECTION_SLOT,
                "template_id": template_id,
                "ref_count": 1,
                "data": None,
                "created_at": now,
                "updated_at": now,
            },
        )


async def collect_cluster_ids_referencing_template(
    handler: DBHandler,
    template_id: str,
    *,
    slot_keys: frozenset[str],
) -> set[str]:
    """从 ``jid_template_ref`` 查找引用指定 ``template_id`` 的 Gateway。"""
    tid = str(template_id or "").strip()
    if not tid:
        return set()
    rows = await _list_active_jid_template_ref_rows(handler, tid, slot_keys=slot_keys)
    jids: set[str] = set()
    for row in rows:
        jid = str(getattr(row, "cluster_id", "") or "").strip()
        if jid:
            jids.add(jid)
    return jids


async def count_config_effective_policy_references_for_template(
    handler: DBHandler,
    template_id: str,
    kind: str,
) -> int:
    """统计对指定 ``template_id`` 的引用条数。

    普通模板：Agent 资源 ``template_ref`` / ``jid_template_ref``。
    Agent 模板：``instance_agent_resource`` 绑定数。
    """
    normalized = _normalize_kind(kind)
    if normalized == AGENT_TEMPLATES_KIND:
        return await _count_agent_template_resource_references(handler, template_id)

    lookup = await _resolve_template_ref_lookup(handler, template_id, normalized)
    if lookup is None:
        return 0
    tid, slot_keys, use_index = lookup
    if use_index:
        rows = await _list_active_jid_template_ref_rows(handler, tid, slot_keys=slot_keys)
        return sum(int(getattr(row, "ref_count", 0) or 0) for row in rows)
    _, count = await _scan_agent_resource_references_for_template(handler, tid, slot_keys=slot_keys)
    return count


async def ensure_referenced_templates_on_gateway(
    handler: DBHandler,
    cluster_id: str,
    template_ref: Any,
) -> None:
    """确保 ``template_ref`` 中的普通模板已存在于 Gateway（不调整引用计数）。"""
    pairs = slot_template_pairs_from_template_ref(template_ref)
    if not pairs:
        return
    if any(slot == A2A_ACCESS_POLICY_SLOT for slot, _ in pairs):
        await _reconcile_a2a_projection(handler, cluster_id, added=pairs, removed=pairs)
    by_kind: dict[str, set[str]] = {}
    for _slot, tid in pairs:
        kind = await _resolve_template_kind(handler, tid)
        if kind is None:
            continue
        by_kind.setdefault(kind, set()).add(tid)
    for kind, template_ids in sorted(by_kind.items()):
        payloads, skipped = await _build_sync_payloads(handler, kind, template_ids)
        if skipped:
            # 解析失败必须上抛：否则引用方会以悬空 template 引用被继续下发，
            # 且 push_agent_resources_sync_to_gateway 的 failed_templates 记账
            # 依赖本函数对依赖模板失败抛 ValueError，吞掉会让「网关缺模板却报成功」。
            # 上层按模板/资源粒度捕获，单点失败不会阻断同批其余资源下发。
            raise ValueError(
                "unresolvable template reference(s) on ensure: "
                + "; ".join(f"{tid}({err})" for tid, err in sorted(skipped.items()))
            )
        for tmpl in payloads:
            await _create_template_on_gateway(cluster_id, kind, tmpl)


async def reconcile_a2a_projection_on_referencing_gateways(
    handler: DBHandler, policy_id: str
) -> None:
    jids = await _referencing_reachable_jids(handler, "a2a_access_policies", policy_id)
    pair = {(A2A_ACCESS_POLICY_SLOT, policy_id)}
    for jid in jids:
        await _reconcile_a2a_projection(handler, jid, added=pair, removed=pair)


async def sync_new_a2a_outbound_to_gateways(handler: DBHandler, template_id: str) -> None:
    rows = await handler.list_records(
        _JID_TEMPLATE_REF_TABLE,
        {"slot": A2A_ACCESS_POLICY_SLOT},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    reachable = await _reachable_gateway_cluster_ids(handler)
    cluster_ids = {str(getattr(row, "cluster_id", "")) for row in rows}
    for jid in sorted(cluster_ids & reachable):
        pair_ids: set[str] = set()
        for row in rows:
            if str(getattr(row, "cluster_id", "")) != jid:
                continue
            if int(getattr(row, "ref_count", 0) or 0) <= 0:
                continue
            pair_ids.add(str(getattr(row, "template_id", "")))
        if not pair_ids or template_id not in await _desired_a2a_outbound_ids(handler, pair_ids):
            continue
        await _reconcile_a2a_projection(
            handler,
            jid,
            added={(A2A_ACCESS_POLICY_SLOT, next(iter(pair_ids)))},
            removed={(A2A_ACCESS_POLICY_SLOT, next(iter(pair_ids)))},
        )


async def upsert_agent_template_on_gateway(
    handler: DBHandler,
    cluster_id: str,
    template_id: str,
    *,
    runtime_resources: list | None = None,
) -> None:
    """将单个 agent 模板 POST 到 Gateway（create/upsert 语义）。"""
    tid = str(template_id or "").strip()
    if not tid:
        raise ValueError("template_id is required")
    payloads, skipped = await _build_sync_payloads(
        handler, AGENT_TEMPLATES_KIND, {tid}, cluster_id=cluster_id,
        runtime_resources=runtime_resources,
    )
    if not payloads:
        if skipped:
            raise ValueError(
                f"agent template {tid} skipped: "
                + "; ".join(f"{k}({v})" for k, v in sorted(skipped.items()))
            )
        raise ValueError(f"agent_template not found: {tid}")
    await _create_template_on_gateway(cluster_id, AGENT_TEMPLATES_KIND, payloads[0])


async def delete_agent_template_on_gateway(
    cluster_id: str,
    template_id: str,
) -> None:
    """从 Gateway 删除单个 agent 模板。"""
    await _delete_template_on_gateway(cluster_id, AGENT_TEMPLATES_KIND, template_id)


async def assert_template_not_referenced(
    handler: DBHandler,
    template_id: str,
    kind: str,
    *,
    action: str = "delete",
) -> None:
    """删除/禁用模板前校验：若仍被 Agent 配置模板引用则拒绝。"""
    from manager_server.core.template.errors import TemplateInUseError

    ref_count = await count_config_effective_policy_references_for_template(
        handler,
        template_id,
        kind,
    )
    if ref_count > 0:
        raise TemplateInUseError(
            "agent_templates_referenced",
            ref_count,
            f"cannot {action} template: {ref_count} template "
            "reference(s) exist, remove references from agent templates first",
        )


async def resync_react_templates_referencing_model(
    handler: DBHandler,
    model_template_id: str,
) -> None:
    """模型模板更新后，重推引用了它的 react 模板（解析出最新 model/model_client 内联推送）。

    失败只记日志，不阻断模型模板本身的更新。
    """
    tid = str(model_template_id or "").strip()
    if not tid:
        return
    try:
        react_ids = await find_react_templates_referencing_model(handler, tid)
        for react_id in sorted(react_ids):
            row = await handler.get(
                REACT_TEMPLATE_TABLE_DEF.table_name, {"template_id": react_id}
            )
            if row is None:
                continue
            data = getattr(row, "data", None)
            if not isinstance(data, dict):
                # data 为 NULL/非 dict 时跳过：用空 body PATCH 会清空网关侧 react 配置。
                continue
            try:
                await update_template_on_referencing_gateways(
                    handler,
                    "react_templates",
                    react_id,
                    {"body": data},
                    continue_on_error=True,
                )
            except Exception as exc:
                logger.warning(
                    "[react_resync] react template %s resync after model %s update failed: %s",
                    react_id,
                    tid,
                    exc,
                )
    except Exception as exc:
        # resync 为 best-effort：扫描/取行任何异常都不应把已成功的模型更新升级为失败。
        logger.warning("[react_resync] model %s resync scan failed: %s", tid, exc)


async def assert_template_deletable(
    handler: DBHandler,
    template_id: str,
    kind: str,
) -> None:
    """删除模板前校验：若仍被 Agent 资源 / 模板引用则拒绝删除。"""
    await assert_template_not_referenced(handler, template_id, kind, action="delete")


async def count_agent_references_for_template(handler: DBHandler, template_id: str) -> int:
    """统计仍绑定指定 Agent 模板的 Agent 数（distinct ``(cluster_id, resource_id)``）。"""
    return await _count_agent_template_resource_references(handler, template_id)


async def count_agent_reference_counts(handler: DBHandler) -> dict[str, int]:
    """批量统计各 Agent 模板的 Agent 引用数，供列表页展示与前端禁用删除按钮。"""
    counts: dict[str, int] = {}
    seen: set[tuple[str, str, str]] = set()
    rows = await handler.list_records(
        INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name,
        {},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    for row in rows:
        tid = str(getattr(row, "ref_template_id", "") or "").strip()
        jid = str(getattr(row, "cluster_id", "") or "").strip()
        rid = str(getattr(row, "resource_id", "") or "").strip()
        if not tid or not jid or not rid:
            continue
        key = (tid, jid, rid)
        if key in seen:
            continue
        seen.add(key)
        counts[tid] = counts.get(tid, 0) + 1
    return counts


async def assert_agent_template_deletable(handler: DBHandler, template_id: str) -> None:
    """删除 Agent 模板前校验：仍被实例上的 Agent 引用时拒绝删除。"""
    from manager_server.core.template.errors import TemplateInUseError

    ref_count = await count_agent_references_for_template(handler, template_id)
    if ref_count > 0:
        raise TemplateInUseError(
            "agent_config_referenced_by_instances",
            ref_count,
            f"cannot delete template: {ref_count} agent reference(s) exist, "
            "remove references from agent first",
        )


__all__ = (
    "AGENT_TEMPLATES_KIND",
    "ORDINARY_TEMPLATE_KIND_ORDER",
    "TEMPLATE_KIND_ORDER",
    "TEMPLATE_KIND_SPECS",
    "assert_agent_template_deletable",
    "assert_template_deletable",
    "assert_template_not_referenced",
    "count_agent_reference_counts",
    "count_agent_references_for_template",
    "count_agent_template_reference_counts",
    "count_config_effective_policy_references_for_template",
    "delete_agent_template_on_gateway",
    "delete_template_on_referencing_gateways",
    "ensure_referenced_templates_on_gateway",
    "rebuild_jid_template_ref_for_gateway",
    "reconcile_a2a_projection_on_referencing_gateways",
    "resync_react_templates_referencing_model",
    "slot_template_pairs_from_template_ref",
    "sync_gateway_templates_after_template_ref_change",
    "sync_new_a2a_outbound_to_gateways",
    "sync_referenced_templates_to_gateway",
    "update_template_on_referencing_gateways",
    "upsert_agent_template_on_gateway",
)
