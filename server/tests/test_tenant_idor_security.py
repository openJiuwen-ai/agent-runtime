"""Security regression tests for cross-tenant IDOR protection on /api/v1/agents/{deployment_id}."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from openjiuwen_runtime.management.models.schemas import DeploymentInfo
from openjiuwen_runtime.server import main as server_main


def _make_deployment(user_id="tenant-a", space_id="space-a"):
    return SimpleNamespace(
        deployment_id="dep-001",
        name="demo-agent",
        deployment_status=SimpleNamespace(value="running"),
        url="http://127.0.0.1:9001",
        data={"port": 9001},
        deployment_type=SimpleNamespace(value="agent"),
        created_at="2026-12-05T00:00:00Z",
        updated_at="2026-12-05T00:00:00Z",
        user_id=user_id,
        space_id=space_id,
    )


def _req(user_id=None, space_id=None):
    return SimpleNamespace(state=SimpleNamespace(user_id=user_id, space_id=space_id))


def test_deployment_info_model_exposes_tenant_fields():
    assert "user_id" in DeploymentInfo.model_fields
    assert "space_id" in DeploymentInfo.model_fields


def test_fail_closed_when_deployment_missing_tenant_attributes():
    for bad_dep in (
        SimpleNamespace(deployment_id="dep-001"),
        {"user_id": "tenant-a", "space_id": "space-a"},
    ):
        fake_mgr = SimpleNamespace(
            get_deployment=AsyncMock(return_value=bad_dep),
            delete_deployment=AsyncMock(return_value=True),
        )
        with patch.object(server_main, "manager", fake_mgr):
            with pytest.raises(HTTPException) as exc_get:
                asyncio.run(server_main.get_agent(_req("tenant-a", "space-a"), "dep-001"))
            assert exc_get.value.status_code == 404

            with pytest.raises(HTTPException) as exc_del:
                asyncio.run(server_main.delete_agent(_req("tenant-a", "space-a"), "dep-001"))
            assert exc_del.value.status_code == 404
            fake_mgr.delete_deployment.assert_not_called()


def test_get_and_delete_agent_block_cross_tenant_and_anonymous_access():
    dep = _make_deployment(user_id="tenant-a", space_id="space-a")
    fake_mgr = SimpleNamespace(
        get_deployment=AsyncMock(return_value=dep),
        delete_deployment=AsyncMock(return_value=True),
    )

    with patch.object(server_main, "manager", fake_mgr):
        # Different tenant cannot read or delete
        with pytest.raises(HTTPException) as exc_get:
            asyncio.run(server_main.get_agent(_req("tenant-b", "space-b"), "dep-001"))
        assert exc_get.value.status_code == 404

        with pytest.raises(HTTPException) as exc_del:
            asyncio.run(server_main.delete_agent(_req("tenant-b", "space-b"), "dep-001"))
        assert exc_del.value.status_code == 404
        fake_mgr.delete_deployment.assert_not_called()

        # Anonymous request cannot read or delete owned deployment
        with pytest.raises(HTTPException) as exc_anon_get:
            asyncio.run(server_main.get_agent(_req(None, None), "dep-001"))
        assert exc_anon_get.value.status_code == 404

        with pytest.raises(HTTPException) as exc_anon_del:
            asyncio.run(server_main.delete_agent(_req(None, None), "dep-001"))
        assert exc_anon_del.value.status_code == 404
        fake_mgr.delete_deployment.assert_not_called()

        # Owner tenant succeeds on both GET and DELETE
        res = asyncio.run(server_main.get_agent(_req("tenant-a", "space-a"), "dep-001"))
        assert res["deployment_id"] == "dep-001"

        del_res = asyncio.run(server_main.delete_agent(_req("tenant-a", "space-a"), "dep-001"))
        assert del_res == {"message": "Deployment dep-001 deleted"}
        fake_mgr.delete_deployment.assert_awaited_once_with("dep-001")


def test_anonymous_deployment_cannot_be_accessed_by_other_tenant():
    anon_dep = _make_deployment(user_id=None, space_id=None)
    fake_mgr = SimpleNamespace(
        get_deployment=AsyncMock(return_value=anon_dep),
        delete_deployment=AsyncMock(return_value=True),
    )

    with patch.object(server_main, "manager", fake_mgr):
        with pytest.raises(HTTPException) as exc_get:
            asyncio.run(server_main.get_agent(_req("tenant-b", "space-b"), "dep-001"))
        assert exc_get.value.status_code == 404

        with pytest.raises(HTTPException) as exc_del:
            asyncio.run(server_main.delete_agent(_req("tenant-b", "space-b"), "dep-001"))
        assert exc_del.value.status_code == 404
        fake_mgr.delete_deployment.assert_not_called()
