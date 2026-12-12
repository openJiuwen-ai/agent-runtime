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


# --- 请求体 schema：Agent 两项上限必填（缺键 8/32 兜底），仅 Token 预算可留空 ---


def test_upsert_body_fills_default_agent_caps():
    """Agent 上限为必填域：缺键以默认值 8/32 兜底（与 max_workflows 同构）。

    2026-12-12 产品决策，替代此前「缺键保持 None 沿用引擎默认」语义。
    """
    from manager_server.schemas.template_schemas import SwarmflowConfig

    dumped = SwarmflowConfig.model_validate({"max_workflows": 8}).model_dump()
    assert dumped["agents_per_run"] == 8
    assert dumped["max_agents_total"] == 32
    # Token 预算仍为可选：留空（null）表示沿用部署侧底座
    assert dumped["swarmflow_budget"] is None


def test_upsert_body_treats_null_agent_caps_as_defaults():
    """存量行 JSON 为旧 schema model_dump 落库形态（显式 null），与缺键同义兜底默认值。"""
    from manager_server.schemas.template_schemas import SwarmflowConfig

    dumped = SwarmflowConfig.model_validate(
        {"agents_per_run": None, "max_agents_total": None}
    ).model_dump()
    assert dumped["agents_per_run"] == 8
    assert dumped["max_agents_total"] == 32


def test_upsert_body_accepts_legacy_null_payload_for_import():
    """集群导入复用本 body 校验存量导出 JSON（core/import_export/cluster.py）：显式 null 不再 422。"""
    from manager_server.schemas.quota_schemas import TeamSwarmflowPolicyUpsertBody

    body = TeamSwarmflowPolicyUpsertBody.model_validate(
        {
            "policy_name": "team-swarmflow",
            "policy_desc": None,
            "match_expr": [],
            "priority": 0,
            "swarmflow": {
                "allowed": True,
                "default_enabled": False,
                "max_workflows": 16,
                "agents_per_run": None,
                "max_agents_total": None,
                "swarmflow_budget": None,
            },
            "enabled": True,
        }
    )

    dumped = body.swarmflow.model_dump() if body.swarmflow is not None else {}
    assert dumped["agents_per_run"] == 8
    assert dumped["max_agents_total"] == 32
    assert dumped["swarmflow_budget"] is None


@pytest.mark.parametrize(
    ("agents_per_run", "max_agents_total"),
    [(8, 32), (32, 32), (1, 100_000), (10_000, 100_000)],
)
def test_upsert_body_accepts_independent_bounds(agents_per_run, max_agents_total):
    """schema 仅做独立取值边界；与总量的关系校验在服务层按是否修改执行。"""
    from manager_server.schemas.template_schemas import SwarmflowConfig

    dumped = SwarmflowConfig.model_validate(
        {"agents_per_run": agents_per_run, "max_agents_total": max_agents_total}
    ).model_dump()
    assert dumped["agents_per_run"] == agents_per_run
    assert dumped["max_agents_total"] == max_agents_total


# --- 服务层关系校验：仅在实际修改 Agent 两项时强制，存量越界行原样回传放行 ---


@pytest.mark.asyncio
async def test_upsert_rejects_new_policy_exceeding_total():
    """新建策略即超出关系（64 > 32）时拒绝，Gateway 与落库均不发生。"""
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)

    with patch(_GW, new_callable=AsyncMock) as gw_mock:
        with pytest.raises(ValueError, match="must not exceed"):
            await TeamSwarmflowPolicyService(handler).upsert(
                cluster_id="cluster_01",
                swarmflow={
                    "allowed": True,
                    "default_enabled": False,
                    "max_workflows": 16,
                    "agents_per_run": 64,
                    "max_agents_total": 32,
                },
            )
    gw_mock.assert_not_awaited()
    handler.create.assert_not_awaited()
    handler.update.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_allows_legacy_violating_pair_when_unchanged():
    """存量越界行（旧 schema 合法的 64/32）原样回传（启用开关场景）：放行且两项值不变。"""
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    legacy = {
        "allowed": True,
        "default_enabled": False,
        "max_workflows": 16,
        "agents_per_run": 64,
        "max_agents_total": 32,
    }
    handler = AsyncMock()
    handler.get = AsyncMock(
        return_value={"cluster_id": "cluster_01", "policy_id": "p1", "swarmflow": dict(legacy)}
    )
    handler.update = AsyncMock(side_effect=lambda _t, _f, row: {**dict(row)})

    with patch(_GW, new_callable=AsyncMock, return_value={"success_flag": True}):
        result = await TeamSwarmflowPolicyService(handler).upsert(
            cluster_id="cluster_01",
            policy_id="p1",
            swarmflow=dict(legacy),
        )

    assert result["swarmflow"]["agents_per_run"] == 64
    assert result["swarmflow"]["max_agents_total"] == 32


@pytest.mark.asyncio
async def test_upsert_rejects_changed_pair_exceeding_total():
    """存量越界行本次改动了这两项且仍越界：拒绝且不推 Gateway。"""
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    handler = AsyncMock()
    handler.get = AsyncMock(
        return_value={
            "cluster_id": "cluster_01",
            "policy_id": "p1",
            "swarmflow": {
                "allowed": True,
                "default_enabled": False,
                "max_workflows": 16,
                "agents_per_run": 64,
                "max_agents_total": 32,
            },
        }
    )

    with patch(_GW, new_callable=AsyncMock) as gw_mock:
        with pytest.raises(ValueError, match="must not exceed"):
            await TeamSwarmflowPolicyService(handler).upsert(
                cluster_id="cluster_01",
                policy_id="p1",
                swarmflow={
                    "allowed": True,
                    "default_enabled": False,
                    "max_workflows": 16,
                    "agents_per_run": 100,
                    "max_agents_total": 32,
                },
            )
    gw_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_allows_legacy_null_row_toggle():
    """存量显式 null 行经 router 兜底为 8/32 后回传（启用开关场景）：可正常启停。"""
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    handler = AsyncMock()
    handler.get = AsyncMock(
        return_value={
            "cluster_id": "cluster_01",
            "policy_id": "p1",
            "swarmflow": {
                "allowed": True,
                "default_enabled": False,
                "max_workflows": 16,
                "agents_per_run": None,
                "max_agents_total": None,
                "swarmflow_budget": None,
            },
        }
    )
    handler.update = AsyncMock(side_effect=lambda _t, _f, row: {**dict(row)})

    with patch(_GW, new_callable=AsyncMock, return_value={"success_flag": True}):
        result = await TeamSwarmflowPolicyService(handler).upsert(
            cluster_id="cluster_01",
            policy_id="p1",
            swarmflow={
                "allowed": True,
                "default_enabled": False,
                "max_workflows": 16,
                "agents_per_run": 8,
                "max_agents_total": 32,
                "swarmflow_budget": None,
            },
        )

    assert result["swarmflow"]["agents_per_run"] == 8
    assert result["swarmflow"]["max_agents_total"] == 32


@pytest.mark.asyncio
async def test_upsert_allows_legacy_half_null_row_toggle():
    """存量仅填单工作流上限的行（max_agents_total 为 null）：兜底 32 后与本次原样对齐，放行。"""
    from manager_server.core.quota.team_swarmflow_policy import TeamSwarmflowPolicyService

    handler = AsyncMock()
    handler.get = AsyncMock(
        return_value={
            "cluster_id": "cluster_01",
            "policy_id": "p1",
            "swarmflow": {
                "allowed": True,
                "default_enabled": False,
                "max_workflows": 16,
                "agents_per_run": 64,
                "max_agents_total": None,
            },
        }
    )
    handler.update = AsyncMock(side_effect=lambda _t, _f, row: {**dict(row)})

    with patch(_GW, new_callable=AsyncMock, return_value={"success_flag": True}):
        result = await TeamSwarmflowPolicyService(handler).upsert(
            cluster_id="cluster_01",
            policy_id="p1",
            swarmflow={
                "allowed": True,
                "default_enabled": False,
                "max_workflows": 16,
                "agents_per_run": 64,
                "max_agents_total": 32,
            },
        )

    assert result["swarmflow"]["agents_per_run"] == 64
    assert result["swarmflow"]["max_agents_total"] == 32


def test_upsert_body_budget_allows_int32_max():
    """Token 预算上限放宽为整数类型上限：INT32_MAX 可保存，超界 422。"""
    from pydantic import ValidationError

    from manager_server.schemas.common_schemas import INT32_MAX
    from manager_server.schemas.template_schemas import SwarmflowConfig

    dumped = SwarmflowConfig.model_validate({"swarmflow_budget": INT32_MAX}).model_dump()
    assert dumped["swarmflow_budget"] == INT32_MAX
    with pytest.raises(ValidationError):
        SwarmflowConfig.model_validate({"swarmflow_budget": INT32_MAX + 1})


@pytest.mark.parametrize("field", ["agents_per_run", "max_agents_total", "swarmflow_budget"])
def test_upsert_body_still_rejects_non_positive_caps(field):
    """必填或可选均不放开取值边界：0 / 负数仍须 422。"""
    from pydantic import ValidationError

    from manager_server.schemas.template_schemas import SwarmflowConfig

    for bad in (0, -1):
        with pytest.raises(ValidationError):
            SwarmflowConfig.model_validate({field: bad})
