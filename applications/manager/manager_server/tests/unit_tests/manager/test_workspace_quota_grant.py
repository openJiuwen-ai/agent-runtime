# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""工作区配额授权：审批写入、三元组选路与列表。"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_upsert_from_approval_creates_grant_with_qp_id():
    from manager_server.core.quota.workspace_quota_grant import WorkspaceQuotaGrantService

    handler = AsyncMock()
    handler.list_records = AsyncMock(return_value=[])
    handler.create = AsyncMock(side_effect=lambda _table, row: row)

    grant = await WorkspaceQuotaGrantService(handler).upsert_from_approval(
        cluster_id="cluster_01",
        user_id="u_app",
        group_id="g_sales",
        bot_id="bot_writer",
        limit_bytes=20_000,
        source_order_num="apr_01",
        actor_id="u_admin",
        grant_id="qp_01",
    )
    assert grant["grant_id"] == "qp_01"
    assert grant["locked"] is True
    assert grant["limit_bytes"] == 20_000
    handler.create.assert_awaited()


@pytest.mark.asyncio
async def test_effective_prefers_enabled_grant_over_admin_policy():
    from manager_server.core.quota.workspace_quota_policy import WorkspaceQuotaPolicyService

    handler = AsyncMock()

    async def _list(table, filters=None, **_kwargs):
        if table == "workspace_quota_grant":
            return [
                {
                    "grant_id": "qp_grant",
                    "cluster_id": "cluster_01",
                    "user_id": "u_123",
                    "group_id": "g_sales",
                    "bot_id": "bot_writer",
                    "limit_bytes": 99_000,
                    "soft_percent": 80,
                    "hard_percent": 100,
                    "enabled": True,
                }
            ]
        return [
            {
                "policy_id": "wide",
                "priority": 1,
                "enabled": True,
                "match_expr": [],
                "limit_bytes": 1_000,
                "soft_percent": 80,
                "hard_percent": 100,
                "source": "manual",
            }
        ]

    handler.list_records = AsyncMock(side_effect=_list)
    data = await WorkspaceQuotaPolicyService(handler).effective(
        cluster_id="cluster_01",
        user_id="u_123",
        group_id="g_sales",
        bot_id="bot_writer",
    )
    assert data is not None
    assert data["source_policy_id"] == "qp_grant"
    assert data["limit_bytes"] == 99_000


@pytest.mark.asyncio
async def test_list_grants_filters_and_pages():
    from manager_server.core.quota.workspace_quota_grant import WorkspaceQuotaGrantService

    rows = [
        {
            "grant_id": "qp_a",
            "cluster_id": "cluster_01",
            "user_id": "alice",
            "group_id": "g_sales",
            "bot_id": "bot_a",
            "limit_bytes": 1000,
            "soft_percent": 80,
            "hard_percent": 100,
            "source_order_num": "apr_a",
            "enabled": True,
            "updated_at": None,
        },
        {
            "grant_id": "qp_b",
            "cluster_id": "cluster_01",
            "user_id": "bob",
            "group_id": "g_eng",
            "bot_id": "bot_b",
            "limit_bytes": 2000,
            "soft_percent": 80,
            "hard_percent": 100,
            "source_order_num": "apr_b",
            "enabled": False,
            "updated_at": None,
        },
    ]
    handler = AsyncMock()
    handler.list_records = AsyncMock(return_value=rows)
    data = await WorkspaceQuotaGrantService(handler).list_grants(
        cluster_id="cluster_01",
        search="alice",
    )
    assert data["total"] == 1
    assert data["items"][0]["grant_id"] == "qp_a"

    grant_id_only = await WorkspaceQuotaGrantService(handler).list_grants(
        cluster_id="cluster_01",
        search="qp_a",
    )
    assert grant_id_only["total"] == 0


@pytest.mark.asyncio
async def test_migrate_moves_leftover_approval_policy_into_grant_table():
    from manager_server.core.quota.workspace_quota_grant import (
        migrate_approval_policies_to_grants,
    )

    leftover = {
        "policy_id": "qp_old",
        "cluster_id": "cluster_01",
        "match_expr": "user_id == 'u_123' and group_id == 'g_sales' and bot_id == 'bot_writer'",
        "limit_bytes": 20_000,
        "soft_percent": 80,
        "hard_percent": 100,
        "source": "approval",
        "source_order_num": "apr_01",
        "enabled": True,
        "created_at": None,
        "created_by": "u_admin",
        "updated_at": None,
        "updated_by": "u_admin",
    }
    handler = AsyncMock()
    handler.list_records = AsyncMock(side_effect=[[leftover], []])
    handler.get = AsyncMock(return_value=None)
    handler.create = AsyncMock(side_effect=lambda _table, row: row)
    handler.delete = AsyncMock(return_value=True)

    moved = await migrate_approval_policies_to_grants(handler)
    assert moved == 1
    created = handler.create.await_args.args[1]
    assert created["grant_id"] == "qp_old"
    assert created["user_id"] == "u_123"
    handler.delete.assert_awaited_with("workspace_quota_policy", {"policy_id": "qp_old"})


@pytest.mark.asyncio
async def test_migrate_keeps_zero_soft_percent():
    from manager_server.core.quota.workspace_quota_grant import (
        migrate_approval_policies_to_grants,
    )

    leftover = {
        "policy_id": "qp_old",
        "cluster_id": "cluster_01",
        "match_expr": "user_id == 'u_123' and group_id == 'g_sales' and bot_id == 'bot_writer'",
        "limit_bytes": 20_000,
        "soft_percent": 0,
        "hard_percent": 100,
        "source": "approval",
        "source_order_num": "apr_01",
        "enabled": True,
        "created_at": None,
        "created_by": "u_admin",
        "updated_at": None,
        "updated_by": "u_admin",
    }
    handler = AsyncMock()
    handler.list_records = AsyncMock(side_effect=[[leftover], []])
    handler.get = AsyncMock(return_value=None)
    handler.create = AsyncMock(side_effect=lambda _table, row: row)
    handler.delete = AsyncMock(return_value=True)

    moved = await migrate_approval_policies_to_grants(handler)
    assert moved == 1
    created = handler.create.await_args.args[1]
    assert created["soft_percent"] == 0
    assert created["hard_percent"] == 100


@pytest.mark.asyncio
async def test_migrate_skips_bad_row_and_moves_the_rest():
    from manager_server.core.quota.workspace_quota_grant import (
        migrate_approval_policies_to_grants,
    )

    bad = {
        "policy_id": "qp_bad",
        "cluster_id": "cluster_01",
        "match_expr": "user_id == 'u_123' and group_id == 'g_sales' and bot_id == 'bot_writer'",
        "limit_bytes": 20_000,
        "soft_percent": "bad",
        "hard_percent": 100,
        "source": "approval",
        "source_order_num": "apr_bad",
        "enabled": True,
    }
    good = {
        "policy_id": "qp_good",
        "cluster_id": "cluster_01",
        "match_expr": "user_id == 'u_456' and group_id == 'g_sales' and bot_id == 'bot_writer'",
        "limit_bytes": 20_000,
        "soft_percent": 80,
        "hard_percent": 100,
        "source": "approval",
        "source_order_num": "apr_good",
        "enabled": True,
        "created_at": None,
        "created_by": "u_admin",
        "updated_at": None,
        "updated_by": "u_admin",
    }
    handler = AsyncMock()
    handler.list_records = AsyncMock(side_effect=[[bad, good], []])
    handler.create = AsyncMock(side_effect=lambda _table, row: row)
    handler.delete = AsyncMock(return_value=True)

    moved = await migrate_approval_policies_to_grants(handler)
    assert moved == 1
    created = handler.create.await_args.args[1]
    assert created["grant_id"] == "qp_good"
    handler.delete.assert_awaited_once_with(
        "workspace_quota_policy", {"policy_id": "qp_good"},
    )

