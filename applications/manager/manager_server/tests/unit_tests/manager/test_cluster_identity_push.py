# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from manager_server.core.instance.cluster_identity import (
    cluster_identity_body,
    push_cluster_identity_to_gateway,
)
from manager_server.core.instance.instance_service import (
    InstanceService,
    _push_cluster_identity,
    apply_health_probe_result,
)
from manager_server.models.instance_models import INSTANCE_INFO_TABLE_DEF
from manager_server.schemas.instance_schemas import InstanceUpdateBody


def test_body_comes_from_instance_info() -> None:
    row = SimpleNamespace(
        jiuwenclaw_id="e0890df1-8409-4cda-a605-25082987f157",
        jiuwenclaw_name="gateway",
        namespace="mz",
    )
    assert cluster_identity_body(row) == {
        "cluster_id": "e0890df1-8409-4cda-a605-25082987f157",
        "cluster_name": "gateway",
        "namespace": "mz",
    }


def test_blank_namespace_defaults() -> None:
    row = SimpleNamespace(jiuwenclaw_id="id-1", jiuwenclaw_name="n", namespace="  ")
    assert cluster_identity_body(row)["namespace"] == "default"


class _Handler:
    def __init__(self, row):
        self.row = row
        self.queries: list[tuple] = []

    async def get(self, table, filters):
        self.queries.append((table, filters))
        return self.row


@pytest.mark.asyncio
async def test_push_puts_instance_row(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple] = []

    async def _gateway_request(jid, method, path, body):
        sent.append((jid, method, path, body))
        return {"success_flag": True}

    monkeypatch.setattr(
        "manager_server.core.instance.cluster_identity.gateway_request",
        _gateway_request,
    )
    row = SimpleNamespace(
        jiuwenclaw_id="id-1",
        jiuwenclaw_name="gateway",
        namespace="mz",
    )
    handler = _Handler(row)

    result = await push_cluster_identity_to_gateway(handler, "id-1")

    assert result == {"success_flag": True}
    assert handler.queries == [
        (INSTANCE_INFO_TABLE_DEF.table_name, {"jiuwenclaw_id": "id-1"})
    ]
    assert sent == [(
        "id-1",
        "PUT",
        "/api/v1/cluster-identity",
        {
            "cluster_id": "id-1",
            "cluster_name": "gateway",
            "namespace": "mz",
        },
    )]


@pytest.mark.asyncio
async def test_missing_instance_skips_push(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _gateway_request(*_args, **_kwargs):
        raise AssertionError("missing instance must not call gateway")

    monkeypatch.setattr(
        "manager_server.core.instance.cluster_identity.gateway_request",
        _gateway_request,
    )
    result = await push_cluster_identity_to_gateway(_Handler(None), "id-1")
    assert result["result"] == {"synced": False}


class _Store:
    def __init__(self, data):
        self.row = SimpleNamespace(jiuwenclaw_id="id-1", data=data)
        self.updates: list[dict] = []

    async def get(self, _table, _filters):
        return self.row

    async def update(self, _table, _filters, payload):
        self.updates.append(payload)
        if "data" in payload:
            self.row.data = payload["data"]
        return self.row


def _patch_push(monkeypatch: pytest.MonkeyPatch, impl) -> None:
    monkeypatch.setattr(
        "manager_server.core.instance.cluster_identity.push_cluster_identity_to_gateway",
        impl,
    )


@pytest.mark.asyncio
async def test_transient_push_failure_marks_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fail(*_args, **_kwargs):
        raise ValueError(
            "gateway HTTP push failed jiuwenclaw_id='id-1' url=http://gw: timed out"
        )

    _patch_push(monkeypatch, _fail)
    store = _Store({"keep": 1})

    await _push_cluster_identity(store, "id-1")

    assert store.row.data == {"keep": 1, "cluster_identity_push_pending": True}
    assert store.updates == [{"data": store.row.data}]


@pytest.mark.asyncio
async def test_gateway_5xx_marks_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fail(*_args, **_kwargs):
        raise ValueError("gateway HTTP push rejected status=503 detail='unavailable'")

    _patch_push(monkeypatch, _fail)
    store = _Store(None)

    await _push_cluster_identity(store, "id-1")

    assert store.row.data == {"cluster_identity_push_pending": True}


@pytest.mark.asyncio
async def test_missing_endpoint_does_not_mark_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fail(*_args, **_kwargs):
        raise ValueError("gateway HTTP push rejected status=404 detail='missing'")

    _patch_push(monkeypatch, _fail)
    store = _Store({"keep": 1})

    await _push_cluster_identity(store, "id-1")

    assert store.updates == []
    assert store.row.data == {"keep": 1}


@pytest.mark.asyncio
async def test_missing_endpoint_clears_pending_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _fail(*_args, **_kwargs):
        raise ValueError("gateway HTTP push rejected status=404 detail='missing'")

    _patch_push(monkeypatch, _fail)
    store = _Store({"keep": 1, "cluster_identity_push_pending": True})

    await _push_cluster_identity(store, "id-1")

    assert store.row.data == {"keep": 1}


@pytest.mark.asyncio
async def test_successful_push_clears_pending_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ok(*_args, **_kwargs):
        return {"success_flag": True}

    _patch_push(monkeypatch, _ok)
    store = _Store({"keep": 1, "cluster_identity_push_pending": True})

    await _push_cluster_identity(store, "id-1")

    assert store.row.data == {"keep": 1}


def _probe_row(*, gateway_status: str, data: dict | None) -> SimpleNamespace:
    return SimpleNamespace(gateway_status=gateway_status, runtime_status="online", data=data)


@pytest.mark.asyncio
async def test_gateway_probe_retries_only_when_marker_is_set() -> None:
    pending = _probe_row(
        gateway_status="online",
        data={"cluster_identity_push_pending": True},
    )
    idle = _probe_row(gateway_status="online", data={"keep": 1})
    handler = AsyncMock()
    with (
        patch(
            "manager_server.core.instance.instance_service.get_instance_row",
            new_callable=AsyncMock,
            return_value=pending,
        ),
        patch(
            "manager_server.core.instance.instance_service.maybe_full_sync_gateway_on_online",
            new_callable=AsyncMock,
        ) as sync_mock,
        patch(
            "manager_server.core.instance.instance_service._push_cluster_identity",
            new_callable=AsyncMock,
        ) as push_mock,
    ):
        assert await apply_health_probe_result(
            handler, jiuwenclaw_id="id-1", service_type="gateway", alive=True
        )
    push_mock.assert_awaited_once_with(handler, "id-1")
    sync_mock.assert_awaited_once()

    push_mock.reset_mock()
    with (
        patch(
            "manager_server.core.instance.instance_service.get_instance_row",
            new_callable=AsyncMock,
            return_value=idle,
        ),
        patch(
            "manager_server.core.instance.instance_service.maybe_full_sync_gateway_on_online",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.instance.instance_service._push_cluster_identity",
            new_callable=AsyncMock,
        ) as push_mock,
    ):
        assert await apply_health_probe_result(
            handler, jiuwenclaw_id="id-1", service_type="gateway", alive=True
        )
    push_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_probe_does_not_retry_cluster_identity() -> None:
    row = SimpleNamespace(
        runtime_status="online",
        data={"cluster_identity_push_pending": True},
    )
    with (
        patch(
            "manager_server.core.instance.instance_service.get_instance_row",
            new_callable=AsyncMock,
            return_value=row,
        ),
        patch(
            "manager_server.core.instance.instance_service.maybe_full_sync_runtime_on_online",
            new_callable=AsyncMock,
        ),
        patch(
            "manager_server.core.instance.instance_service._push_cluster_identity",
            new_callable=AsyncMock,
        ) as push_mock,
    ):
        assert await apply_health_probe_result(
            AsyncMock(), jiuwenclaw_id="id-1", service_type="runtime", alive=True
        )
    push_mock.assert_not_awaited()


def _editable_row() -> SimpleNamespace:
    return SimpleNamespace(
        jiuwenclaw_id="id-1",
        jiuwenclaw_name="old",
        description="",
        namespace="default",
        space_id="default",
        gateway_host="http://gw",
        gateway_status="online",
        gateway_last_alive=None,
        runtime_host="http://rt",
        runtime_status="online",
        runtime_last_alive=None,
        created_at=None,
        updated_at=None,
        created_by="system",
        updated_by="api",
        data={"cluster_identity_push_pending": True, "keep": 1},
    )


@pytest.mark.asyncio
async def test_data_update_keeps_marker_out_of_the_response() -> None:
    row = _editable_row()

    class _Handler:
        async def get(self, _table, _filters):
            return row

        async def update(self, _table, _filters, payload):
            for key, value in payload.items():
                setattr(row, key, value)
            return row

    detail = await InstanceService(_Handler()).update(
        "id-1",
        InstanceUpdateBody(
            data={
                "keep": 1,
                "extra": 2,
                "cluster_identity_push_pending": False,
            }
        ),
    )

    assert row.data["cluster_identity_push_pending"] is True
    assert row.data["extra"] == 2
    assert detail is not None
    assert detail.data == {"keep": 1, "extra": 2}
