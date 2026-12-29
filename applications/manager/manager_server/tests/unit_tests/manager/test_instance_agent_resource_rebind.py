# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""实例 Agent 授权：改绑模板并保留 resource_id。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _row(**kwargs):
    defaults = {
        "id": 1,
        "cluster_id": "sp-1",
        "resource_id": "res-1",
        "resource_name": "agent",
        "resource_desc": None,
        "ref_template_id": "tpl-old",
        "match_expr": [],
        "granted_by": None,
        "expires_at": None,
        "enabled": True,
        "data": None,
        "created_at": None,
        "updated_at": None,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


@pytest.mark.asyncio
async def test_update_rebinds_agent_template_keeps_resource_id():
    from manager_server.core.instance_resource.instance_agent_resource_service import (
        InstanceAgentResourceService,
    )
    from manager_server.core.template.agent_template import AgentTemplateService

    existing = _row()
    handler = MagicMock()
    handler.list_records = AsyncMock(
        side_effect=[
            [existing],  # update_resource find
            [existing],  # _write_grants find by resource_id
            [],  # resolve_bind_version: template versions
            [],  # list_grants
        ]
    )
    handler.create = AsyncMock(return_value=existing)
    handler.delete = AsyncMock(return_value=True)
    svc = InstanceAgentResourceService(handler)

    with (
        patch.object(
            AgentTemplateService,
            "exists",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "manager_server.core.instance_resource.instance_agent_resource_service.auto_bind_from_match_expr",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.instance_resource.instance_agent_resource_service._delete_where",
            new_callable=AsyncMock,
        ) as delete_where,
        patch(
            "manager_server.core.instance_resource."
            "instance_agent_resource_service.rebuild_jid_template_ref_for_gateway",
            new_callable=AsyncMock,
        ) as rebuild,
    ):
        await svc.update_resource(
            "sp-1",
            "res-1",
            [[]],
            ref_template_id="tpl-new",
            resource_name="agent",
            enabled=True,
        )

    delete_where.assert_awaited()
    assert delete_where.await_args.args[2] == {
        "cluster_id": "sp-1",
        "resource_id": "res-1",
    }
    created = handler.create.await_args.args[1]
    assert created["resource_id"] == "res-1"
    assert created["ref_template_id"] == "tpl-new"
    rebuild.assert_awaited_once_with(handler, "sp-1")


@pytest.mark.asyncio
async def test_create_accepts_custom_resource_id():
    """新建时可自定 resource_id；缺省冲突检测通过后写入该 ID。"""
    from manager_server.core.instance_resource.instance_agent_resource_service import (
        InstanceAgentResourceService,
    )
    from manager_server.core.template.agent_template import AgentTemplateService

    handler = MagicMock()
    handler.list_records = AsyncMock(
        side_effect=[
            [],  # create_resource: 全局 resource_id 冲突检查
            [],  # _write_grants find by resource_id（新建无 existing）
            [],  # resolve_bind_version: template versions
            [],  # list_grants
        ]
    )
    handler.create = AsyncMock(return_value=_row(resource_id="custom-agent"))
    svc = InstanceAgentResourceService(handler)

    with (
        patch.object(
            AgentTemplateService,
            "exists",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "manager_server.core.instance_resource.instance_agent_resource_service.auto_bind_from_match_expr",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.instance_resource.instance_agent_resource_service._delete_where",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.instance_resource."
            "instance_agent_resource_service.rebuild_jid_template_ref_for_gateway",
            new_callable=AsyncMock,
        ),
    ):
        await svc.create_resource(
            "sp-1",
            "tpl-new",
            [[]],
            resource_id="custom-agent",
            resource_name="agent",
            enabled=True,
        )

    created = handler.create.await_args.args[1]
    assert created["resource_id"] == "custom-agent"


@pytest.mark.asyncio
async def test_create_rejects_duplicate_resource_id():
    """自定义 resource_id 已存在时，创建应拒绝而非覆盖。"""
    from manager_server.core.instance_resource.instance_agent_resource_service import (
        InstanceAgentResourceService,
    )
    from manager_server.infrastructure.errors import AppError, ErrorCodes

    handler = MagicMock()
    handler.list_records = AsyncMock(return_value=[_row(resource_id="taken")])
    svc = InstanceAgentResourceService(handler)

    with pytest.raises(AppError) as raised:
        await svc.create_resource(
            "sp-1",
            "tpl-new",
            [[]],
            resource_id="taken",
            resource_name="agent",
        )
    assert raised.value.code == ErrorCodes.RESOURCE_ID_ALREADY_EXISTS
    assert raised.value.status_code == 409
    assert raised.value.params["resource_id"] == "taken"
