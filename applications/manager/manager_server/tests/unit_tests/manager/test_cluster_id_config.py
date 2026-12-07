# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from manager_server.core.instance.instance_service import (
    create_instance_row,
    normalize_requested_cluster_id,
    resolve_cluster_id,
)


def test_accepts_uuid_and_short_id() -> None:
    assert (
        normalize_requested_cluster_id("e0890df1-8409-4cda-a605-25082987f157")
        == "e0890df1-8409-4cda-a605-25082987f157"
    )
    assert normalize_requested_cluster_id(" gateway ") == "gateway"


def test_rejects_blank_slash_and_overlong() -> None:
    with pytest.raises(ValueError):
        normalize_requested_cluster_id("  ")
    with pytest.raises(ValueError):
        normalize_requested_cluster_id("a/b")
    with pytest.raises(ValueError):
        normalize_requested_cluster_id("a" * 65)


class _Handler:
    def __init__(self, existing: set[str]):
        self.existing = existing

    async def get(self, _table, filters):
        jid = filters["cluster_id"]
        if jid in self.existing:
            return object()
        return None


@pytest.mark.asyncio
async def test_requested_id_is_used_when_free() -> None:
    jid = await resolve_cluster_id(_Handler(set()), "cluster-mz")
    assert jid == "cluster-mz"


@pytest.mark.asyncio
async def test_requested_id_must_be_unique() -> None:
    with pytest.raises(ValueError, match="already exists"):
        await resolve_cluster_id(_Handler({"cluster-mz"}), "cluster-mz")


@pytest.mark.asyncio
async def test_insert_conflict_is_already_exists() -> None:
    class _InsertHandler:
        async def create(self, _table, _payload):
            raise IntegrityError("INSERT", {}, Exception("duplicate key"))

    with pytest.raises(ValueError, match="cluster_id already exists: cluster-mz"):
        await create_instance_row(
            _InsertHandler(),
            {"cluster_id": "cluster-mz", "cluster_name": "mz"},
        )


@pytest.mark.asyncio
async def test_omitted_id_is_generated(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _generated(_handler):
        return "generated-id"

    monkeypatch.setattr(
        "manager_server.core.instance.instance_service.generate_unique_cluster_id",
        _generated,
    )
    assert await resolve_cluster_id(_Handler(set()), None) == "generated-id"
    assert await resolve_cluster_id(_Handler(set()), "  ") == "generated-id"
