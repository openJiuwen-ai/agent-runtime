"""Replay stored Manager policy configuration when a Gateway comes online."""

from typing import TypedDict

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.infrastructure.logger import get_logger
from manager_server.manager_config_push import gateway_request
from manager_server.models.quota_models import (
    TEAM_QUOTA_POLICY_TABLE_DEF,
    TEAM_SWARMFLOW_POLICY_TABLE_DEF,
    WORKSPACE_QUOTA_GRANT_TABLE_DEF,
    WORKSPACE_QUOTA_POLICY_TABLE_DEF,
)

from . import team_quota_policy, team_swarmflow_policy, workspace_quota_grant, workspace_quota_policy


logger = get_logger(__name__)


class QuotaPolicySyncResult(TypedDict):
    synced: int
    failed_policy_ids: list[str]


def _row_id(row: object, *names: str) -> str:
    for name in names:
        value = getattr(row, name, None)
        if value:
            return str(value)
        if isinstance(row, dict) and row.get(name):
            return str(row.get(name))
    return ""


async def sync_quota_policies_to_gateway(
    handler: DBHandler, cluster_id: str,
) -> dict[str, QuotaPolicySyncResult]:
    """Replay each policy and grant; report successful and failed writes per table."""
    policies = (
        (
            WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name,
            workspace_quota_policy.gateway_upsert_request,
            ("policy_id",),
        ),
        (
            WORKSPACE_QUOTA_GRANT_TABLE_DEF.table_name,
            workspace_quota_grant.gateway_upsert_request,
            ("grant_id",),
        ),
        (
            TEAM_QUOTA_POLICY_TABLE_DEF.table_name,
            team_quota_policy.gateway_upsert_request,
            ("policy_id",),
        ),
        (
            TEAM_SWARMFLOW_POLICY_TABLE_DEF.table_name,
            team_swarmflow_policy.gateway_upsert_request,
            ("policy_id",),
        ),
    )
    result: dict[str, QuotaPolicySyncResult] = {}
    page_size = 500
    for table, gateway_upsert, id_fields in policies:
        offset = 0
        synced = 0
        failed_policy_ids: list[str] = []
        while True:
            rows = await handler.list_records(
                table, {"cluster_id": cluster_id}, limit=page_size, offset=offset,
                order_by=[("id", True)],
            )
            for row in rows:
                row_id = _row_id(row, *id_fields)
                source = str(
                    getattr(row, "source", None)
                    or (row.get("source") if isinstance(row, dict) else "")
                    or ""
                ).strip().lower()
                order_num = str(
                    getattr(row, "source_order_num", None)
                    or (row.get("source_order_num") if isinstance(row, dict) else "")
                    or ""
                ).strip()
                if table == WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name and (
                    source == "approval" or order_num
                ):
                    continue
                try:
                    path, body = gateway_upsert(row)
                    await gateway_request(cluster_id, "PUT", path, body)
                except (KeyError, TypeError, ValueError) as exc:
                    failed_policy_ids.append(row_id)
                    logger.warning(
                        "Quota policy replay failed cluster_id=%s table=%s policy_id=%s error_type=%s",
                        cluster_id, table, row_id, type(exc).__name__,
                    )
                else:
                    synced += 1
            offset += len(rows)
            if len(rows) < page_size:
                break
        result[table] = {"synced": synced, "failed_policy_ids": failed_policy_ids}
    return result
