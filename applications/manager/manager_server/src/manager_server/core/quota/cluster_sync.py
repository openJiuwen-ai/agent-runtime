"""Replay stored Manager policy configuration when a Gateway comes online."""

from typing import TypedDict

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.infrastructure.logger import get_logger
from manager_server.manager_config_push import gateway_request
from manager_server.models.quota_models import (
    TEAM_QUOTA_POLICY_TABLE_DEF,
    TEAM_SWARMFLOW_POLICY_TABLE_DEF,
    WORKSPACE_QUOTA_POLICY_TABLE_DEF,
)

from . import team_quota_policy, team_swarmflow_policy, workspace_quota_policy


logger = get_logger(__name__)


class QuotaPolicySyncResult(TypedDict):
    synced: int
    failed_policy_ids: list[str]


async def sync_quota_policies_to_gateway(
    handler: DBHandler, cluster_id: str,
) -> dict[str, QuotaPolicySyncResult]:
    """Replay each policy and report both successful and failed writes per table."""
    policies = (
        (WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name, workspace_quota_policy.gateway_upsert_request),
        (TEAM_QUOTA_POLICY_TABLE_DEF.table_name, team_quota_policy.gateway_upsert_request),
        (TEAM_SWARMFLOW_POLICY_TABLE_DEF.table_name, team_swarmflow_policy.gateway_upsert_request),
    )
    result: dict[str, QuotaPolicySyncResult] = {}
    page_size = 500
    for table, gateway_upsert in policies:
        offset = 0
        synced = 0
        failed_policy_ids: list[str] = []
        while True:
            rows = await handler.list_records(
                table, {"cluster_id": cluster_id}, limit=page_size, offset=offset,
                order_by=[("id", True)],
            )
            for row in rows:
                try:
                    path, body = gateway_upsert(row)
                    await gateway_request(cluster_id, "PUT", path, body)
                except (KeyError, TypeError, ValueError) as exc:
                    policy_id = row.policy_id
                    failed_policy_ids.append(policy_id)
                    logger.warning(
                        "Quota policy replay failed cluster_id=%s table=%s policy_id=%s error_type=%s",
                        cluster_id, table, policy_id, type(exc).__name__,
                    )
                else:
                    synced += 1
            offset += len(rows)
            if len(rows) < page_size:
                break
        result[table] = {"synced": synced, "failed_policy_ids": failed_policy_ids}
    return result
