"""Replay stored Manager policy configuration when a Gateway comes online."""

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.manager_config_push import gateway_request

from . import team_quota_policy, team_swarmflow_policy, workspace_quota_policy


async def sync_quota_policies_to_gateway(handler: DBHandler, cluster_id: str) -> dict[str, int]:
    policies = (
        (workspace_quota_policy, workspace_quota_policy._GATEWAY_COLLECTION),
        (team_quota_policy, team_quota_policy._GATEWAY),
        (team_swarmflow_policy, team_swarmflow_policy._GATEWAY),
    )
    result: dict[str, int] = {}
    page_size = 500
    for policy, path in policies:
        offset = 0
        while True:
            rows = await handler.list_records(
                policy._TABLE, {"cluster_id": cluster_id}, limit=page_size, offset=offset,
                order_by=[("id", True)],
            )
            for row in rows:
                await gateway_request(cluster_id, "PUT", path, policy._gateway_body(policy._policy_dict(row)))
            offset += len(rows)
            if len(rows) < page_size:
                break
        result[policy._TABLE] = offset
    return result
