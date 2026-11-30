# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""团队 swarmflow 策略：先推 Gateway 再写 Manager。"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

pytestmark = pytest.mark.unit

_GW = "manager_server.core.quota.team_swarmflow_policy.gateway_request"

_SWARMFLOW = {
    "allowed": False,
    "default_enabled": True,
    "max_workflows": 2,
    "agents_per_run": 3,
    "max_agents_total": 4,
    "swarmflow_budget": 1000,
}


@pytest.mark.asyncio
async def test_upsert_pushes_gateway_before_manager_write():
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    handler = AsyncMock()
    handler.list_records = AsyncMock(return_value=[])
    handler.get = AsyncMock(return_value=None)
    order: list[str] = []

    async def _create(_table, row):
        order.append("create")
        return row

    handler.create = AsyncMock(side_effect=_create)

    async def _gw(*_args, **_kwargs):
        order.append("gateway")
        return {"success_flag": True}

    with patch(_GW, new_callable=AsyncMock, side_effect=_gw) as gw_mock:
        result = await TeamSwarmflowPolicyService(handler).upsert(
            cluster_id="cluster_01",
            policy_name="集群默认放开",
            policy_desc="测试描述",
            match_expr="group_id == 'g_sales'",
            priority=10,
            swarmflow=dict(_SWARMFLOW),
        )

    assert order == ["gateway", "create"]
    assert result["cluster_id"] == "cluster_01"
    assert result["swarmflow"] == _SWARMFLOW
    assert result["enabled"] is True
    args = gw_mock.await_args.args
    assert args[0] == "cluster_01"
    assert args[1] == "PUT"
    assert args[2] == "/api/v1/team-swarmflow/policies"
    # 推送体不含 cluster_id（网关即集群边界），swarmflow 整体 JSON 下发
    assert "cluster_id" not in args[3]
    assert args[3]["swarmflow"] == _SWARMFLOW
    assert args[3]["priority"] == 10


@pytest.mark.asyncio
async def test_upsert_allows_none_swarmflow_payload():
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    handler = AsyncMock()
    handler.list_records = AsyncMock(return_value=[])
    handler.get = AsyncMock(return_value=None)
    handler.create = AsyncMock(side_effect=lambda _t, row: row)

    with patch(_GW, new_callable=AsyncMock, return_value={"success_flag": True}):
        result = await TeamSwarmflowPolicyService(handler).upsert(
            cluster_id="cluster_01",
            match_expr=None,
            priority=0,
            swarmflow=None,
        )

    assert result["swarmflow"] is None


@pytest.mark.asyncio
async def test_upsert_rejects_invalid_match_expr():
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    handler = AsyncMock()
    handler.list_records = AsyncMock(return_value=[])

    with patch(_GW, new_callable=AsyncMock) as gw_mock:
        with pytest.raises(ValueError):
            await TeamSwarmflowPolicyService(handler).upsert(
                cluster_id="cluster_01",
                match_expr="service_id == 'x'",
                swarmflow=dict(_SWARMFLOW),
            )
    gw_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_does_not_write_manager_when_gateway_fails():
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    handler = AsyncMock()
    handler.list_records = AsyncMock(return_value=[])
    handler.get = AsyncMock(return_value=None)

    with patch(_GW, new_callable=AsyncMock, side_effect=RuntimeError("down")):
        with pytest.raises(ValueError, match="failed to sync to gateway"):
            await TeamSwarmflowPolicyService(handler).upsert(
                cluster_id="cluster_01",
                swarmflow=dict(_SWARMFLOW),
            )
    handler.create.assert_not_awaited()
    handler.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_rejects_cross_cluster_policy_id():
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    existing = {"cluster_id": "cluster_other", "policy_id": "p1"}
    handler = AsyncMock()
    handler.list_records = AsyncMock(return_value=[])
    handler.get = AsyncMock(return_value=existing)

    with patch(_GW, new_callable=AsyncMock, return_value={"success_flag": True}) as gw_mock:
        with pytest.raises(ValueError, match="does not belong"):
            await TeamSwarmflowPolicyService(handler).upsert(
                cluster_id="cluster_01",
                policy_id="p1",
                swarmflow=dict(_SWARMFLOW),
            )
    # 归属校验先于 Gateway 推送，避免在错误集群的 Gateway 上残留策略
    gw_mock.assert_not_awaited()
    handler.create.assert_not_awaited()
    handler.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_pushes_gateway_before_manager_delete():
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    existing = {"cluster_id": "cluster_01", "policy_id": "p1"}
    handler = AsyncMock()
    handler.get = AsyncMock(return_value=existing)
    order: list[str] = []

    async def _delete(_table, filters):
        order.append("delete")
        return existing

    handler.delete = AsyncMock(side_effect=_delete)

    async def _gw(*_args, **_kwargs):
        order.append("gateway")
        return {"success_flag": True}

    with patch(_GW, new_callable=AsyncMock, side_effect=_gw) as gw_mock:
        await TeamSwarmflowPolicyService(handler).delete("p1", cluster_id="cluster_01")

    assert order == ["gateway", "delete"]
    args = gw_mock.await_args.args
    assert args[1] == "DELETE"
    assert args[2] == "/api/v1/team-swarmflow/policies/p1"
