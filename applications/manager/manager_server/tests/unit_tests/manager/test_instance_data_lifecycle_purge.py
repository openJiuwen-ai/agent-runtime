# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""实例删除时 Manager / Runtime / Gateway 清理覆盖。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler

from manager_server.core.instance.instance_data_lifecycle import (
    purge_instance_all_data,
    purge_manager_instance_data,
    purge_runtime_instance_data,
)
from manager_server.models.approval_models import (
    APPROVAL_ORDER_TABLE_DEF,
    APPROVAL_RECORD_TABLE_DEF,
)
from manager_server.models.instance_access_models import INSTANCE_GRANT_TABLE_DEF
from manager_server.models.jid_template_ref_models import JID_TEMPLATE_REF_TABLE_DEF
from manager_server.models.quota_models import WORKSPACE_QUOTA_POLICY_TABLE_DEF
from manager_server.models.table_init import init_all_tables

pytestmark = pytest.mark.unit

_GRANT = INSTANCE_GRANT_TABLE_DEF.table_name
_WS_POLICY = WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name
_APPROVAL_ORDER = APPROVAL_ORDER_TABLE_DEF.table_name
_APPROVAL_RECORD = APPROVAL_RECORD_TABLE_DEF.table_name
_JID_REF = JID_TEMPLATE_REF_TABLE_DEF.table_name
_NOW = datetime.now(timezone.utc)


async def _open_handler(tmp_path: Path) -> SQLiteHandler:
    handler = SQLiteHandler(str(tmp_path / "manager_purge.db"))
    await handler.init_database()
    await handler.connect()
    await init_all_tables(handler)
    return handler


async def _cluster_rows(handler: SQLiteHandler, table: str, cluster_id: str) -> list:
    return await handler.list_records(table, {"cluster_id": cluster_id}, limit=100)


@pytest_asyncio.fixture(name="handler")
async def purge_handler_fixture(tmp_path: Path):
    db_handler = await _open_handler(tmp_path)
    try:
        yield db_handler
    finally:
        await db_handler.disconnect()


@pytest.mark.asyncio
async def test_purge_manager_deletes_only_target_cluster_rows(
    handler: SQLiteHandler,
) -> None:
    await handler.create(
        _GRANT,
        {
            "cluster_id": "jid-1",
            "subject_type": "user",
            "subject_id": "u-1",
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _GRANT,
        {
            "cluster_id": "jid-2",
            "subject_type": "user",
            "subject_id": "u-2",
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _WS_POLICY,
        {
            "cluster_id": "jid-1",
            "policy_id": "p-1",
            "limit_bytes": 10,
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _WS_POLICY,
        {
            "cluster_id": "jid-2",
            "policy_id": "p-2",
            "limit_bytes": 20,
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _JID_REF,
        {
            "cluster_id": "jid-1",
            "slot": "default_model",
            "template_id": "tpl-1",
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _JID_REF,
        {
            "cluster_id": "jid-2",
            "slot": "default_model",
            "template_id": "tpl-2",
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _APPROVAL_ORDER,
        {
            "cluster_id": "jid-1",
            "order_num": "AO-1",
            "title": "quota",
            "applicant_id": "u-1",
            "bot_id": "bot-1",
            "status": "pending",
            "business_type": "workspace_quota",
            "reason": "need more space",
            "apply_data": {},
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _APPROVAL_RECORD,
        {
            "record_id": "AR-1",
            "order_num": "AO-1",
            "operator_id": "u-1",
            "action": "submit",
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _APPROVAL_ORDER,
        {
            "cluster_id": "jid-2",
            "order_num": "AO-2",
            "title": "quota",
            "applicant_id": "u-2",
            "bot_id": "bot-2",
            "status": "pending",
            "business_type": "workspace_quota",
            "reason": "need more space",
            "apply_data": {},
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    await handler.create(
        _APPROVAL_RECORD,
        {
            "record_id": "AR-2",
            "order_num": "AO-2",
            "operator_id": "u-2",
            "action": "submit",
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )

    counts = await purge_manager_instance_data(handler, "jid-1")

    assert counts.get(_GRANT) == 1
    assert counts.get(_WS_POLICY) == 1
    assert counts.get(_JID_REF) == 1
    assert counts.get(_APPROVAL_ORDER) == 1
    assert counts.get(_APPROVAL_RECORD) == 1
    assert await _cluster_rows(handler, _GRANT, "jid-1") == []
    assert await _cluster_rows(handler, _WS_POLICY, "jid-1") == []
    assert await _cluster_rows(handler, _JID_REF, "jid-1") == []
    assert await handler.list_records(_APPROVAL_ORDER, {"cluster_id": "jid-1"}, limit=10) == []
    assert await handler.list_records(_APPROVAL_RECORD, {"order_num": "AO-1"}, limit=10) == []
    assert len(await _cluster_rows(handler, _GRANT, "jid-2")) == 1
    assert len(await _cluster_rows(handler, _WS_POLICY, "jid-2")) == 1
    assert len(await _cluster_rows(handler, _JID_REF, "jid-2")) == 1
    assert len(await _cluster_rows(handler, _APPROVAL_ORDER, "jid-2")) == 1
    assert len(await handler.list_records(_APPROVAL_RECORD, {"order_num": "AO-2"}, limit=10)) == 1


@pytest.mark.asyncio
async def test_purge_runtime_pushes_empty_projection():
    handler = AsyncMock()
    with patch(
        "manager_server.core.instance_resource.runtime_config_sync.sync_runtime_config",
        new_callable=AsyncMock,
        return_value={"ok": True},
    ) as sync_mock:
        result = await purge_runtime_instance_data(handler, "jid-1")

    assert result == {"purged": True}
    sync_mock.assert_awaited_once_with(handler, "jid-1", resource_rows=[])


@pytest.mark.asyncio
async def test_purge_runtime_skips_when_endpoint_missing():
    handler = AsyncMock()
    with patch(
        "manager_server.core.instance_resource.runtime_config_sync.sync_runtime_config",
        new_callable=AsyncMock,
        return_value={"skipped": True},
    ) as sync_mock:
        result = await purge_runtime_instance_data(handler, "jid-1")

    assert result.get("skipped") is True
    sync_mock.assert_awaited_once_with(handler, "jid-1", resource_rows=[])


@pytest.mark.asyncio
async def test_purge_instance_all_data_order_runtime_then_gateway_then_manager():
    handler = AsyncMock()
    order: list[str] = []

    async def runtime(_handler, jid):
        order.append("runtime")
        return {"purged": True}

    async def gateway(jid):
        order.append("gateway")
        return {"purged": True}

    async def manager(_handler, jid):
        order.append("manager")
        return {"instance_service_resource": 1}

    with (
        patch(
            "manager_server.core.instance.instance_data_lifecycle.purge_runtime_instance_data",
            new_callable=AsyncMock,
            side_effect=runtime,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.purge_gateway_instance_data",
            new_callable=AsyncMock,
            side_effect=gateway,
        ),
        patch(
            "manager_server.core.instance.instance_data_lifecycle.purge_manager_instance_data",
            new_callable=AsyncMock,
            side_effect=manager,
        ),
    ):
        result = await purge_instance_all_data(handler, "jid-1")

    assert order == ["runtime", "gateway", "manager"]
    assert result["runtime"]["purged"] is True
    assert result["gateway"]["purged"] is True
    assert result["manager"]["instance_service_resource"] == 1
