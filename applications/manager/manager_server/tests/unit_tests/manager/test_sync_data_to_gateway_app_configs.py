# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""全量同步应下发 logging / memory / task-memory（permissions 走模板，不单独 push）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_sync_data_pushes_application_configs():
    from manager_server.core.instance.instance_data_lifecycle import (
        sync_data_to_gateway_on_register,
    )

    handler = AsyncMock()
    ack = {"success_flag": True, "result": {"synced": True}, "transport": "http"}

    with (
        patch(
            "manager_server.core.instance.instance_data_lifecycle.sync_referenced_templates_to_gateway",
            new_callable=AsyncMock,
            return_value={"model": ack},
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_agent_resources_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_logging_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as logging_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_task_memory_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as task_memory_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_memory_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as memory_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_audit_log_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as audit_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_cron_policy_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as cron_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_user_preference_default_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as pref_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_model_response_language_default_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as model_lang_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_log_masking_rules_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_content_masking_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as content_masking_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_cluster_identity_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle._seed_log_masking_if_needed",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.rebuild_jid_template_ref_for_gateway",
            new_callable=AsyncMock,
        ),
    ):
        results = await sync_data_to_gateway_on_register(handler, "jid-app")

    logging_mock.assert_awaited_once_with(handler, "jid-app")
    task_memory_mock.assert_awaited_once_with(handler, "jid-app")
    memory_mock.assert_awaited_once_with(handler, "jid-app")
    audit_mock.assert_awaited_once_with(handler, "jid-app")
    cron_mock.assert_awaited_once_with(handler, "jid-app")
    pref_mock.assert_awaited_once_with(handler, "jid-app")
    content_masking_mock.assert_awaited_once_with(handler, "jid-app")
    assert "logging" in results
    assert "task_memory" in results
    assert "memory" in results
    assert "audit_log" in results
    assert "cron_policy" in results
    assert "user_preference_default" in results
    model_lang_mock.assert_awaited_once_with(handler, "jid-app")
    assert "model_response_language_default" in results
    assert results["content_masking"] == ack
    assert "permissions" not in results


@pytest.mark.asyncio
async def test_cluster_identity_failure_does_not_stop_later_sync():
    from manager_server.core.instance.instance_data_lifecycle import (
        sync_data_to_gateway_on_register,
    )

    handler = AsyncMock()
    ack = {"success_flag": True, "result": {"synced": True}, "transport": "http"}

    with (
        patch(
            "manager_server.core.instance.instance_data_lifecycle.sync_referenced_templates_to_gateway",
            new_callable=AsyncMock,
            return_value={"model": ack},
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_agent_resources_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_logging_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ) as logging_mock,
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_task_memory_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_memory_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_audit_log_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_cron_policy_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_user_preference_default_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_model_response_language_default_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_log_masking_rules_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_content_masking_config_sync_to_gateway",
            new_callable=AsyncMock,
            return_value=ack,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle._seed_log_masking_if_needed",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.push_cluster_identity_to_gateway",
            new_callable=AsyncMock,
            side_effect=RuntimeError("404"),
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.rebuild_jid_template_ref_for_gateway",
            new_callable=AsyncMock,
        ) as rebuild_mock,
    ):
        results = await sync_data_to_gateway_on_register(handler, "jid-app")

    logging_mock.assert_awaited_once()
    rebuild_mock.assert_awaited_once()
    assert results["logging"] == ack
    assert results["cluster_identity"] == {"synced": False}


@pytest.mark.asyncio
async def test_push_logging_config_sync_puts_manager_row():
    from manager_server.core.application_config.logging_config import (
        push_logging_config_sync_to_gateway,
    )

    row = MagicMock(
        level="WARNING",
        console_level="ERROR",
        gateway="INFO",
        channel=None,
        agent_server="DEBUG",
        full=None,
        harness=None,
    )
    handler = AsyncMock()
    handler.get = AsyncMock(return_value=row)

    with patch(
        "manager_server.core.application_config.logging_config.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True, "result": {}, "transport": "http"},
    ) as gw_mock:
        ack = await push_logging_config_sync_to_gateway(handler, "jid-1")

    assert ack["success_flag"] is True
    gw_mock.assert_awaited_once_with(
        "jid-1",
        "PUT",
        "/api/v1/logging",
        {
            "level": "WARNING",
            "console_level": "ERROR",
            "gateway": "INFO",
            "channel": None,
            "agent_server": "DEBUG",
            "full": None,
            "harness": None,
        },
    )


@pytest.mark.asyncio
async def test_push_logging_config_sync_skips_when_missing():
    from manager_server.core.application_config.logging_config import (
        push_logging_config_sync_to_gateway,
    )

    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)

    with patch(
        "manager_server.core.application_config.logging_config.gateway_request",
        new_callable=AsyncMock,
    ) as gw_mock:
        ack = await push_logging_config_sync_to_gateway(handler, "jid-1")

    gw_mock.assert_not_awaited()
    assert ack["result"]["synced"] is False


@pytest.mark.asyncio
async def test_push_cron_policy_sync_puts_manager_row():
    from manager_server.core.application_config.cron_policy import (
        push_cron_policy_sync_to_gateway,
    )

    row = MagicMock(max_jobs_per_user=8)
    handler = AsyncMock()
    handler.get = AsyncMock(return_value=row)

    with patch(
        "manager_server.core.application_config.cron_policy.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True, "result": {}, "transport": "http"},
    ) as gw_mock:
        ack = await push_cron_policy_sync_to_gateway(handler, "jid-1")

    assert ack["success_flag"] is True
    gw_mock.assert_awaited_once_with(
        "jid-1",
        "PUT",
        "/api/v1/cron-policy",
        {"max_jobs_per_user": 8},
    )


@pytest.mark.asyncio
async def test_push_cron_policy_sync_skips_when_missing():
    from manager_server.core.application_config.cron_policy import (
        push_cron_policy_sync_to_gateway,
    )

    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)

    with patch(
        "manager_server.core.application_config.cron_policy.gateway_request",
        new_callable=AsyncMock,
    ) as gw_mock:
        ack = await push_cron_policy_sync_to_gateway(handler, "jid-1")

    gw_mock.assert_not_awaited()
    assert ack["result"]["synced"] is False


@pytest.mark.asyncio
async def test_push_user_preference_default_sync_puts_manager_row():
    from manager_server.core.application_config.user_preference_default import (
        push_user_preference_default_sync_to_gateway,
    )

    row = MagicMock(preferred_language="zh", extras={"ui": "compact"})
    handler = AsyncMock()
    handler.get = AsyncMock(return_value=row)

    with patch(
        "manager_server.core.application_config.user_preference_default.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True, "result": {}, "transport": "http"},
    ) as gw_mock:
        ack = await push_user_preference_default_sync_to_gateway(handler, "jid-1")

    assert ack["success_flag"] is True
    gw_mock.assert_awaited_once_with(
        "jid-1",
        "PUT",
        "/api/v1/user-preference-default",
        {"preferred_language": "zh", "extras": {"ui": "compact"}},
    )


@pytest.mark.asyncio
async def test_push_user_preference_default_sync_skips_when_missing():
    from manager_server.core.application_config.user_preference_default import (
        push_user_preference_default_sync_to_gateway,
    )

    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)

    with patch(
        "manager_server.core.application_config.user_preference_default.gateway_request",
        new_callable=AsyncMock,
    ) as gw_mock:
        ack = await push_user_preference_default_sync_to_gateway(handler, "jid-1")

    gw_mock.assert_not_awaited()
    assert ack["result"]["synced"] is False
