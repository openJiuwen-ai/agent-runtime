# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""model_response_language_default：保存只写镜像；无 DELETE。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
async def test_upsert_creates_row_without_gateway():
    from manager_server.core.application_config.model_response_language_default import (
        ModelResponseLanguageDefaultService,
    )

    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)
    created = MagicMock(
        id=1,
        cluster_id="jid-1",
        model_response_language="zh",
        created_at=None,
        updated_at=None,
    )
    handler.create = AsyncMock(return_value=created)

    with patch(
        "manager_server.core.application_config.model_response_language_default.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True},
    ) as gw_mock:
        svc = ModelResponseLanguageDefaultService(handler)
        data = await svc.upsert("jid-1", model_response_language="zh")

    gw_mock.assert_not_awaited()
    handler.create.assert_awaited_once()
    assert data["model_response_language"] == "zh"


@pytest.mark.asyncio
async def test_upsert_rejects_invalid_language_before_gateway():
    from manager_server.core.application_config.model_response_language_default import (
        ModelResponseLanguageDefaultService,
    )

    handler = AsyncMock()
    with patch(
        "manager_server.core.application_config.model_response_language_default.gateway_request",
        new_callable=AsyncMock,
    ) as gw_mock:
        svc = ModelResponseLanguageDefaultService(handler)
        with pytest.raises(ValueError, match="model_response_language"):
            await svc.upsert("jid-1", model_response_language="fr")
    gw_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsert_writes_mdb_when_gateway_is_down():
    from manager_server.core.application_config.model_response_language_default import (
        ModelResponseLanguageDefaultService,
    )

    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)
    created = MagicMock(
        id=1,
        cluster_id="jid-1",
        model_response_language="auto",
        created_at=None,
        updated_at=None,
    )
    handler.create = AsyncMock(return_value=created)
    with patch(
        "manager_server.core.application_config.model_response_language_default.gateway_request",
        new_callable=AsyncMock,
        side_effect=RuntimeError("gw down"),
    ) as gw_mock:
        svc = ModelResponseLanguageDefaultService(handler)
        data = await svc.upsert("jid-1", model_response_language="auto")
    gw_mock.assert_not_awaited()
    handler.create.assert_awaited_once()
    assert data["model_response_language"] == "auto"


@pytest.mark.asyncio
async def test_push_sync_puts_manager_row_to_gateway():
    from manager_server.core.application_config.model_response_language_default import (
        push_model_response_language_default_sync_to_gateway,
    )

    row = MagicMock(model_response_language="zh")
    handler = AsyncMock()
    handler.get = AsyncMock(return_value=row)

    with patch(
        "manager_server.core.application_config.model_response_language_default.gateway_request",
        new_callable=AsyncMock,
        return_value={"success_flag": True, "result": {}, "transport": "http"},
    ) as gw_mock:
        ack = await push_model_response_language_default_sync_to_gateway(handler, "jid-1")

    assert ack["success_flag"] is True
    handler.get.assert_awaited_once_with(
        "model_response_language_default", {"cluster_id": "jid-1"}
    )
    gw_mock.assert_awaited_once_with(
        "jid-1",
        "PUT",
        "/api/v1/model-response-language-default",
        {"model_response_language": "zh"},
    )


@pytest.mark.asyncio
async def test_push_sync_skips_gateway_when_mirror_missing():
    from manager_server.core.application_config.model_response_language_default import (
        push_model_response_language_default_sync_to_gateway,
    )

    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)

    with patch(
        "manager_server.core.application_config.model_response_language_default.gateway_request",
        new_callable=AsyncMock,
    ) as gw_mock:
        ack = await push_model_response_language_default_sync_to_gateway(handler, "jid-1")

    gw_mock.assert_not_awaited()
    assert ack["result"]["synced"] is False
