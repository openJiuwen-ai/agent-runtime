"""集群草稿/版本快照采集与下发写回。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.application_config.audit_log_config import AuditLogConfigService
from manager_server.core.application_config.content_masking_config import (
    ContentMaskingConfigService,
)
from manager_server.core.application_config.cron_policy import CronPolicyService
from manager_server.core.application_config.log_masking_rule import (
    LogMaskingRuleService,
    assert_unique_enabled_log_masking_priorities,
)
from manager_server.core.application_config.logging_config import LoggingConfigService
from manager_server.core.application_config.memory_config import MemoryConfigService
from manager_server.core.application_config.memory_service import MemoryService
from manager_server.core.application_config.model_response_language_default import (
    ModelResponseLanguageDefaultService,
)
from manager_server.core.application_config.task_memory_config import TaskMemoryConfigService
from manager_server.core.application_config.user_preference_default import (
    UserPreferenceDefaultService,
)
from manager_server.core.config_version.common import LIST_CAP, as_dict, as_list, json_safe, row_get
from manager_server.core.instance.instance_service import InstanceService
from manager_server.core.instance_access.instance_grant_service import (
    SUBJECT_ORG,
    SUBJECT_USER,
    InstanceGrantService,
)
from manager_server.core.instance_resource.instance_agent_resource_service import (
    grant_out as agent_resource_out,
)
from manager_server.core.instance_resource.instance_service_resource_service import (
    grant_out as service_resource_out,
)
from manager_server.core.quota.team_quota_policy import TeamQuotaPolicyService
from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService
from manager_server.core.quota.workspace_quota_policy import WorkspaceQuotaPolicyService
from manager_server.infrastructure.utils import utc_now
from manager_server.models.application_config_models import (
    _MEMORY_CONFIG_TABLE_DEF,
    _TASK_MEMORY_CONFIG_TABLE_DEF,
    AUDIT_LOG_CONFIG_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    LOG_MASKING_RULE_TABLE_DEF,
    LOGGING_CONFIG_TABLE_DEF,
    MODEL_RESPONSE_LANGUAGE_DEFAULT_TABLE_DEF,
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
from manager_server.schemas.application_config_schemas import LogMaskingRuleListQuery
from manager_server.schemas.quota_schemas import WorkspaceQuotaPolicyListQuery

_AGENT_TABLE = INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name
_SERVICE_TABLE = INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name
_GRANT_TABLE = INSTANCE_GRANT_TABLE_DEF.table_name
_INFO_TABLE = INSTANCE_INFO_TABLE_DEF.table_name


def empty_other_config() -> dict[str, Any]:
    return {
        "log_masking_rules": [],
        "content_masking": None,
        "logging": None,
        "audit_log": None,
        "user_preference_default": None,
        "model_response_language_default": None,
        "cron_policy": None,
        "memory": None,
        "task_memory": None,
        "memory_service": [],
        "workspace_quota_policies": [],
        "team_quota_policies": [],
        "team_swarmflow_policies": [],
    }


def empty_admission() -> dict[str, Any]:
    return {"users": [], "orgs": []}


def _parse_dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


async def _list_rows(handler: DBHandler, table: str, cluster_id: str) -> list[Any]:
    return await handler.list_records(
        table, {"cluster_id": cluster_id}, limit=LIST_CAP, offset=0
    )


async def capture_cluster_snapshots(handler: DBHandler, cluster_id: str) -> dict[str, Any]:
    detail = await InstanceService(handler).get(cluster_id)
    if detail is None:
        raise LookupError(f"unknown cluster_id={cluster_id!r}")
    dumped = detail.model_dump(mode="json") if hasattr(detail, "model_dump") else dict(detail)
    basic = {
        "cluster_id": dumped.get("cluster_id"),
        "cluster_name": dumped.get("cluster_name"),
        "description": dumped.get("description"),
        "namespace": dumped.get("namespace"),
        "space_id": dumped.get("space_id"),
        "gateway_host": dumped.get("gateway_host"),
        "runtime_host": dumped.get("runtime_host"),
        "data": dumped.get("data"),
    }

    grant_svc = InstanceGrantService(handler)
    admission = {
        "users": await grant_svc.list_grants(cluster_id, SUBJECT_USER),
        "orgs": await grant_svc.list_grants(cluster_id, SUBJECT_ORG),
    }

    agent_rows = await _list_rows(handler, _AGENT_TABLE, cluster_id)
    agents = []
    for row in agent_rows:
        item = agent_resource_out(row)
        item["ref_version"] = row_get(row, "reserve1")
        agents.append(item)

    runtime_rows = await _list_rows(handler, _SERVICE_TABLE, cluster_id)
    runtimes = []
    for row in runtime_rows:
        item = service_resource_out(row)
        item["ref_version"] = row_get(row, "reserve1")
        runtimes.append(item)

    other = empty_other_config()
    masking = await LogMaskingRuleService(handler).list(cluster_id, LogMaskingRuleListQuery())
    other["log_masking_rules"] = masking.get("items") or []
    other["content_masking"] = await ContentMaskingConfigService(handler).get(cluster_id)
    other["logging"] = await LoggingConfigService(handler).get(cluster_id)
    other["audit_log"] = await AuditLogConfigService(handler).get(cluster_id)
    other["user_preference_default"] = await UserPreferenceDefaultService(handler).get(cluster_id)
    other["model_response_language_default"] = await ModelResponseLanguageDefaultService(
        handler
    ).get(cluster_id)
    other["cron_policy"] = await CronPolicyService(handler).get(cluster_id)
    other["memory"] = await MemoryConfigService(handler).get(cluster_id)
    other["memory_service"] = await MemoryService(handler).snapshot_profiles(cluster_id)
    try:
        other["task_memory"] = await TaskMemoryConfigService(handler).get(cluster_id)
    except ValueError:
        other["task_memory"] = None
    workspace_items: list[Any] = []
    page = 1
    while True:
        workspace = await WorkspaceQuotaPolicyService(handler).list_policies(
            cluster_id=cluster_id,
            query=WorkspaceQuotaPolicyListQuery(page=page, page_size=200),
        )
        batch = workspace.get("items") or []
        workspace_items.extend(batch)
        total = int(workspace.get("total") or len(workspace_items))
        if len(workspace_items) >= total or not batch:
            break
        page += 1
    other["workspace_quota_policies"] = workspace_items
    other["team_quota_policies"] = (
        await TeamQuotaPolicyService(handler).list_policies(cluster_id=cluster_id)
    ).get("items") or []
    other["team_swarmflow_policies"] = (
        await TeamSwarmflowPolicyService(handler).list_policies(cluster_id=cluster_id)
    ).get("items") or []

    return json_safe(
        {
            "basic_snapshot": basic,
            "admission_snapshot": admission,
            "agent_resource_snapshot": agents,
            "runtime_resource_snapshot": runtimes,
            "other_config_snapshot": other,
        }
    )


def _is_leftover_approval_quota_row(row: Any) -> bool:
    source = str(row_get(row, "source") or "").strip().lower()
    order_num = str(row_get(row, "source_order_num") or "").strip()
    return source == "approval" or bool(order_num)


async def _delete_cluster_rows(handler: DBHandler, table: str, cluster_id: str) -> None:
    rows = await _list_rows(handler, table, cluster_id)
    for row in rows:
        pk = row_get(row, "id")
        if pk is not None:
            await handler.delete(table, {"id": pk})


async def _delete_admin_workspace_quota_rows(
    handler: DBHandler, cluster_id: str,
) -> None:
    """Replace admin policies only; leftover approval rows stay until migrated."""
    table = WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name
    rows = await _list_rows(handler, table, cluster_id)
    for row in rows:
        if _is_leftover_approval_quota_row(row):
            continue
        pk = row_get(row, "id")
        if pk is not None:
            await handler.delete(table, {"id": pk})


async def _upsert_singleton(
    handler: DBHandler,
    table: str,
    cluster_id: str,
    payload: dict[str, Any] | None,
    columns: tuple[str, ...],
) -> None:
    if not payload:
        return
    now = utc_now()
    existing = await handler.get(table, {"cluster_id": cluster_id})
    data = {key: payload.get(key) for key in columns if key in payload or existing is None}
    data["cluster_id"] = cluster_id
    data["updated_at"] = now
    if existing is None:
        data["created_at"] = now
        await handler.create(table, data)
        return
    await handler.update(table, {"cluster_id": cluster_id}, data)


async def apply_cluster_snapshots(
    handler: DBHandler,
    cluster_id: str,
    snapshots: dict[str, Any],
    *,
    actor_id: str | None = None,
) -> None:
    other_for_check = as_dict(snapshots.get("other_config_snapshot")) or empty_other_config()
    assert_unique_enabled_log_masking_priorities(
        as_list(other_for_check.get("log_masking_rules"))
    )

    basic = as_dict(snapshots.get("basic_snapshot"))
    info_updates: dict[str, Any] = {"updated_at": utc_now()}
    if actor_id:
        info_updates["updated_by"] = actor_id
    for key in ("cluster_name", "description", "namespace", "space_id", "gateway_host", "runtime_host", "data"):
        if key in basic:
            info_updates[key] = basic.get(key)
    await handler.update(_INFO_TABLE, {"cluster_id": cluster_id}, info_updates)

    await _delete_cluster_rows(handler, _GRANT_TABLE, cluster_id)
    admission = as_dict(snapshots.get("admission_snapshot"))
    now = utc_now()
    for subject_type, key in ((SUBJECT_USER, "users"), (SUBJECT_ORG, "orgs")):
        for item in as_list(admission.get(key)):
            if not isinstance(item, dict):
                continue
            subject_id = str(item.get("subject_id") or item.get("user_id") or item.get("org_id") or "").strip()
            if not subject_id:
                continue
            await handler.create(
                _GRANT_TABLE,
                {
                    "cluster_id": cluster_id,
                    "subject_type": subject_type,
                    "subject_id": subject_id,
                    "granted_by": item.get("granted_by") or actor_id,
                    "login_policy": item.get("login_policy") or "allow",
                    "expires_at": _parse_dt(item.get("expires_at")),
                    "enabled": bool(item.get("enabled", True)),
                    "created_at": now,
                    "updated_at": now,
                },
            )

    await _delete_cluster_rows(handler, _AGENT_TABLE, cluster_id)
    for item in as_list(snapshots.get("agent_resource_snapshot")):
        if not isinstance(item, dict):
            continue
        resource_id = str(item.get("resource_id") or "").strip()
        template_id = str(item.get("ref_template_id") or "").strip()
        if not resource_id or not template_id:
            continue
        await handler.create(
            _AGENT_TABLE,
            {
                "cluster_id": cluster_id,
                "resource_id": resource_id,
                "resource_name": item.get("resource_name") or resource_id,
                "resource_desc": item.get("resource_desc"),
                "ref_template_id": template_id,
                "match_expr": item.get("match_expr") or [],
                "granted_by": item.get("granted_by"),
                "expires_at": _parse_dt(item.get("expires_at")),
                "enabled": bool(item.get("enabled", True)),
                "data": item.get("data"),
                "reserve1": item.get("ref_version"),
                "created_at": now,
                "updated_at": now,
            },
        )

    await _delete_cluster_rows(handler, _SERVICE_TABLE, cluster_id)
    for item in as_list(snapshots.get("runtime_resource_snapshot")):
        if not isinstance(item, dict):
            continue
        resource_id = str(item.get("resource_id") or "").strip()
        template_id = str(item.get("ref_template_id") or "").strip()
        if not resource_id or not template_id:
            continue
        await handler.create(
            _SERVICE_TABLE,
            {
                "cluster_id": cluster_id,
                "resource_id": resource_id,
                "resource_name": item.get("resource_name") or resource_id,
                "resource_desc": item.get("resource_desc"),
                "ref_template_id": template_id,
                "match_expr": item.get("match_expr") or [],
                "priority": int(item.get("priority") or 0),
                "granted_by": item.get("granted_by"),
                "expires_at": _parse_dt(item.get("expires_at")),
                "enabled": bool(item.get("enabled", True)),
                "data": item.get("data"),
                "reserve1": item.get("ref_version"),
                "created_at": now,
                "updated_at": now,
            },
        )

    other = as_dict(snapshots.get("other_config_snapshot")) or empty_other_config()
    await _upsert_singleton(
        handler,
        LOGGING_CONFIG_TABLE_DEF.table_name,
        cluster_id,
        as_dict(other.get("logging")) or None,
        ("level", "console_level", "gateway", "channel", "agent_server", "full", "harness"),
    )
    await _upsert_singleton(
        handler,
        CONTENT_MASKING_CONFIG_TABLE_DEF.table_name,
        cluster_id,
        as_dict(other.get("content_masking")) or None,
        ("enabled", "rules", "source", "revision"),
    )
    await _upsert_singleton(
        handler,
        AUDIT_LOG_CONFIG_TABLE_DEF.table_name,
        cluster_id,
        as_dict(other.get("audit_log")) or None,
        (
            "schema_version",
            "otel_enabled",
            "otel_endpoint",
            "otel_protocol",
            "data_center",
            "system_code",
            "node",
            "ntp_servers",
            "ntp_sync_interval",
            "ntp_max_offset_ms",
            "ntp_failover",
            "body",
            "source",
            "revision",
        ),
    )
    await _upsert_singleton(
        handler,
        USER_PREFERENCE_DEFAULT_TABLE_DEF.table_name,
        cluster_id,
        as_dict(other.get("user_preference_default")) or None,
        ("preferred_language", "extras"),
    )
    await _upsert_singleton(
        handler,
        MODEL_RESPONSE_LANGUAGE_DEFAULT_TABLE_DEF.table_name,
        cluster_id,
        as_dict(other.get("model_response_language_default")) or None,
        ("model_response_language",),
    )
    await _upsert_singleton(
        handler,
        CRON_POLICY_TABLE_DEF.table_name,
        cluster_id,
        as_dict(other.get("cron_policy")) or None,
        ("max_jobs_per_user",),
    )
    await _upsert_singleton(
        handler,
        _MEMORY_CONFIG_TABLE_DEF.table_name,
        cluster_id,
        as_dict(other.get("memory")) or None,
        ("body", "source", "revision"),
    )
    await _upsert_singleton(
        handler,
        _TASK_MEMORY_CONFIG_TABLE_DEF.table_name,
        cluster_id,
        as_dict(other.get("task_memory")) or None,
        (
            "enabled",
            "llm_model",
            "embedding_model",
            "api_key",
            "api_base",
            "retrieval_algo",
            "summary_algo",
        ),
    )
    # Older versions omit memory_service and must leave live Memory declarations unchanged.
    if "memory_service" in other:
        await MemoryService(handler).replace_profiles(
            cluster_id, as_list(other.get("memory_service")), actor_id or ""
        )

    await _delete_cluster_rows(handler, LOG_MASKING_RULE_TABLE_DEF.table_name, cluster_id)
    for item in as_list(other.get("log_masking_rules")):
        if not isinstance(item, dict) or not item.get("rule_id"):
            continue
        await handler.create(
            LOG_MASKING_RULE_TABLE_DEF.table_name,
            {
                "cluster_id": cluster_id,
                "rule_id": item.get("rule_id"),
                "rule_name": item.get("rule_name") or item.get("name") or item.get("rule_id"),
                "description": item.get("description"),
                "pattern": item.get("pattern") or "",
                "replacement": item.get("replacement") or "******",
                "priority": int(item.get("priority") or 0),
                "with_fingerprint": bool(item.get("with_fingerprint", False)),
                "source": item.get("source") or "custom",
                "enabled": bool(item.get("enabled", True)),
                "data": item.get("data"),
                "created_at": now,
                "updated_at": now,
            },
        )

    await _replace_policies(
        handler,
        WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name,
        cluster_id,
        as_list(other.get("workspace_quota_policies")),
        (
            "policy_id",
            "policy_name",
            "policy_desc",
            "match_expr",
            "priority",
            "limit_bytes",
            "soft_percent",
            "hard_percent",
            "source",
            "source_order_num",
            "enabled",
        ),
        actor_id,
    )
    await _replace_policies(
        handler,
        TEAM_QUOTA_POLICY_TABLE_DEF.table_name,
        cluster_id,
        as_list(other.get("team_quota_policies")),
        (
            "policy_id",
            "policy_name",
            "policy_desc",
            "match_expr",
            "priority",
            "max_teams_per_user",
            "max_teammates_per_team",
            "max_teams_per_org",
            "source",
            "enabled",
        ),
        actor_id,
    )
    await _replace_policies(
        handler,
        TEAM_SWARMFLOW_POLICY_TABLE_DEF.table_name,
        cluster_id,
        as_list(other.get("team_swarmflow_policies")),
        (
            "policy_id",
            "policy_name",
            "policy_desc",
            "match_expr",
            "priority",
            "swarmflow",
            "source",
            "enabled",
        ),
        actor_id,
    )


async def _replace_policies(
    handler: DBHandler,
    table: str,
    cluster_id: str,
    items: list[Any],
    columns: tuple[str, ...],
    actor_id: str | None,
) -> None:
    if table == WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name:
        await _delete_admin_workspace_quota_rows(handler, cluster_id)
    else:
        await _delete_cluster_rows(handler, table, cluster_id)
    now = utc_now()
    for item in items:
        if not isinstance(item, dict):
            continue
        row = {key: item.get(key) for key in columns}
        if not row.get("policy_id"):
            continue
        if table == WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name:
            source = str(item.get("source") or "").strip().lower()
            order_num = str(item.get("source_order_num") or "").strip()
            if source == "approval" or order_num:
                continue
            row["source"] = "manual"
            row["source_order_num"] = None
            try:
                if int(row.get("priority") or 0) < 0:
                    continue
            except (TypeError, ValueError):
                continue
        row.update(
            {
                "cluster_id": cluster_id,
                "created_at": now,
                "created_by": actor_id,
                "updated_at": now,
                "updated_by": actor_id,
            }
        )
        await handler.create(table, row)
