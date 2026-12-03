# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved
"""部署成功后的自动注册要带上任务里指定的集群 ID。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from manager_server.core.deployment import service as service_mod

pytestmark = pytest.mark.asyncio


class _Handler:
    def __init__(self, existing: list | None = None) -> None:
        self._existing = existing or []

    async def list_records(self, *_args, **_kwargs):
        return self._existing


def _task(**params) -> dict:
    return {
        "namespace": "mz",
        "jiuwenclaw_name": "gateway",
        "created_by": "tester",
        "deployment_id": "dp-1",
        "params": params,
    }


async def test_register_passes_requested_cluster_id(monkeypatch):
    captured: dict = {}

    class _Service:
        def __init__(self, _handler) -> None:
            pass

        async def create(self, body):
            captured["id"] = body.jiuwenclaw_id
            captured["name"] = body.jiuwenclaw_name
            return {"jiuwenclaw_id": body.jiuwenclaw_id}

    monkeypatch.setattr(service_mod, "InstanceService", _Service)
    jid, note = await service_mod.register_instance_for_namespace(
        _Handler(), _task(jiuwenclaw_id="cluster-mz")
    )
    assert jid == "cluster-mz"
    assert note is None
    assert captured == {"id": "cluster-mz", "name": "gateway"}


async def test_register_reuses_existing_host_with_the_same_id():
    jid, note = await service_mod.register_instance_for_namespace(
        _Handler([SimpleNamespace(jiuwenclaw_id="cluster-mz")]),
        _task(jiuwenclaw_id="cluster-mz"),
    )
    assert jid == "cluster-mz"
    assert note is not None
    assert "跳过重复注册" in note


async def test_register_rejects_existing_host_with_a_different_id():
    jid, note = await service_mod.register_instance_for_namespace(
        _Handler([SimpleNamespace(jiuwenclaw_id="other-id")]),
        _task(jiuwenclaw_id="cluster-mz"),
    )
    assert jid is None
    assert note is not None
    assert "other-id" in note
    assert "cluster-mz" in note
