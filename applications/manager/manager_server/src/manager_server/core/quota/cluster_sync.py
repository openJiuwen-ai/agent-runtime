"""Replay stored Manager policy configuration when a Gateway comes online."""

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.manager_config_push import gateway_request
from manager_server.models.quota_models import (
    TEAM_QUOTA_POLICY_TABLE_DEF,
    TEAM_SWARMFLOW_POLICY_TABLE_DEF,
    WORKSPACE_QUOTA_POLICY_TABLE_DEF,
)

from . import team_quota_policy, team_swarmflow_policy, workspace_quota_policy


async def sync_quota_policies_to_gateway(handler: DBHandler, cluster_id: str) -> dict[str, int]:
    policies = (
        (WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name, workspace_quota_policy.gateway_upsert_request),
        (TEAM_QUOTA_POLICY_TABLE_DEF.table_name, team_quota_policy.gateway_upsert_request),
        (TEAM_SWARMFLOW_POLICY_TABLE_DEF.table_name, team_swarmflow_policy.gateway_upsert_request),
    )
    result: dict[str, int] = {}
    page_size = 500
    for table, gateway_upsert in policies:
        offset = 0
        while True:
            rows = await handler.list_records(
                table, {"cluster_id": cluster_id}, limit=page_size, offset=offset,
                order_by=[("id", True)],
            )
            for row in rows:
                path, body = gateway_upsert(row)
                await gateway_request(cluster_id, "PUT", path, body)
            offset += len(rows)
            if len(rows) < page_size:
                break
        result[table] = offset
    return result
