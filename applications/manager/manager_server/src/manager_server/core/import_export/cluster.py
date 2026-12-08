from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.sqlalchemy_handler import SQLAlchemyHandler
from sqlalchemy import insert, update

from manager_server.core.application_config.content_masking_config import _normalize_rules
from manager_server.core.instance.instance_service import _find_config_host_conflict, _public_instance_data
from manager_server.core.quota.workspace_quota_policy import (
    APPROVAL_POLICY_PRIORITY,
    SOURCE_APPROVAL,
    _require_percents,
)
from manager_server.core.template.extension_config_template import _validate_hook_config
from manager_server.core.template.model_template import MODEL_TEMPLATE_STORED_RETRY_COUNT
from manager_server.core.template.push_template_to_gateway import (
    rebuild_jid_template_ref_for_gateway,
    slot_template_pairs_from_template_ref,
)
from manager_server.core.template.source_config_template import (
    _assert_explicit_display_name,
    _assert_plaza_display_name_unique,
    _display_name_key,
    effective_plaza_display_name,
)
from manager_server.core.user_console.agent_identity import try_build_agent_identity
from manager_server.core.template.compressor_model_resolver import (
    extract_react_model_template_ids,
)
from manager_server.infrastructure.config import settings
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.match_expr import (
    WORKSPACE_QUOTA_MATCH_NAMES,
    canonicalize_match_expr,
    iter_equality_binds,
    validate_match_expr,
)
from manager_server.infrastructure.utils import utc_now
from manager_server.models.agent_definition_models import AGENT_DEFINITION_TABLE_DEF
from manager_server.models.application_config_models import (
    _MEMORY_CONFIG_TABLE_DEF,
    _TASK_MEMORY_CONFIG_TABLE_DEF,
    AUDIT_LOG_CONFIG_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    LOG_MASKING_RULE_TABLE_DEF,
    LOGGING_CONFIG_TABLE_DEF,
    USER_PREFERENCE_DEFAULT_TABLE_DEF,
)
from manager_server.models.instance_access_models import INSTANCE_GRANT_TABLE_DEF
from manager_server.models.instance_models import INSTANCE_INFO_TABLE_DEF
from manager_server.models.instance_resource_models import (
    INSTANCE_AGENT_RESOURCE_TABLE_DEF,
    INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
)
from manager_server.models.quota_models import (
    TEAM_QUOTA_POLICY_TABLE_DEF,
    TEAM_SWARMFLOW_POLICY_TABLE_DEF,
    WORKSPACE_QUOTA_POLICY_TABLE_DEF,
)
from manager_server.models.template_models import (
    A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
    A2A_DISCOVERY_SETTINGS_TABLE_DEF,
    A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
    ADVANCED_CONFIG_TEMPLATE_TABLE_DEF,
    A2UI_TEMPLATE_TABLE_DEF,
    RECOMMENDATION_TEMPLATE_TABLE_DEF,
    AGENT_TEMPLATE_TABLE_DEF,
    EMBEDDING_TEMPLATE_TABLE_DEF,
    EXECUTION_GUARD_TEMPLATE_TABLE_DEF,
    EXPERT_PACKAGE_TEMPLATE_TABLE_DEF,
    EXTENSION_CONFIG_TEMPLATE_TABLE_DEF,
    MCP_TEMPLATE_TABLE_DEF,
    MODEL_TEMPLATE_TABLE_DEF,
    PERMISSIONS_TEMPLATE_TABLE_DEF,
    REACT_TEMPLATE_TABLE_DEF,
    SERVICE_CONFIG_CONTAINER_TABLE_DEF,
    SERVICE_CONFIG_CONTAINER_RESTART_POLICY_COLUMN,
    SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN,
    SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
    SKILL_PREBUILT_TEMPLATE_TABLE_DEF,
    SOURCE_CONFIG_TEMPLATE_TABLE_DEF,
)
from manager_server.schemas.a2ui_fields import (
    normalize_a2ui_protocol_version,
    validate_a2ui_data,
)
from manager_server.schemas.recommendation_fields import (
    normalize_recommendation_model,
    validate_recommendation_data,
)
from manager_server.schemas.advanced_config_fields import validate_advanced_config_data
from manager_server.schemas.agent_definition_schemas import AgentDefinitionCreateBody
from manager_server.schemas.execution_guard_body import validate_execution_guard_body
from manager_server.schemas.quota_schemas import (
    TeamQuotaPolicyUpsertBody,
    TeamSwarmflowPolicyUpsertBody,
    WorkspaceQuotaPolicyCreateBody,
)
from manager_server.schemas.template_schemas import (
    A2AAccessPolicyTemplateCreateBody,
    A2uiTemplateCreateBody,
    RecommendationTemplateCreateBody,
    AdvancedConfigTemplateCreateBody,
    AgentTemplateCreateBody,
    EmbeddingTemplateCreateBody,
    ExecutionGuardTemplateCreateBody,
    ExpertPackageTemplateCreateBody,
    ExtensionConfigTemplateCreateBody,
    HookConfig,
    McpTemplateCreateBody,
    ModelTemplateCreateBody,
    PermissionsTemplateCreateBody,
    ReactTemplateCreateBody,
    ServiceConfigTemplateCreateBody,
    SkillPrebuiltTemplateCreateBody,
    SourceConfigTemplateCreateBody,
)

from .registry import (
    IdentityServiceUnavailableError,
    ImportExportContext,
    SheetData,
    WorkbookData,
    adapter_registry,
)
from .roles import (
    apply_role_rows,
    collect_roles_for_users,
    decode_role_sheets,
    role_preflight_actions,
)
from .workbook import SENSITIVE_REDACTED

logger = get_logger(__name__)

_AUDIT_FIELDS = {"id", "created_at", "updated_at", "created_by", "updated_by", "granted_by"}
_INSTANCE_RUNTIME_FIELDS = {
    "gateway_status",
    "gateway_last_alive",
    "runtime_status",
    "runtime_last_alive",
    "user_web_status",
    "user_web_last_alive",
}
_A2A_RUNTIME_FIELDS = {
    "pending_revision",
    "last_checked_at",
    "last_error_code",
    "last_error_summary",
    "card_revision",
}
_SENSITIVE_KEY = re.compile(
    r"(?:api[_-]?key|token|secret|password|credential|authorization|cookie|private[_-]?key|kubeconfig)$",
    re.IGNORECASE,
)
_PATH_TOKEN = re.compile(r'(?:^|\.)([^.\[\]]+)|\[(\d+)\]|\[("(?:[^"\\]|\\.)*")\]')


@dataclass(frozen=True, slots=True)
class TableSpec:
    sheet: str
    table_def: Any
    unique: tuple[str, ...]
    excluded: frozenset[str] = frozenset()

    @property
    def table(self) -> str:
        return self.table_def.table_name


TABLE_SPECS: tuple[TableSpec, ...] = (
    TableSpec(
        "01_Cluster",
        INSTANCE_INFO_TABLE_DEF,
        ("cluster_id",),
        frozenset(_INSTANCE_RUNTIME_FIELDS),
    ),
    TableSpec(
        "04_InstanceGrants",
        INSTANCE_GRANT_TABLE_DEF,
        ("cluster_id", "subject_type", "subject_id"),
    ),
    TableSpec(
        "05_AgentResources",
        INSTANCE_AGENT_RESOURCE_TABLE_DEF,
        ("resource_id",),
        frozenset({"match_expr"}),
    ),
    TableSpec(
        "06_RuntimeResources",
        INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
        ("resource_id",),
        frozenset({"match_expr"}),
    ),
    TableSpec("08_LogRedactionRules", LOG_MASKING_RULE_TABLE_DEF, ("cluster_id", "rule_id")),
    TableSpec("35_WorkspaceQuotaPolicies", WORKSPACE_QUOTA_POLICY_TABLE_DEF, ("policy_id",)),
    TableSpec("36_TeamQuotaPolicies", TEAM_QUOTA_POLICY_TABLE_DEF, ("policy_id",)),
    TableSpec("37_TeamSwarmflowPolicies", TEAM_SWARMFLOW_POLICY_TABLE_DEF, ("policy_id",)),
    TableSpec(
        "10_AgentTemplates",
        AGENT_TEMPLATE_TABLE_DEF,
        ("template_id",),
        frozenset({"template_ref"}),
    ),
    TableSpec(
        "12_ModelTemplates",
        MODEL_TEMPLATE_TABLE_DEF,
        ("template_id",),
        frozenset({"model_type"}),
    ),
    TableSpec(
        "13_EmbeddingTemplates",
        EMBEDDING_TEMPLATE_TABLE_DEF,
        ("template_id",),
    ),
    TableSpec("14_SkillTemplates", SKILL_PREBUILT_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("29_ExpertPackageTemplates", EXPERT_PACKAGE_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("15_ExtensionTemplates", EXTENSION_CONFIG_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("16_MCPTemplates", MCP_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("17_PermissionTemplates", PERMISSIONS_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("35_ReactTemplates", REACT_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("18_A2ASettings", A2A_DISCOVERY_SETTINGS_TABLE_DEF, ("settings_id",)),
    TableSpec(
        "19_A2AAgents",
        A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
        ("template_id",),
        frozenset(_A2A_RUNTIME_FIELDS),
    ),
    TableSpec(
        "20_A2APolicies",
        A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
        ("policy_id",),
        frozenset({"member_template_ids"}),
    ),
    TableSpec("23_ExecutionGuards", EXECUTION_GUARD_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("24_AdvancedConfigs", ADVANCED_CONFIG_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("25_SourceConfigs", SOURCE_CONFIG_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("27_A2uiConfigs", A2UI_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec("28_RecommendationConfigs", RECOMMENDATION_TEMPLATE_TABLE_DEF, ("template_id",)),
    TableSpec(
        "26_AgentDefinitions",
        AGENT_DEFINITION_TABLE_DEF,
        ("agent_id",),
        frozenset(
            column.name
            for column in AGENT_DEFINITION_TABLE_DEF.columns
            if column.name not in {"agent_id", *AgentDefinitionCreateBody.model_fields}
        ),
    ),
    TableSpec(
        "30_RuntimeTemplates",
        SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
        ("template_id",),
        frozenset({
            "main_container_id", "sidecar_container_ids",
            SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN, "volumes",
        }),
    ),
    TableSpec(
        "33_ContainerTemplates",
        SERVICE_CONFIG_CONTAINER_TABLE_DEF,
        ("container_id",),
        frozenset({"ports", "env", "env_from", "volume_mounts", "command", "args"}),
    ),
)

SETTINGS_DEFS = (
    LOGGING_CONFIG_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    USER_PREFERENCE_DEFAULT_TABLE_DEF,
    _TASK_MEMORY_CONFIG_TABLE_DEF,
    _MEMORY_CONFIG_TABLE_DEF,
    AUDIT_LOG_CONFIG_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
)

SPEC_BY_TABLE = {spec.table: spec for spec in TABLE_SPECS}
SPEC_BY_SHEET = {spec.sheet: spec for spec in TABLE_SPECS}
_OPTIONAL_CLUSTER_TABLES = {
    "execution_guard_template",
    "advanced_config_template",
    "source_config_template",
    "a2ui_template",
    "recommendation_template",
    "agent_definition",
    "workspace_quota_policy",
    "team_quota_policy",
    "team_swarmflow_policy",
}
_QUOTA_POLICY_TABLES = {"workspace_quota_policy", "team_quota_policy", "team_swarmflow_policy"}
DEF_BY_TABLE = {spec.table: spec.table_def for spec in TABLE_SPECS}
DEF_BY_TABLE.update({item.table_name: item for item in SETTINGS_DEFS})

_SLOT_TABLE = {
    "default_model": "model_template",
    "video_model": "model_template",
    "audio_model": "model_template",
    "vision_model": "model_template",
    "image_gen_model": "model_template",
    "embedding_model": "embedding_template",
    "skill_prebuilt": "skill_prebuilt_template",
    "expert_package": "expert_package_template",
    "extension_config": "extension_config_template",
    "mcp": "mcp_template",
    "permissions": "permissions_template",
    "execution_guard": "execution_guard_template",
    "advanced_config": "advanced_config_template",
    "source_config": "source_config_template",
    "a2ui": "a2ui_template",
    "recommendation": "recommendation_template",
    "react": "react_template",
    "a2a_access_policy": "a2a_access_policy_template",
}

_IMPORT_ORDER = (
    "a2a_discovery_settings",
    "model_template",
    "embedding_template",
    "skill_prebuilt_template",
    "expert_package_template",
    "extension_config_template",
    "mcp_template",
    "permissions_template",
    "execution_guard_template",
    "advanced_config_template",
    "source_config_template",
    "a2ui_template",
    "recommendation_template",
    "react_template",
    "a2a_outbound_template",
    "a2a_access_policy_template",
    "service_config_container",
    "agent_template",
    "service_config_template",
    "agent_definition",
    "instance_info",
    "instance_grant",
    "logging_config",
    "cron_policy",
    "user_preference_default",
    "task_memory_config",
    "memory_config",
    "audit_log_config",
    "content_masking_config",
    "workspace_quota_policy",
    "team_quota_policy",
    "team_swarmflow_policy",
    "log_masking_rule",
    "instance_agent_resource",
    "instance_service_resource",
)

_SHEET_NOTES = {
    "01_Cluster": "Cluster configuration only; live health status is intentionally omitted.",
    "02_Users": "Directly referenced users only. Fill initial_password only when the target user is missing.",
    "03_Organizations": "Directly referenced organizations only.",
    "22_OrganizationMembers": "Membership is restored for newly created organizations.",
    "26_AgentDefinitions": "Agent and runtime template pairs. Authentication client settings are not included.",
    "33_ContainerTemplates": "Command and args are JSON arrays so whitespace and line breaks are preserved.",
    "90_ExtraFields": "Nested configuration leaves; field_path is stable and machine-readable.",
}

_SHEET_ORDER = (
    "01_Cluster",
    "02_Users",
    "03_Organizations",
    "04_InstanceGrants",
    "05_AgentResources",
    "06_RuntimeResources",
    "07_InstanceSettings",
    "08_LogRedactionRules",
    "10_AgentTemplates",
    "11_AgentTemplateRefs",
    "12_ModelTemplates",
    "13_EmbeddingTemplates",
    "14_SkillTemplates",
    "15_ExtensionTemplates",
    "16_MCPTemplates",
    "17_PermissionTemplates",
    "18_A2ASettings",
    "19_A2AAgents",
    "20_A2APolicies",
    "21_A2APolicyMembers",
    "22_OrganizationMembers",
    "23_ExecutionGuards",
    "24_AdvancedConfigs",
    "25_SourceConfigs",
    "26_AgentDefinitions",
    "27_A2uiConfigs",
    "28_RecommendationConfigs",
    "29_ExpertPackageTemplates",
    "30_RuntimeTemplates",
    "31_RuntimeContainerBindings",
    "32_RuntimeVolumes",
    "33_ContainerTemplates",
    "34_ContainerDetails",
    "35_WorkspaceQuotaPolicies",
    "36_TeamQuotaPolicies",
    "37_TeamSwarmflowPolicies",
    "35_ReactTemplates",
    "40_Roles",
    "41_RolePermissions",
    "42_RoleAssignments",
    "90_ExtraFields",
)

_INLINE_LIST_FIELDS = {
    "instance_agent_resource": ("match_expr",),
    "instance_service_resource": ("match_expr",),
    "model_template": ("model_type",),
    "service_config_container": ("command", "args"),
}

_CREATE_SCHEMAS: dict[str, Any] = {
    "model_template": ModelTemplateCreateBody,
    "embedding_template": EmbeddingTemplateCreateBody,
    "skill_prebuilt_template": SkillPrebuiltTemplateCreateBody,
    "expert_package_template": ExpertPackageTemplateCreateBody,
    "extension_config_template": ExtensionConfigTemplateCreateBody,
    "mcp_template": McpTemplateCreateBody,
    "permissions_template": PermissionsTemplateCreateBody,
    "execution_guard_template": ExecutionGuardTemplateCreateBody,
    "advanced_config_template": AdvancedConfigTemplateCreateBody,
    "source_config_template": SourceConfigTemplateCreateBody,
    "a2ui_template": A2uiTemplateCreateBody,
    "recommendation_template": RecommendationTemplateCreateBody,
    "react_template": ReactTemplateCreateBody,
    "a2a_access_policy_template": A2AAccessPolicyTemplateCreateBody,
    "agent_template": AgentTemplateCreateBody,
    "service_config_template": ServiceConfigTemplateCreateBody,
    "agent_definition": AgentDefinitionCreateBody,
    "workspace_quota_policy": WorkspaceQuotaPolicyCreateBody,
    "team_quota_policy": TeamQuotaPolicyUpsertBody,
    "team_swarmflow_policy": TeamSwarmflowPolicyUpsertBody,
}


def _row_dict(row: Any, table_def: Any) -> dict[str, Any]:
    value = {column.name: getattr(row, column.name, None) for column in table_def.columns}
    if table_def.table_name == "instance_info":
        value["data"] = _public_instance_data(value["data"])
    if table_def.table_name == "agent_template":
        from manager_server.core.template.agent_template import public_agent_template_data

        value["data"] = public_agent_template_data(value["data"])
    return value


def _columns(table_def: Any, *, excluded: set[str] | frozenset[str] = frozenset()) -> list[Any]:
    return [
        column
        for column in table_def.columns
        if column.name not in _AUDIT_FIELDS and column.name not in excluded
    ]


def _object_id(spec: TableSpec, row: dict[str, Any]) -> str:
    return "|".join(str(row.get(key) or "") for key in spec.unique)


def _sensitive_name(name: str) -> bool:
    return bool(_SENSITIVE_KEY.search(str(name or "").strip()))


def _redact(value: Any, path: str = "", *, parent: dict[str, Any] | None = None) -> Any:
    tail = path.rsplit(".", 1)[-1].split("[", 1)[0]
    if value in (None, ""):
        return value
    if _sensitive_name(tail):
        return SENSITIVE_REDACTED
    if parent and tail == "value" and _sensitive_name(str(parent.get("name") or "")):
        return SENSITIVE_REDACTED
    if isinstance(value, dict):
        return {
            key: _redact(item, f"{path}.{key}" if path else key, parent=value)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, f"{path}[{index}]", parent=None) for index, item in enumerate(value)]
    return value


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "number"
    return "string"


def _flatten(value: Any, path: str, out: list[tuple[str, str, Any]]) -> None:
    if isinstance(value, dict):
        if not value:
            out.append((path, "object", ""))
            return
        for key, item in value.items():
            key = str(key)
            if not key or any(char in key for char in ".[]"):
                child = f"{path}[{json.dumps(key, ensure_ascii=False)}]"
            else:
                child = f"{path}.{key}" if path else key
            _flatten(item, child, out)
        return
    if isinstance(value, list):
        if not value:
            out.append((path, "array", ""))
            return
        for index, item in enumerate(value):
            _flatten(item, f"{path}[{index}]", out)
        return
    out.append((path, _value_type(value), value))


def _parse_leaf(value_type: str, value: Any) -> Any:
    kind = str(value_type or "string").strip().lower()
    if kind == "null":
        return None
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() in {"1", "true", "yes"}
    if kind == "number":
        text = str(value or "0").strip()
        return float(text) if any(char in text for char in ".eE") else int(text)
    if kind == "array":
        return []
    if kind == "object":
        return {}
    return "" if value is None else str(value)


def _path_tokens(path: str) -> list[str | int]:
    tokens: list[str | int] = []
    cursor = 0
    for match in _PATH_TOKEN.finditer(path):
        if match.start() != cursor:
            raise ValueError(f"invalid workbook field path: {path}")
        cursor = match.end()
        key, index, quoted_key = match.groups()
        if index is not None:
            tokens.append(int(index))
        elif quoted_key is not None:
            tokens.append(json.loads(quoted_key))
        else:
            tokens.append(key)
    if cursor != len(path):
        raise ValueError(f"invalid workbook field path: {path}")
    return tokens


def _set_path(root: dict[str, Any], path: str, value: Any) -> None:
    tokens = _path_tokens(path)
    if not tokens:
        return
    current: Any = root
    for index, token in enumerate(tokens[:-1]):
        next_token = tokens[index + 1]
        if isinstance(token, str):
            if token not in current or current[token] is None:
                current[token] = [] if isinstance(next_token, int) else {}
            current = current[token]
        else:
            while len(current) <= token:
                current.append(None)
            if current[token] is None:
                current[token] = [] if isinstance(next_token, int) else {}
            current = current[token]
    last = tokens[-1]
    if isinstance(last, str):
        current[last] = value
    else:
        while len(current) <= last:
            current.append(None)
        current[last] = value


def _coerce_scalar(value: Any, column: Any) -> Any:
    if value is None or value == "":
        return None
    kind = str(column.data_type).lower()
    if kind in {"boolean", "bool"}:
        return (
            value if isinstance(value, bool) else str(value).strip().lower() in {"1", "true", "yes"}
        )
    if kind in {"integer", "int", "bigint"}:
        return int(value)
    if kind in {"float", "double", "decimal", "number", "real"}:
        return float(value)
    if kind == "datetime" and isinstance(value, str):
        return datetime.fromisoformat(value)
    return value


async def _list(handler: DBHandler, table: str, filters: dict[str, Any]) -> list[Any]:
    return list(await handler.list_records(table, filters, limit=10_000, offset=0))


def _identity_base_url(public_key_url: str, fallback_url: str) -> str:
    public_key = str(public_key_url or "").strip().rstrip("/")
    suffix = "/v1/auth/public_key"
    if public_key.endswith(suffix):
        return public_key[: -len(suffix)]
    return str(fallback_url or "").strip().rstrip("/")


async def _identity_request(
    method: str, path: str, authorization: str | None, *, body: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    headers = {"Authorization": authorization} if authorization else {}
    base = _identity_base_url(settings.identity_public_key_url, settings.manager_web_idp_target)
    try:
        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            response = await client.request(method, f"{base}{path}", headers=headers, json=body)
    except httpx.RequestError as exc:
        raise IdentityServiceUnavailableError(
            "identity center is unavailable; check the service and address configuration"
        ) from exc
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        detail = response.text[:500]
        raise ValueError(f"identity center request failed ({response.status_code}): {detail}")
    value = response.json()
    return value if isinstance(value, dict) else None


def _referenced_subject_ids(
    rows_by_table: dict[str, list[dict[str, Any]]],
) -> tuple[set[str], set[str]]:
    users: set[str] = set()
    groups: set[str] = set()
    for row in rows_by_table.get("instance_grant", []):
        target = users if row.get("subject_type") == "user" else groups
        target.add(str(row.get("subject_id") or ""))
    for table in ("instance_agent_resource", "instance_service_resource", *sorted(_QUOTA_POLICY_TABLES)):
        for row in rows_by_table.get(table, []):
            for name, value in iter_equality_binds(row.get("match_expr")):
                target = users if name == "user_id" else groups
                target.add(value)
    users.discard("")
    groups.difference_update({"", "__none__"})
    return users, groups


async def _collect_rows(handler: DBHandler, cluster_id: str) -> dict[str, list[dict[str, Any]]]:
    instance = await handler.get("instance_info", {"cluster_id": cluster_id})
    if instance is None:
        raise LookupError("cluster not found")
    rows: dict[str, list[dict[str, Any]]] = {
        "instance_info": [_row_dict(instance, INSTANCE_INFO_TABLE_DEF)]
    }
    for table_def in (
        INSTANCE_GRANT_TABLE_DEF,
        INSTANCE_AGENT_RESOURCE_TABLE_DEF,
        INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
        LOG_MASKING_RULE_TABLE_DEF,
        WORKSPACE_QUOTA_POLICY_TABLE_DEF,
        TEAM_QUOTA_POLICY_TABLE_DEF,
        TEAM_SWARMFLOW_POLICY_TABLE_DEF,
        *SETTINGS_DEFS,
    ):
        table_rows = await _list(handler, table_def.table_name, {"cluster_id": cluster_id})
        rows[table_def.table_name] = [_row_dict(item, table_def) for item in table_rows]

    agent_ids = {str(item.get("ref_template_id")) for item in rows["instance_agent_resource"]}
    runtime_ids = {str(item.get("ref_template_id")) for item in rows["instance_service_resource"]}
    agent_rows = []
    template_ids: dict[str, set[str]] = {}
    for template_id in sorted(agent_ids):
        row = await handler.get("agent_template", {"template_id": template_id})
        if row is None:
            continue
        value = _row_dict(row, AGENT_TEMPLATE_TABLE_DEF)
        agent_rows.append(value)
        for slot, referenced_id in slot_template_pairs_from_template_ref(value.get("template_ref")):
            table = _SLOT_TABLE.get(slot)
            if table:
                template_ids.setdefault(table, set()).add(referenced_id)
    rows["agent_template"] = agent_rows

    for table, ids in template_ids.items():
        table_def = DEF_BY_TABLE[table]
        collected = []
        key = "policy_id" if table == "a2a_access_policy_template" else "template_id"
        for item_id in sorted(ids):
            row = await handler.get(table, {key: item_id})
            if row is not None:
                collected.append(_row_dict(row, table_def))
        rows[table] = collected

    # react / recommendation 会再引用 model_template；补收这些二层模型行，
    # 避免导出工作簿缺失仅被它们引用的模型。
    extra_model_ids: set[str] = set()
    for react_row in rows.get("react_template", []):
        data = react_row.get("data")
        if not isinstance(data, dict):
            # data 非 dict（异常数据）时无法提取模型引用，记日志避免静默漏收集模型行。
            logger.warning(
                "[export] react template %s data is not a dict; skip model collection",
                react_row.get("template_id"),
            )
            continue
        extra_model_ids.update(extract_react_model_template_ids(data))
    for rec_row in rows.get("recommendation_template", []):
        model_id = str(rec_row.get("model") or "").strip()
        if model_id:
            extra_model_ids.add(model_id)
    if extra_model_ids:
        model_rows = rows.setdefault("model_template", [])
        existing = {str(r.get("template_id") or "") for r in model_rows}
        for model_id in sorted(extra_model_ids - existing):
            row = await handler.get("model_template", {"template_id": model_id})
            if row is not None:
                model_rows.append(_row_dict(row, DEF_BY_TABLE["model_template"]))

    policies = rows.get("a2a_access_policy_template", [])
    if policies:
        policy_member_ids: set[str] = set()
        for row in policies:
            policy_member_ids.update(str(item) for item in (row.get("member_template_ids") or []))
        outbound_by_id: dict[str, dict[str, Any]] = {}
        if any(str(row.get("mode") or "") == "denylist" for row in policies):
            for item in await _list(handler, "a2a_outbound_template", {}):
                value = _row_dict(item, A2A_OUTBOUND_TEMPLATE_TABLE_DEF)
                outbound_by_id[str(value.get("template_id") or "")] = value
        else:
            for template_id in sorted(policy_member_ids):
                row = await handler.get("a2a_outbound_template", {"template_id": template_id})
                if row is not None:
                    outbound_by_id[template_id] = _row_dict(row, A2A_OUTBOUND_TEMPLATE_TABLE_DEF)
        rows["a2a_outbound_template"] = [
            outbound_by_id[key] for key in sorted(outbound_by_id) if key
        ]
        settings_rows = await _list(handler, "a2a_discovery_settings", {})
        rows["a2a_discovery_settings"] = [
            _row_dict(item, A2A_DISCOVERY_SETTINGS_TABLE_DEF) for item in settings_rows
        ]

    runtime_rows = []
    container_ids: set[str] = set()
    for template_id in sorted(runtime_ids):
        row = await handler.get("service_config_template", {"template_id": template_id})
        if row is None:
            continue
        value = _row_dict(row, SERVICE_CONFIG_TEMPLATE_TABLE_DEF)
        runtime_rows.append(value)
        if value.get("main_container_id"):
            container_ids.add(str(value["main_container_id"]))
        container_ids.update(str(item) for item in (value.get("sidecar_container_ids") or []))
    rows["service_config_template"] = runtime_rows
    agent_definitions = []
    for agent_template in agent_rows:
        filters = {"agent_config_template_id": agent_template["template_id"]}
        for definition in await _list(handler, "agent_definition", filters):
            if definition.runtime_template_id in runtime_ids:
                agent_definitions.append(_row_dict(definition, AGENT_DEFINITION_TABLE_DEF))
    rows["agent_definition"] = agent_definitions
    container_rows = []
    for container_id in sorted(container_ids):
        row = await handler.get("service_config_container", {"container_id": container_id})
        if row is not None:
            container_rows.append(_row_dict(row, SERVICE_CONFIG_CONTAINER_TABLE_DEF))
    rows["service_config_container"] = container_rows
    return rows


def _table_sheet(
    spec: TableSpec, rows: list[dict[str, Any]], extras: list[dict[str, Any]]
) -> SheetData:
    columns = _columns(spec.table_def, excluded=spec.excluded)
    headers = [column.name for column in columns if str(column.data_type).lower() != "json"]
    headers.extend(_INLINE_LIST_FIELDS.get(spec.table, ()))
    output: list[dict[str, Any]] = []
    sensitive: set[tuple[int, str]] = set()
    for row_index, source in enumerate(rows):
        record: dict[str, Any] = {}
        redacted = _redact(source)
        for column in columns:
            if str(column.data_type).lower() == "json":
                value = redacted.get(column.name)
                if column.name in redacted:
                    leaves: list[tuple[str, str, Any]] = []
                    _flatten(value, column.name, leaves)
                    for path, value_type, leaf in leaves:
                        extras.append(
                            {
                                "object_type": spec.table,
                                "object_id": _object_id(spec, source),
                                "field_path": path,
                                "value_type": value_type,
                                "value": leaf,
                            }
                        )
                continue
            value = redacted.get(column.name)
            record[column.name] = value
            if value == SENSITIVE_REDACTED:
                sensitive.add((row_index, column.name))
        for field in _INLINE_LIST_FIELDS.get(spec.table, ()):
            value = redacted.get(field)
            if isinstance(value, list):
                record[field] = (
                    json.dumps(value, ensure_ascii=False) if field in {"command", "args"}
                    else "\n".join(str(item) for item in value)
                )
            elif value not in (None, ""):
                record[field] = str(value)
            else:
                record[field] = ""
        output.append(record)
    return SheetData(
        name=spec.sheet,
        headers=headers,
        rows=output,
        notes=_SHEET_NOTES.get(spec.sheet, f"Manager configuration from {spec.table}."),
        sensitive_cells=sensitive,
    )


def _special_sheets(rows: dict[str, list[dict[str, Any]]]) -> list[SheetData]:
    refs = []
    for agent in rows.get("agent_template", []):
        raw = agent.get("template_ref") or {}
        if not isinstance(raw, dict):
            continue
        for slot, values in raw.items():
            values = values if isinstance(values, list) else [values]
            for index, expression in enumerate(values):
                refs.append(
                    {
                        "agent_template_id": agent.get("template_id"),
                        "slot": slot,
                        "item_index": index,
                        "ref_expression": expression,
                    }
                )
    members = []
    a2a_agent_ids = {
        str(row.get("template_id") or "") for row in rows.get("a2a_outbound_template", [])
    }
    for policy in rows.get("a2a_access_policy_template", []):
        configured_ids = {str(item) for item in (policy.get("member_template_ids") or [])}
        listed_ids = (
            sorted(a2a_agent_ids | configured_ids)
            if str(policy.get("mode") or "") == "denylist"
            else sorted(configured_ids)
        )
        for index, template_id in enumerate(listed_ids):
            configured = template_id in configured_ids
            members.append(
                {
                    "policy_id": policy.get("policy_id"),
                    "member_template_id": template_id,
                    "configured_member": configured,
                    "effective_allow": (
                        configured if policy.get("mode") == "allowlist" else not configured
                    ),
                    "item_index": index,
                }
            )
    bindings = []
    volumes = []
    for runtime in rows.get("service_config_template", []):
        runtime_id = runtime.get("template_id")
        if runtime.get("main_container_id"):
            bindings.append(
                {
                    "runtime_template_id": runtime_id,
                    "role": "main",
                    "item_index": 0,
                    "container_id": runtime.get("main_container_id"),
                }
            )
        for index, container_id in enumerate(runtime.get("sidecar_container_ids") or []):
            bindings.append(
                {
                    "runtime_template_id": runtime_id,
                    "role": "sidecar",
                    "item_index": index,
                    "container_id": container_id,
                }
            )
        # init 形态装配位（有序子集）：role=init_sidecar，item_index 即启动顺序
        for index, container_id in enumerate(
                runtime.get(SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN) or []
        ):
            bindings.append(
                {
                    "runtime_template_id": runtime_id,
                    "role": "init_sidecar",
                    "item_index": index,
                    "container_id": container_id,
                }
            )
        redacted_volumes = _redact(runtime.get("volumes") or [], "volumes")
        for index, volume in enumerate(redacted_volumes):
            leaves: list[tuple[str, str, Any]] = []
            _flatten(volume, "", leaves)
            for path, value_type, value in leaves:
                volumes.append(
                    {
                        "runtime_template_id": runtime_id,
                        "item_index": index,
                        "field_path": path,
                        "value_type": value_type,
                        "value": value,
                    }
                )
    details = []
    for container in rows.get("service_config_container", []):
        for detail_type in ("ports", "env", "env_from", "volume_mounts"):
            redacted_details = _redact(container.get(detail_type) or [], detail_type)
            for index, item in enumerate(redacted_details):
                leaves: list[tuple[str, str, Any]] = []
                _flatten(item, "", leaves)
                for path, value_type, value in leaves:
                    details.append(
                        {
                            "container_id": container.get("container_id"),
                            "detail_type": detail_type,
                            "item_index": index,
                            "field_path": path,
                            "value_type": value_type,
                            "value": value,
                        }
                    )
    return [
        SheetData(
            "11_AgentTemplateRefs",
            ["agent_template_id", "slot", "item_index", "ref_expression"],
            refs,
        ),
        SheetData(
            "21_A2APolicyMembers",
            [
                "policy_id",
                "member_template_id",
                "configured_member",
                "effective_allow",
                "item_index",
            ],
            members,
        ),
        SheetData(
            "31_RuntimeContainerBindings",
            ["runtime_template_id", "role", "item_index", "container_id"],
            bindings,
        ),
        SheetData(
            "32_RuntimeVolumes",
            ["runtime_template_id", "item_index", "field_path", "value_type", "value"],
            volumes,
            sensitive_cells={
                (index, "value")
                for index, row in enumerate(volumes)
                if row.get("value") == SENSITIVE_REDACTED
            },
        ),
        SheetData(
            "34_ContainerDetails",
            ["container_id", "detail_type", "item_index", "field_path", "value_type", "value"],
            details,
            sensitive_cells={
                (index, "value")
                for index, row in enumerate(details)
                if row.get("value") == SENSITIVE_REDACTED
            },
        ),
    ]


def _settings_sheet(rows: dict[str, list[dict[str, Any]]]) -> SheetData:
    output: list[dict[str, Any]] = []
    sensitive: set[tuple[int, str]] = set()
    for table_def in SETTINGS_DEFS:
        for source in rows.get(table_def.table_name, []):
            value = {
                key: item
                for key, item in source.items()
                if key not in _AUDIT_FIELDS and key != "cluster_id"
            }
            leaves: list[tuple[str, str, Any]] = []
            _flatten(_redact(value), "", leaves)
            for path, value_type, leaf in leaves:
                row_index = len(output)
                output.append(
                    {
                        "cluster_id": source.get("cluster_id"),
                        "config_domain": table_def.table_name,
                        "field_path": path,
                        "value_type": value_type,
                        "value": leaf,
                    }
                )
                if leaf == SENSITIVE_REDACTED:
                    sensitive.add((row_index, "value"))
    return SheetData(
        "07_InstanceSettings",
        ["cluster_id", "config_domain", "field_path", "value_type", "value"],
        output,
        "Instance-level logging, redaction, preferences, cron policy, memory, and audit configuration.",
        sensitive,
    )


def _sheet_map(workbook: WorkbookData) -> dict[str, SheetData]:
    return {sheet.name: sheet for sheet in workbook.sheets}


def _merge_special_rows(
    rows_by_table: dict[str, list[dict[str, Any]]], sheets: dict[str, SheetData]
) -> None:
    by_agent = {str(row.get("template_id")): row for row in rows_by_table.get("agent_template", [])}
    for row in sheets.get("11_AgentTemplateRefs", SheetData("", [])).rows:
        target = by_agent.get(str(row.get("agent_template_id") or ""))
        if target is None:
            continue
        refs = target.setdefault("template_ref", {})
        refs.setdefault(str(row.get("slot") or ""), []).append(str(row.get("ref_expression") or ""))

    by_policy = {
        str(row.get("policy_id")): row
        for row in rows_by_table.get("a2a_access_policy_template", [])
    }
    members: dict[str, list[tuple[int, str]]] = {}
    for row in sheets.get("21_A2APolicyMembers", SheetData("", [])).rows:
        configured = row.get("configured_member")
        if not (
            configured is True or str(configured or "").strip().lower() in {"1", "true", "yes"}
        ):
            continue
        members.setdefault(str(row.get("policy_id") or ""), []).append(
            (int(row.get("item_index") or 0), str(row.get("member_template_id") or ""))
        )
    for policy_id, values in members.items():
        if policy_id in by_policy:
            by_policy[policy_id]["member_template_ids"] = [item for _, item in sorted(values)]

    by_runtime = {
        str(row.get("template_id")): row for row in rows_by_table.get("service_config_template", [])
    }
    for runtime in by_runtime.values():
        # No sidecar binding rows means an explicit empty binding set, which is
        # the canonical form used by the Manager editor.
        runtime.setdefault("sidecar_container_ids", [])
    sidecars: dict[str, list[tuple[int, str]]] = {}
    init_sidecars: dict[str, list[tuple[int, str]]] = {}
    for row in sheets.get("31_RuntimeContainerBindings", SheetData("", [])).rows:
        runtime_id = str(row.get("runtime_template_id") or "")
        target = by_runtime.get(runtime_id)
        if target is None:
            continue
        role = str(row.get("role") or "")
        if role == "main":
            target["main_container_id"] = str(row.get("container_id") or "")
        elif role == "init_sidecar":
            init_sidecars.setdefault(runtime_id, []).append(
                (int(row.get("item_index") or 0), str(row.get("container_id") or ""))
            )
        else:
            sidecars.setdefault(runtime_id, []).append(
                (int(row.get("item_index") or 0), str(row.get("container_id") or ""))
            )
    for runtime_id, values in sidecars.items():
        by_runtime[runtime_id]["sidecar_container_ids"] = [item for _, item in sorted(values)]
    # init 标记仅在确有行时落键（无行 = 未标记，保持 None 而非空列表）
    for runtime_id, values in init_sidecars.items():
        if runtime_id in by_runtime:
            by_runtime[runtime_id]["init_sidecar_container_ids"] = [
                item for _, item in sorted(values)
            ]

    volume_roots: dict[tuple[str, int], dict[str, Any]] = {}
    for row in sheets.get("32_RuntimeVolumes", SheetData("", [])).rows:
        key = (str(row.get("runtime_template_id") or ""), int(row.get("item_index") or 0))
        root = volume_roots.setdefault(key, {})
        _set_path(
            root,
            str(row.get("field_path") or ""),
            _parse_leaf(str(row.get("value_type") or ""), row.get("value")),
        )
    for (runtime_id, index), volume in volume_roots.items():
        target = by_runtime.get(runtime_id)
        if target is None:
            continue
        target.setdefault("volumes", [])
        while len(target["volumes"]) <= index:
            target["volumes"].append(None)
        target["volumes"][index] = volume

    by_container = {
        str(row.get("container_id")): row
        for row in rows_by_table.get("service_config_container", [])
    }
    detail_roots: dict[tuple[str, str, int], dict[str, Any]] = {}
    for row in sheets.get("34_ContainerDetails", SheetData("", [])).rows:
        key = (
            str(row.get("container_id") or ""),
            str(row.get("detail_type") or ""),
            int(row.get("item_index") or 0),
        )
        root = detail_roots.setdefault(key, {})
        _set_path(
            root,
            str(row.get("field_path") or ""),
            _parse_leaf(str(row.get("value_type") or ""), row.get("value")),
        )
    for (container_id, detail_type, index), detail in detail_roots.items():
        target = by_container.get(container_id)
        if target is None:
            continue
        target.setdefault(detail_type, [])
        while len(target[detail_type]) <= index:
            target[detail_type].append(None)
        target[detail_type][index] = detail


def _container_arguments(text: str) -> list[str] | None:
    if not text.startswith("["):
        return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, list) and all(isinstance(item, str) for item in value) else None


def _decode_workbook(
    workbook: WorkbookData,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    sheets = _sheet_map(workbook)
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    for sheet_name, spec in SPEC_BY_SHEET.items():
        sheet = sheets.get(sheet_name)
        if sheet is None:
            if spec.table == "react_template":
                # 35_ReactTemplates 为本版本新增页：旧工作簿没有该页时按空处理，不阻断导入。
                rows_by_table[spec.table] = []
                continue
            if spec.table in _OPTIONAL_CLUSTER_TABLES:
                continue
            raise ValueError(f"missing required sheet: {sheet_name}")
        columns = {
            column.name: column for column in _columns(spec.table_def, excluded=spec.excluded)
        }
        decoded = []
        for raw in sheet.rows:
            value = {
                name: _coerce_scalar(raw.get(name), column)
                for name, column in columns.items()
                if str(column.data_type).lower() != "json" and raw.get(name) not in (None, "")
            }
            for field in _INLINE_LIST_FIELDS.get(spec.table, ()):
                text = str(raw.get(field) or "")
                if field in {"command", "args"}:
                    arguments = _container_arguments(text)
                    if arguments is not None:
                        value[field] = arguments
                        continue
                items = [line.strip() for line in text.splitlines() if line.strip()]
                if items:
                    value[field] = (
                        canonicalize_match_expr(items) if field == "match_expr" else items
                    )
            decoded.append(value)
        rows_by_table[spec.table] = decoded

    extras = sheets.get("90_ExtraFields")
    if extras is None:
        raise ValueError("missing required sheet: 90_ExtraFields")
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for spec in TABLE_SPECS:
        for row in rows_by_table.get(spec.table, []):
            index[(spec.table, _object_id(spec, row))] = row
    for extra in extras.rows:
        key = (str(extra.get("object_type") or ""), str(extra.get("object_id") or ""))
        if key[0] == "agent_definition":
            raise ValueError("90_ExtraFields cannot modify Agent ID definitions")
        target = index.get(key)
        if target is None:
            raise ValueError(f"90_ExtraFields references missing object: {key[0]} / {key[1]}")
        _set_path(
            target,
            str(extra.get("field_path") or ""),
            _parse_leaf(str(extra.get("value_type") or ""), extra.get("value")),
        )
    _merge_special_rows(rows_by_table, sheets)

    settings_sheet = sheets.get("07_InstanceSettings")
    if settings_sheet is None:
        raise ValueError("missing required sheet: 07_InstanceSettings")
    settings_rows: dict[tuple[str, str], dict[str, Any]] = {}
    for item in settings_sheet.rows:
        domain = str(item.get("config_domain") or "")
        if domain not in {table.table_name for table in SETTINGS_DEFS}:
            raise ValueError(f"unknown config_domain in 07_InstanceSettings: {domain}")
        jid = str(item.get("cluster_id") or "")
        target = settings_rows.setdefault((domain, jid), {"cluster_id": jid})
        _set_path(
            target,
            str(item.get("field_path") or ""),
            _parse_leaf(str(item.get("value_type") or ""), item.get("value")),
        )
    for (domain, _), row in settings_rows.items():
        rows_by_table.setdefault(domain, []).append(row)

    users = sheets.get("02_Users")
    organizations = sheets.get("03_Organizations")
    if users is None or organizations is None:
        raise ValueError("missing required identity sheets: 02_Users / 03_Organizations")
    return rows_by_table, users.rows, organizations.rows


def _without_redacted(value: Any) -> Any:
    if value == SENSITIVE_REDACTED:
        return None
    if isinstance(value, dict):
        return {
            key: _without_redacted(item)
            for key, item in value.items()
            if item != SENSITIVE_REDACTED
        }
    if isinstance(value, list):
        return [_without_redacted(item) for item in value]
    return value


def _matches(existing: Any, desired: Any) -> bool:
    if desired == SENSITIVE_REDACTED:
        return True
    null_matches_empty_list = existing is None and desired == []
    empty_list_matches_null = desired is None and existing == []
    if null_matches_empty_list or empty_list_matches_null:
        return True
    if isinstance(desired, dict):
        if not isinstance(existing, dict):
            return False
        return all(
            key in existing and _matches(existing[key], value) for key, value in desired.items()
        )
    if isinstance(desired, list):
        return (
            isinstance(existing, list)
            and len(existing) == len(desired)
            and all(_matches(old, new) for old, new in zip(existing, desired, strict=True))
        )
    if isinstance(desired, datetime):
        old = existing.isoformat() if isinstance(existing, datetime) else str(existing)
        return old == desired.isoformat()
    return existing == desired


def _unique_filters(table: str, row: dict[str, Any]) -> dict[str, Any]:
    spec = SPEC_BY_TABLE.get(table)
    if spec:
        return {key: row.get(key) for key in spec.unique}
    if table in {item.table_name for item in SETTINGS_DEFS}:
        return {"cluster_id": row.get("cluster_id")}
    raise ValueError(f"no unique key registered for table: {table}")


async def _manager_actions(
    handler: DBHandler, rows_by_table: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    source_names: set[tuple[str, str]] = set()
    for table in _IMPORT_ORDER:
        table_def = DEF_BY_TABLE.get(table)
        if table_def is None:
            continue
        for row in rows_by_table.get(table, []):
            # 与 apply 的跳过语义保持一致：脏行（如 react data 非 dict）不入库，
            # 预检也不应计为 create，避免「预检报 create、实际被跳过」的错位。
            if row.get("_import_skip"):
                continue
            unique = _unique_filters(table, row)
            existing = await handler.get(table, unique)
            object_id = "|".join(str(value or "") for value in unique.values())
            if existing is None:
                status = "create"
                detail = ""
                if table in {"model_template", "embedding_template"} and row.get("api_key") in {
                    None,
                    "",
                    SENSITIVE_REDACTED,
                }:
                    status = "missing_sensitive_value"
                    detail = "api_key must be filled for a new template"
                if table == "source_config_template" and row.get("kind") and row.get("source_entry"):
                    kind, entry = row["kind"], row["source_entry"]
                    enabled = bool(row.get("enabled", True))
                    key = (kind, _display_name_key(effective_plaza_display_name(entry, kind=kind)))
                    try:
                        _assert_explicit_display_name(entry)
                        if enabled and key in source_names:
                            raise ValueError("duplicate enabled source display name in the workbook")
                        await _assert_plaza_display_name_unique(
                            handler, kind=kind, source_entry=entry, enabled=enabled
                        )
                    except ValueError as exc:
                        status, detail = "conflict", str(exc)
                    else:
                        if enabled:
                            source_names.add(key)
                actions.append(
                    {
                        "scope": "manager",
                        "object_type": table,
                        "object_id": object_id,
                        "action": status,
                        "detail": detail,
                    }
                )
                continue
            existing_value = _row_dict(existing, table_def)
            desired = row
            if table == "extension_config_template" and isinstance(row.get("hook_config"), dict):
                try:
                    existing_value["hook_config"] = HookConfig.model_validate(
                        existing_value["hook_config"]
                    ).model_dump()
                    desired = {
                        **row,
                        "hook_config": HookConfig.model_validate(row["hook_config"]).model_dump(),
                    }
                except ValueError:
                    pass
            if _matches(existing_value, desired):
                status, detail = "reuse", ""
            else:
                status, detail = "conflict", "same business ID exists with different configuration"
            actions.append(
                {
                    "scope": "manager",
                    "object_type": table,
                    "object_id": object_id,
                    "action": status,
                    "detail": detail,
                }
            )
    return actions


def _validate_quota_policy(table: str, body: dict[str, Any], row: dict[str, Any]) -> dict:
    if table == "workspace_quota_policy":
        source = row.get("source", "manual")
        if source == SOURCE_APPROVAL:
            if body.get("priority") != APPROVAL_POLICY_PRIORITY or not body.get("source_order_num"):
                raise ValueError("approval policy requires reserved priority and source order number")
            body = {**body, "priority": 0}
        elif source != "manual":
            raise ValueError("unknown workspace quota policy source")
        normalized = WorkspaceQuotaPolicyCreateBody.model_validate(body).model_dump()
        if source == SOURCE_APPROVAL:
            normalized["priority"] = APPROVAL_POLICY_PRIORITY
        _require_percents(normalized["soft_percent"], normalized["hard_percent"])
        normalized["match_expr"] = validate_match_expr(
            normalized["match_expr"], allowed_names=WORKSPACE_QUOTA_MATCH_NAMES
        )
        return normalized

    normalized = _CREATE_SCHEMAS[table].model_validate(body).model_dump()
    normalized["match_expr"] = validate_match_expr(normalized["match_expr"])
    return normalized


def _validate_import_rows(rows: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Normalize decoded rows in place; use the same defaults for validation and inserts."""
    actions: list[dict[str, Any]] = []
    for table, values in rows.items():
        table_def = DEF_BY_TABLE.get(table)
        if table_def is None:
            continue
        schema = _CREATE_SCHEMAS.get(table)
        for row in values:
            object_id = "|".join(str(v or "") for v in _unique_filters(table, row).values())
            if schema is not None or table == "content_masking_config":
                # react_template 的传输字段是 body、落库列是 data；校验前归一，校验后写回 data。
                # data 缺失/NULL 按空 body 校验（空 body 是合法 react 配置），不阻断导入；
                # 其它非 dict 形态属脏数据：产出非阻断 warning，该行不入库
                # （脏数据入库会导致后续推送被永久跳过），原值保留在工作簿中供人工修复。
                if table == "react_template" and "body" not in row:
                    data = row.get("data")
                    if isinstance(data, dict):
                        row["body"] = data
                    else:
                        row["body"] = {}
                        if data is not None:
                            actions.append(
                                {
                                    "scope": "workbook",
                                    "object_type": table,
                                    "object_id": object_id,
                                    "action": "warning",
                                    "detail": "react data is not a dict; "
                                    "row skipped, fix the workbook row and re-import",
                                }
                            )
                            row["_import_skip"] = True
                            # 脏行立即跳过后续 schema/必填校验，避免用伪造的空 body
                            # 派生出与「跳过」矛盾的 conflict/missing_dependency。
                            continue
                # reserve 列语义认领：校验前把 DB 列键归一为 schema 字段名
                if table == "service_config_container" and (
                    SERVICE_CONFIG_CONTAINER_RESTART_POLICY_COLUMN in row
                ):
                    row["restart_policy"] = row.pop(
                        SERVICE_CONFIG_CONTAINER_RESTART_POLICY_COLUMN)
                try:
                    if table == "content_masking_config":
                        normalized = {"rules": _normalize_rules(row["rules"])} if "rules" in row else {}
                    else:
                        body = {key: value for key, value in row.items() if key in schema.model_fields}
                        normalized = (
                            _validate_quota_policy(table, body, row) if table in _QUOTA_POLICY_TABLES
                            else schema.model_validate(body).model_dump()
                        )
                    if table == "extension_config_template":
                        normalized["hook_config"] = _validate_hook_config(
                            normalized["hook_config"], hook_type=normalized["hook_type"]
                        )
                        normalized["custom_config"] = normalized["custom_config"] or {}
                    elif table == "execution_guard_template":
                        normalized["body"] = validate_execution_guard_body(normalized["body"])
                    elif table == "advanced_config_template":
                        normalized["data"] = validate_advanced_config_data(normalized["data"])
                    elif table == "a2ui_template":
                        normalized["data"] = validate_a2ui_data(normalized["data"])
                        normalized["protocol_version"] = normalize_a2ui_protocol_version(
                            normalized["protocol_version"]
                        )
                    elif table == "recommendation_template":
                        normalized["data"] = validate_recommendation_data(normalized["data"])
                        normalized["model"] = normalize_recommendation_model(
                            normalized.get("model")
                        )
                    elif table == "agent_definition":
                        identity = try_build_agent_identity(
                            normalized["runtime_template_id"], normalized["agent_config_template_id"]
                        )
                        if identity is None or identity[0] != row.get("agent_id"):
                            raise ValueError("agent_id does not match the template pair")
                except ValueError as exc:
                    actions.append(
                        {
                            "scope": "workbook",
                            "object_type": table,
                            "object_id": object_id,
                            "action": "conflict",
                            "detail": f"invalid configuration: {exc}",
                        }
                    )
                    continue
                # Business IDs and snapshot-only columns are not CreateBody fields.
                row.update(normalized)
                # 校验后写回 reserve 列键，插入 payload 按 DB 列名取值
                if table == "service_config_container" and "restart_policy" in normalized:
                    row[SERVICE_CONFIG_CONTAINER_RESTART_POLICY_COLUMN] = normalized[
                        "restart_policy"
                    ]
                    row.pop("restart_policy", None)
                if table == "service_config_template" and (
                    "init_sidecar_container_ids" in normalized
                ):
                    row[SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN] = normalized[
                        "init_sidecar_container_ids"
                    ]
                    row.pop("init_sidecar_container_ids", None)
                if table == "model_template":
                    # 工作簿里的旧重试次数不再采用，写入列保留值。
                    row["retry_count"] = MODEL_TEMPLATE_STORED_RETRY_COUNT
                if table == "react_template" and "body" in normalized:
                    # 仅 dict/缺失/NULL 的 data 用校验后的 body 归一；其它形态保留原值。
                    original_data = row.get("data")
                    if original_data is None or isinstance(original_data, dict):
                        row["data"] = normalized["body"]
                    row.pop("body", None)
            missing = []
            for column in table_def.columns:
                if column.nullable or column.autoincrement or column.name in _AUDIT_FIELDS:
                    continue
                if row.get(column.name) is not None:
                    continue
                if column.name in row or column.default is None:
                    missing.append(column.name)
            if missing:
                actions.append(
                    {
                        "scope": "workbook",
                        "object_type": table,
                        "object_id": object_id,
                        "action": "missing_dependency",
                        "detail": f"missing required field(s): {', '.join(missing)}",
                    }
                )
    # 移除标记为跳过的脏行（如 react data 非 dict）：避免脏数据入库后推送被永久跳过。
    for table, values in rows.items():
        kept = []
        for row in values:
            if row.pop("_import_skip", False):
                continue
            kept.append(row)
        rows[table] = kept
    return actions


async def _identity_actions(
    authorization: str | None, users: list[dict[str, Any]], organizations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for org in organizations:
        group_id = str(org.get("group_id") or "").strip()
        existing = await _identity_request(
            "GET", f"/v1/orgs/{quote(group_id, safe='')}", authorization
        )
        actions.append(
            {
                "scope": "identity",
                "object_type": "organization",
                "object_id": group_id,
                "action": "reuse" if existing else "create",
                "detail": "existing organization is reused without overwriting fields or members"
                if existing else "",
            }
        )
    for user in users:
        user_id = str(user.get("user_id") or "").strip()
        existing = await _identity_request(
            "GET", f"/v1/users/{quote(user_id, safe='')}", authorization
        )
        action = "reuse" if existing else "create"
        detail = (
            "existing user is reused without overwriting profile or password" if existing else ""
        )
        provider = str(user.get("identity_provider") or "local").strip().lower()
        username = str(user.get("username") or user_id).strip()
        if not existing and provider != "local":
            action = "missing_dependency"
            detail = "federated user must already exist in the target identity center"
        elif not existing:
            username_owner = await _identity_request(
                "GET", f"/v1/users/by-username/{quote(username, safe='')}", authorization
            )
            if username_owner and str(username_owner.get("user_id") or "") != user_id:
                action = "conflict"
                detail = (
                    f"local username is already used by user_id={username_owner.get('user_id')}"
                )
            elif not str(user.get("initial_password") or "").strip():
                action = "missing_sensitive_value"
                detail = "initial_password must be filled for a missing user"
        actions.append(
            {
                "scope": "identity",
                "object_type": "user",
                "object_id": user_id,
                "action": action,
                "detail": detail,
            }
        )
    return actions


async def _identity_dependency_actions(
    authorization: str | None,
    rows: dict[str, list[dict[str, Any]]],
    users: list[dict[str, Any]],
    organizations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Detect referenced identities omitted from both workbook and target."""
    referenced_users, referenced_groups = _referenced_subject_ids(rows)
    workbook_users = {str(row.get("user_id") or "") for row in users}
    workbook_groups = {str(row.get("group_id") or "") for row in organizations}
    actions: list[dict[str, Any]] = []
    for user_id in sorted(referenced_users - workbook_users):
        existing = await _identity_request(
            "GET", f"/v1/users/{quote(user_id, safe='')}", authorization
        )
        if existing is None:
            actions.append(
                {
                    "scope": "identity",
                    "object_type": "user",
                    "object_id": user_id,
                    "action": "missing_dependency",
                    "detail": "referenced user is absent from 02_Users and target identity center",
                }
            )
    for group_id in sorted(referenced_groups - workbook_groups):
        existing = await _identity_request(
            "GET", f"/v1/orgs/{quote(group_id, safe='')}", authorization
        )
        if existing is None:
            actions.append(
                {
                    "scope": "identity",
                    "object_type": "organization",
                    "object_id": group_id,
                    "action": "missing_dependency",
                    "detail": (
                        "referenced organization is absent from 03_Organizations "
                        "and target identity center"
                    ),
                }
            )
    return actions


def _structural_actions(
    workbook: WorkbookData,
    rows: dict[str, list[dict[str, Any]]],
    users: list[dict[str, Any]],
    organizations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Validate workbook identity and uniqueness before any target comparison."""
    actions: list[dict[str, Any]] = []
    cluster_rows = rows.get("instance_info", [])
    if len(cluster_rows) != 1:
        actions.append(
            {
                "scope": "workbook",
                "object_type": "instance_info",
                "object_id": workbook.resource_id,
                "action": "conflict",
                "detail": "01_Cluster must contain exactly one data row",
            }
        )
    elif str(cluster_rows[0].get("cluster_id") or "") != workbook.resource_id:
        actions.append(
            {
                "scope": "workbook",
                "object_type": "instance_info",
                "object_id": str(cluster_rows[0].get("cluster_id") or ""),
                "action": "conflict",
                "detail": "01_Cluster.cluster_id differs from 00_ReadMe source_resource_id",
            }
        )

    for table, table_rows in rows.items():
        if table not in DEF_BY_TABLE:
            continue
        seen: set[tuple[tuple[str, str], ...]] = set()
        cluster_scoped = any(column.name == "cluster_id" for column in DEF_BY_TABLE[table].columns)
        for index, row in enumerate(table_rows, start=2):
            unique = _unique_filters(table, row)
            if cluster_scoped and row.get("cluster_id") != workbook.resource_id:
                actions.append({
                    "scope": "workbook",
                    "object_type": table,
                    "object_id": f"row:{index}",
                    "action": "conflict",
                    "detail": "record must belong to the workbook cluster",
                })
            missing = [key for key, value in unique.items() if value in (None, "")]
            if missing:
                actions.append(
                    {
                        "scope": "workbook",
                        "object_type": table,
                        "object_id": f"row:{index}",
                        "action": "missing_dependency",
                        "detail": f"missing business key column(s): {', '.join(missing)}",
                    }
                )
                continue
            signature = tuple((key, str(value)) for key, value in unique.items())
            if signature in seen:
                actions.append(
                    {
                        "scope": "workbook",
                        "object_type": table,
                        "object_id": "|".join(value for _, value in signature),
                        "action": "conflict",
                        "detail": f"duplicate business key at decoded row {index}",
                    }
                )
            seen.add(signature)

    for object_type, key, values in (
        ("user", "user_id", users),
        ("organization", "group_id", organizations),
    ):
        seen_ids: set[str] = set()
        for index, row in enumerate(values, start=2):
            object_id = str(row.get(key) or "").strip()
            if not object_id:
                actions.append(
                    {
                        "scope": "workbook",
                        "object_type": object_type,
                        "object_id": f"row:{index}",
                        "action": "missing_dependency",
                        "detail": f"missing business key column: {key}",
                    }
                )
            elif object_id in seen_ids:
                actions.append(
                    {
                        "scope": "workbook",
                        "object_type": object_type,
                        "object_id": object_id,
                        "action": "conflict",
                        "detail": f"duplicate business key at decoded row {index}",
                    }
                )
            seen_ids.add(object_id)
    return actions


async def _a2a_semantic_actions(
    handler: DBHandler, rows: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Prevent denylist imports from silently widening access on the target."""
    deny_policies = [
        row
        for row in rows.get("a2a_access_policy_template", [])
        if str(row.get("mode") or "") == "denylist"
    ]
    if not deny_policies:
        return []
    exported_ids = {
        str(row.get("template_id") or "") for row in rows.get("a2a_outbound_template", [])
    }
    target_ids = {
        str(getattr(row, "template_id", "") or "")
        for row in await _list(handler, "a2a_outbound_template", {})
    }
    extras = sorted((target_ids - exported_ids) - {""})
    if not extras:
        return []
    detail = "target has additional A2A agents that would change denylist semantics: " + ", ".join(
        extras
    )
    return [
        {
            "scope": "manager",
            "object_type": "a2a_access_policy_template",
            "object_id": str(policy.get("policy_id") or ""),
            "action": "conflict",
            "detail": detail,
        }
        for policy in deny_policies
    ]


async def _instance_host_actions(
    handler: DBHandler, rows: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Mirror normal cluster-create host uniqueness checks during preflight."""
    actions: list[dict[str, Any]] = []
    for row in rows.get("instance_info", []):
        cluster_id = str(row.get("cluster_id") or "")
        if await handler.get("instance_info", {"cluster_id": cluster_id}) is not None:
            continue
        for column in ("gateway_host", "runtime_host"):
            host = str(row.get(column) or "").strip()
            if not host:
                actions.append(
                    {
                        "scope": "manager",
                        "object_type": "instance_info",
                        "object_id": cluster_id,
                        "action": "missing_dependency",
                        "detail": f"{column} is required",
                    }
                )
                continue
            conflict = await _find_config_host_conflict(handler, host, column=column)
            if conflict is not None:
                actions.append(
                    {
                        "scope": "manager",
                        "object_type": "instance_info",
                        "object_id": cluster_id,
                        "action": "conflict",
                        "detail": (
                            f"{column} is already used by instance "
                            f"{getattr(conflict, 'cluster_id', '')}"
                        ),
                    }
                )
    return actions


async def _dependency_actions(
    handler: DBHandler, rows: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    desired: dict[str, set[str]] = {}
    for table, values in rows.items():
        for row in values:
            filters = _unique_filters(table, row) if table in DEF_BY_TABLE else {}
            if len(filters) == 1:
                desired.setdefault(table, set()).add(str(next(iter(filters.values())) or ""))

    async def require(table: str, key: str, item_id: str, owner: str) -> None:
        if not item_id or item_id in desired.get(table, set()):
            return
        if await handler.get(table, {key: item_id}) is None:
            actions.append(
                {
                    "scope": "manager",
                    "object_type": owner,
                    "object_id": item_id,
                    "action": "missing_dependency",
                    "detail": f"missing {table}.{key}={item_id}",
                }
            )

    for item in rows.get("instance_agent_resource", []):
        await require(
            "agent_template",
            "template_id",
            str(item.get("ref_template_id") or ""),
            "instance_agent_resource",
        )
    for item in rows.get("instance_service_resource", []):
        await require(
            "service_config_template",
            "template_id",
            str(item.get("ref_template_id") or ""),
            "instance_service_resource",
        )
    for item in rows.get("agent_template", []):
        for slot, template_id in slot_template_pairs_from_template_ref(item.get("template_ref")):
            table = _SLOT_TABLE.get(slot)
            if table:
                key = "policy_id" if table == "a2a_access_policy_template" else "template_id"
                await require(table, key, template_id, "agent_template")
    definitions = rows.get("agent_definition", [])
    if definitions:
        names = {
            str(row.agent_name).casefold(): row.agent_id
            for row in await _list(handler, "agent_definition", {})
        }
        for item in definitions:
            await require(
                "agent_template", "template_id", item.get("agent_config_template_id", ""), "agent_definition"
            )
            await require(
                "service_config_template", "template_id", item.get("runtime_template_id", ""), "agent_definition"
            )
            name, agent_id = str(item.get("agent_name", "")).casefold(), item.get("agent_id")
            if name and name in names and names[name] != agent_id:
                actions.append({
                    "scope": "manager",
                    "object_type": "agent_definition",
                    "object_id": agent_id,
                    "action": "conflict",
                    "detail": "Agent name is already used by a different template pair",
                })
            names[name] = agent_id
    for item in rows.get("react_template", []):
        data = item.get("data")
        if isinstance(data, dict):
            for model_id in extract_react_model_template_ids(data):
                await require("model_template", "template_id", model_id, "react_template")
    for item in rows.get("recommendation_template", []):
        model_id = str(item.get("model") or "").strip()
        if model_id:
            await require(
                "model_template",
                "template_id",
                model_id,
                "recommendation_template",
            )
    for item in rows.get("service_config_template", []):
        await require(
            "service_config_container",
            "container_id",
            str(item.get("main_container_id") or ""),
            "service_config_template",
        )
        for container_id in item.get("sidecar_container_ids") or []:
            await require(
                "service_config_container",
                "container_id",
                str(container_id),
                "service_config_template",
            )
    return actions


async def _runtime_config_actions(
    handler: DBHandler,
    rows: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """导入前用与 Runtime config_sync 共用的 foundation 校验检查模板/容器组合。

    与手工保存一致：非法组合作为阻塞项返回，导入不会落库；纯本地校验，
    不依赖 Runtime 是否可达（issue #203）。
    """
    actions: list[dict[str, Any]] = []
    templates = rows.get("service_config_template", [])
    if not templates:
        return actions

    from manager_server.core.instance_resource.runtime_config_sync import (
        preflight_template_binding,
    )
    from manager_server.core.template.service_config_container import (
        load_wires_by_ids,
        row_to_wire,
    )

    provided: dict[str, dict[str, Any]] = {}
    for container in rows.get("service_config_container", []):
        cid = str(container.get("container_id") or "")
        if cid:
            provided[cid] = row_to_wire(container)

    for template in templates:
        tid = str(template.get("template_id") or "")
        if not tid:
            continue
        ids = [template.get("main_container_id"), *(template.get("sidecar_container_ids") or [])]
        ids = [str(item) for item in ids if item]
        missing = [cid for cid in ids if cid not in provided]
        if missing:
            provided.update(await load_wires_by_ids(handler, missing))
        containers = [provided[cid] for cid in ids if cid in provided]
        try:
            preflight_template_binding(template, containers)
        except ValueError as exc:
            actions.append(
                {
                    "scope": "runtime",
                    "object_type": "service_config_template",
                    "object_id": tid,
                    "action": "invalid_config",
                    "detail": str(exc),
                }
            )
    return actions


def _report(actions: list[dict[str, Any]], resource_id: str) -> dict[str, Any]:
    blocking = {"conflict", "missing_dependency", "missing_sensitive_value", "invalid_config"}
    counts: dict[str, int] = {}
    for action in actions:
        key = str(action["action"])
        counts[key] = counts.get(key, 0) + 1
    return {
        "resource_type": "cluster",
        "resource_id": resource_id,
        "can_import": not any(action["action"] in blocking for action in actions),
        "summary": counts,
        "actions": actions,
    }


def _prepare_insert(table_def: Any, row: dict[str, Any]) -> dict[str, Any]:
    value = _without_redacted(row)
    now = utc_now()
    names = {column.name for column in table_def.columns}
    if "created_at" in names:
        value.setdefault("created_at", now)
    if "updated_at" in names:
        value.setdefault("updated_at", now)
    if "created_by" in names:
        value.setdefault("created_by", "xlsx-import")
    if "updated_by" in names:
        value.setdefault("updated_by", "xlsx-import")
    return {key: item for key, item in value.items() if key in names and key != "id"}


def _organization_members(
    workbook: WorkbookData, users: list[dict[str, Any]], organizations: list[dict[str, Any]]
) -> dict[str, list[str]]:
    sheet = _sheet_map(workbook).get("22_OrganizationMembers")
    if sheet is None:
        return {}
    user_ids = {str(row.get("user_id") or "").strip() for row in users}
    group_ids = {str(row.get("group_id") or "").strip() for row in organizations}
    user_ids.discard("")
    group_ids.discard("")
    members: dict[str, list[str]] = {}
    seen: set[tuple[str, str]] = set()
    for row in sheet.rows:
        group_id = str(row.get("group_id") or "").strip()
        user_id = str(row.get("user_id") or "").strip()
        key = (group_id, user_id)
        if group_id not in group_ids or user_id not in user_ids:
            raise ValueError("22_OrganizationMembers references an unknown organization or user")
        if key in seen:
            raise ValueError("duplicate membership in 22_OrganizationMembers")
        seen.add(key)
        members.setdefault(group_id, []).append(user_id)
    return members


class ClusterImportExportAdapter:
    resource_type = "cluster"

    async def export(self, context: ImportExportContext, resource_id: str) -> WorkbookData:
        rows = await _collect_rows(context.handler, resource_id)
        users, groups = _referenced_subject_ids(rows)
        role_rows = await collect_roles_for_users(context.handler, users)
        org_rows = []
        member_rows = []
        for group_id in sorted(groups):
            org_path = f"/v1/orgs/{quote(group_id, safe='')}"
            org = await _identity_request("GET", org_path, context.authorization)
            if org is None:
                continue
            org_rows.append({
                "group_id": group_id,
                "display_name": org.get("display_name") or group_id,
                "status": org.get("status") or "active",
            })
            response = await _identity_request("GET", f"{org_path}/members", context.authorization)
            member_ids = {
                str(member["user_id"])
                for member in (response or {}).get("users", [])
                if member.get("user_id")
            }
            users.update(member_ids)
            member_rows.extend(
                {"group_id": group_id, "user_id": user_id} for user_id in sorted(member_ids)
            )

        user_rows = []
        for user_id in sorted(users):
            user = await _identity_request(
                "GET", f"/v1/users/{quote(user_id, safe='')}", context.authorization
            )
            if user:
                user_rows.append({
                    "user_id": user_id,
                    "username": user.get("username") or user_id,
                    "identity_provider": user.get("identity_provider") or "federated",
                    "display_name": user.get("display_name") or user_id,
                    "status": user.get("status") or "active",
                    "initial_password": "",
                })
        found_user_ids = {row["user_id"] for row in user_rows}
        if any(row["user_id"] not in found_user_ids for row in member_rows):
            raise ValueError("organization member disappeared during export; retry the export")

        extras: list[dict[str, Any]] = []
        sheets: list[SheetData] = []
        for spec in TABLE_SPECS:
            sheets.append(_table_sheet(spec, rows.get(spec.table, []), extras))
        sheets.extend(_special_sheets(rows))
        sheets.append(_settings_sheet(rows))
        sheets.append(
            SheetData(
                "02_Users",
                [
                    "user_id",
                    "username",
                    "identity_provider",
                    "display_name",
                    "status",
                    "initial_password",
                ],
                user_rows,
                _SHEET_NOTES["02_Users"],
                {(index, "initial_password") for index in range(len(user_rows))},
            )
        )
        sheets.append(
            SheetData(
                "03_Organizations",
                ["group_id", "display_name", "status"],
                org_rows,
                _SHEET_NOTES["03_Organizations"],
            )
        )
        sheets.append(SheetData(
            "22_OrganizationMembers", ["group_id", "user_id"],
            member_rows, _SHEET_NOTES["22_OrganizationMembers"],
        ))
        sheets.extend(role_rows.sheets())
        sheets.append(
            SheetData(
                "90_ExtraFields",
                ["object_type", "object_id", "field_path", "value_type", "value"],
                extras,
                _SHEET_NOTES["90_ExtraFields"],
                {
                    (index, "value")
                    for index, row in enumerate(extras)
                    if row.get("value") == SENSITIVE_REDACTED
                },
            )
        )
        order = {name: index for index, name in enumerate(_SHEET_ORDER)}
        sheets.sort(key=lambda sheet: order[sheet.name])
        instance = rows["instance_info"][0]
        return WorkbookData(
            resource_type="cluster",
            resource_id=resource_id,
            resource_name=str(instance.get("cluster_name") or resource_id),
            sheets=sheets,
            metadata={"exported_at": datetime.now(UTC).isoformat()},
        )

    async def preflight(
        self, context: ImportExportContext, workbook: WorkbookData
    ) -> dict[str, Any]:
        rows, users, organizations = _decode_workbook(workbook)
        role_rows = decode_role_sheets(workbook, required=False)
        _organization_members(workbook, users, organizations)
        actions = _structural_actions(workbook, rows, users, organizations)
        actions.extend(_validate_import_rows(rows))
        actions.extend(await _identity_actions(context.authorization, users, organizations))
        actions.extend(
            await _identity_dependency_actions(context.authorization, rows, users, organizations)
        )
        actions.extend(await _manager_actions(context.handler, rows))
        actions.extend(await _instance_host_actions(context.handler, rows))
        actions.extend(await _dependency_actions(context.handler, rows))
        actions.extend(
            await _runtime_config_actions(context.handler, rows)
        )
        actions.extend(await _a2a_semantic_actions(context.handler, rows))
        actions.extend(
            await role_preflight_actions(
                context.handler,
                users=users,
                role_rows=role_rows,
            )
        )
        return _report(actions, workbook.resource_id)

    async def apply(self, context: ImportExportContext, workbook: WorkbookData) -> dict[str, Any]:
        rows, users, organizations = _decode_workbook(workbook)
        role_rows = decode_role_sheets(workbook, required=False)
        report = await self.preflight(context, workbook)
        if not report["can_import"]:
            raise ValueError("workbook has blocking preflight issues")
        _validate_import_rows(rows)
        members = _organization_members(workbook, users, organizations)
        created_identity: list[dict[str, str]] = []
        new_orgs = []
        for org in organizations:
            group_id = str(org.get("group_id") or "").strip()
            existing = await _identity_request(
                "GET", f"/v1/orgs/{quote(group_id, safe='')}", context.authorization
            )
            if existing is None:
                await _identity_request(
                    "POST",
                    "/v1/orgs/",
                    context.authorization,
                    body={
                        "group_id": group_id,
                        "display_name": str(org.get("display_name") or group_id),
                    },
                )
                new_orgs.append(org)
                created_identity.append({"object_type": "organization", "object_id": group_id})
        for user in users:
            user_id = str(user.get("user_id") or "").strip()
            existing = await _identity_request(
                "GET", f"/v1/users/{quote(user_id, safe='')}", context.authorization
            )
            if existing is None:
                await _identity_request(
                    "POST",
                    "/v1/users/",
                    context.authorization,
                    body={
                        "user_id": user_id,
                        "username": str(user.get("username") or user_id),
                        "display_name": str(user.get("display_name") or user_id),
                        "is_admin": False,
                        "password": str(user.get("initial_password") or ""),
                    },
                )
                status = str(user.get("status") or "active")
                if status != "active":
                    await _identity_request(
                        "PATCH", f"/v1/users/{quote(user_id, safe='')}",
                        context.authorization, body={"status": status},
                    )
                created_identity.append({"object_type": "user", "object_id": user_id})
        for org in new_orgs:
            group_id = str(org["group_id"]).strip()
            org_path = f"/v1/orgs/{quote(group_id, safe='')}"
            if group_id in members:
                await _identity_request(
                    "POST", f"{org_path}/members", context.authorization,
                    body={"user_ids": members[group_id]},
                )
            status = str(org.get("status") or "active")
            if status != "active":
                await _identity_request("PATCH", org_path, context.authorization, body={"status": status})

        created_roles, created_assignments = await apply_role_rows(
            context.handler,
            role_rows=role_rows,
            operator_id=context.operator_id,
        )

        create_rows: list[tuple[str, dict[str, Any]]] = []
        for table in _IMPORT_ORDER:
            table_def = DEF_BY_TABLE.get(table)
            if table_def is None:
                continue
            for row in rows.get(table, []):
                if await context.handler.get(table, _unique_filters(table, row)) is None:
                    create_rows.append((table, _prepare_insert(table_def, row)))

        has_changes = bool(create_rows)
        # The normal health probe syncs complete configuration when an instance comes online.
        # Mark existing instances pending as well if the import added configuration.
        pending_status = {"gateway_status": "pending", "runtime_status": "pending"}
        if isinstance(context.handler, SQLAlchemyHandler) and context.handler.session_factory:
            async with context.handler.session_factory() as session, session.begin():
                for table, row in create_rows:
                    await session.execute(insert(context.handler.get_table(table)).values(**row))
                if has_changes:
                    instance_table = context.handler.get_table("instance_info")
                    await session.execute(
                        update(instance_table).where(instance_table.c.cluster_id == workbook.resource_id)
                        .values(**pending_status)
                    )
        else:
            for table, row in create_rows:
                await context.handler.create(table, row)
            if has_changes:
                await context.handler.update("instance_info", {"cluster_id": workbook.resource_id}, pending_status)

        cluster_ids = {str(row.get("cluster_id") or "") for row in rows.get("instance_info", [])}
        pending_sync = set(cluster_ids) if has_changes else set()
        for cluster_id in cluster_ids:
            try:
                await rebuild_jid_template_ref_for_gateway(context.handler, cluster_id)
            except Exception:  # noqa: BLE001 - sync errors are reported for retry, not fatal
                pending_sync.add(cluster_id)
        return {
            "resource_type": "cluster",
            "resource_id": workbook.resource_id,
            "created_manager_objects": len(create_rows) + created_roles + created_assignments,
            "created_identity_objects": created_identity,
            "reused_objects": report["summary"].get("reuse", 0),
            "pending_sync": sorted(pending_sync),
        }


adapter_registry.register(ClusterImportExportAdapter())
