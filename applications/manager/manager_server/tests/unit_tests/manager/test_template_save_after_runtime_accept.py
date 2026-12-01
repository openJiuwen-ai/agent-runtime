# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""容器模板 / 运行时模板保存顺序（issue #7170）：Runtime 接受目标态后才落库。

Manager 先把目标态 config_sync 给 Runtime，全部在线实例接受才写自己的库；
Runtime 拒绝（如 409 CONFIG_SYNC_BUSY）时接口报错且库零改动——页面不会
留下一份未生效的配置。
"""

from __future__ import annotations

from typing import Any

import pytest
from demo_payloads import container_templates, service_config_templates

from manager_server.core.instance_resource import runtime_config_sync as rcs
from manager_server.infrastructure.utils import utc_now

_BUSY = "scope service-x still has sunset pods pending reclaim: ['pod-1']"


class _RuntimeSim:
    """记录 config_sync 载荷；reject=True 模拟 Runtime 409 CONFIG_SYNC_BUSY。"""

    def __init__(self, *, reject: bool) -> None:
        self.reject = reject
        self.payloads: list[dict[str, Any]] = []

    async def __call__(
        self, _jid: str, _method: str, _path: str, payload: dict[str, Any] | None = None, **_kwargs: Any
    ) -> dict[str, Any]:
        self.payloads.append(dict(payload or {}))
        if self.reject:
            raise ValueError(_BUSY)
        return {"ok": True}


async def _bound_online_cluster(manager_api, monkeypatch) -> str:
    """在线实例 + 主容器 + 运行时模板 + 服务资源引用；返回 template_id。"""
    # 置 online 会触发一次上线全量 sync：先装只回 ack 的桩，单测不发真 HTTP
    async def _ack(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(rcs, "runtime_request", _ack)
    cluster_id = await manager_api.create_instance()
    await manager_api.handler.update(
        "instance_info", {"jiuwenclaw_id": cluster_id}, {"runtime_status": "online"}
    )
    _c_key, container_body = container_templates()[0]
    await manager_api.post_json("/container-templates", container_body)
    _s_key, svc_body = service_config_templates()[0]
    created = await manager_api.post_json(
        "/service-config-templates",
        {**svc_body, "data": {"demo": "s1"}},
    )
    await manager_api.handler.create(
        "instance_service_resource",
        {
            "resource_id": "binding-1",
            "jiuwenclaw_id": cluster_id,
            "ref_template_id": created["template_id"],
            "resource_name": "runtime",
            "priority": 0,
            "enabled": True,
            "granted_by": "admin",
            "created_at": utc_now(),
            "updated_at": utc_now(),
        },
    )
    return created["template_id"]


def _rawdata(sim: _RuntimeSim) -> dict[str, Any]:
    assert len(sim.payloads) == 1
    assert sim.payloads[0]["type"] == "config_sync"
    return sim.payloads[0]["rawdata"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reject", [True, False])
async def test_container_image_saved_only_after_runtime_accepts(
    manager_api, monkeypatch, reject
):
    await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=reject)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    resp = await manager_api.http.patch(
        manager_api.templates_url("/container-templates/c-agentserver"),
        json={"image": "example/agent:v2"},
    )
    # 下发的是目标态（新镜像），不是库里旧值
    pushed = {c["container_id"]: c for c in _rawdata(sim)["containers"]}
    assert pushed["c-agentserver"]["image"] == "example/agent:v2"

    stored = await manager_api.handler.get(
        "service_config_container", {"container_id": "c-agentserver"}
    )
    if reject:
        assert resp.status_code == 400
        assert resp.json()["detail"] == _BUSY
        assert stored.image == container_templates()[0][1]["image"]
    else:
        assert resp.status_code == 200
        assert stored.image == "example/agent:v2"


@pytest.mark.asyncio
@pytest.mark.parametrize("reject", [True, False])
async def test_service_template_saved_only_after_runtime_accepts(
    manager_api, monkeypatch, reject
):
    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=reject)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    resp = await manager_api.http.patch(
        manager_api.templates_url(f"/service-config-templates/{template_id}"),
        json={"min_idle_pods": 7},
    )
    assert _rawdata(sim)["templates"][0]["min_idle_pods"] == 7

    stored = await manager_api.handler.get(
        "service_config_template", {"template_id": template_id}
    )
    if reject:
        assert resp.status_code == 400
        assert resp.json()["detail"] == _BUSY
        assert stored.min_idle_pods == 2
    else:
        assert resp.status_code == 200
        assert stored.min_idle_pods == 7


@pytest.mark.asyncio
async def test_container_unbound_by_online_instance_skips_runtime(manager_api, monkeypatch):
    """没有在线实例引用时不推 Runtime，照常落库。"""
    sim = _RuntimeSim(reject=True)
    monkeypatch.setattr(rcs, "runtime_request", sim)
    _c_key, container_body = container_templates()[0]
    await manager_api.post_json("/container-templates", container_body)

    patched = await manager_api.patch_json(
        "/container-templates/c-agentserver", {"image": "example/agent:v2"}
    )
    assert patched["image"] == "example/agent:v2"
    assert sim.payloads == []
