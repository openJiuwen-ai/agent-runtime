# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""gateway online 只做 Manager 侧准备，不下发配置。"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from manager_server.core.instance.instance_service import (
    maybe_full_sync_gateway_on_online,
)

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_skip_when_already_online():
    handler = AsyncMock()
    with patch(
        "manager_server.core.instance.instance_data_lifecycle.sync_data_to_gateway",
        new_callable=AsyncMock,
    ) as sync_mock:
        await maybe_full_sync_gateway_on_online(
            handler, "jid-1", previous_gateway_status="online"
        )
    sync_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_local_bootstrap_when_pending_to_online():
    handler = AsyncMock()
    with (
        patch(
            "manager_server.core.instance.instance_data_lifecycle.sync_data_to_gateway",
            new_callable=AsyncMock,
        ) as sync_mock,
        patch(
            "manager_server.core.instance.instance_service.bootstrap_gateway_log_masking",
            new_callable=AsyncMock,
        ) as seed_mock,
        patch(
            "manager_server.core.template.push_template_to_gateway.rebuild_jid_template_ref_for_gateway",
            new_callable=AsyncMock,
        ) as rebuild_mock,
        patch(
            "manager_server.core.instance.instance_service._push_cluster_identity",
            new_callable=AsyncMock,
        ) as identity_mock,
    ):
        await maybe_full_sync_gateway_on_online(
            handler, "jid-1", previous_gateway_status="pending"
        )
    sync_mock.assert_not_awaited()
    seed_mock.assert_awaited_once_with(handler, "jid-1")
    rebuild_mock.assert_awaited_once_with(handler, "jid-1")
    identity_mock.assert_awaited_once_with(handler, "jid-1")


@pytest.mark.asyncio
async def test_local_bootstrap_when_offline_to_online():
    handler = AsyncMock()
    with (
        patch(
            "manager_server.core.instance.instance_data_lifecycle.sync_data_to_gateway",
            new_callable=AsyncMock,
        ) as sync_mock,
        patch(
            "manager_server.core.instance.instance_service.bootstrap_gateway_log_masking",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.template.push_template_to_gateway.rebuild_jid_template_ref_for_gateway",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.instance.instance_service._push_cluster_identity",
            new_callable=AsyncMock,
        ),
    ):
        await maybe_full_sync_gateway_on_online(
            handler, "jid-1", previous_gateway_status="offline"
        )
    sync_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_online_bootstrap_does_not_require_gateway_host():
    handler = AsyncMock()
    with (
        patch(
            "manager_server.core.instance.instance_data_lifecycle.sync_data_to_gateway",
            new_callable=AsyncMock,
        ) as sync_mock,
        patch(
            "manager_server.core.instance.instance_service.bootstrap_gateway_log_masking",
            new_callable=AsyncMock,
        ) as seed_mock,
        patch(
            "manager_server.core.template.push_template_to_gateway.rebuild_jid_template_ref_for_gateway",
            new_callable=AsyncMock,
        ) as rebuild_mock,
        patch(
            "manager_server.core.instance.instance_service._push_cluster_identity",
            new_callable=AsyncMock,
        ),
    ):
        await maybe_full_sync_gateway_on_online(
            handler, "jid-1", previous_gateway_status="offline"
        )
    sync_mock.assert_not_awaited()
    seed_mock.assert_awaited_once()
    rebuild_mock.assert_awaited_once()
