# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""容器模板 / 运行时模板保存：只写 Manager，不下发 Runtime。

集群页面配置下发仍走 ``config_sync``。本文件覆盖旧 PATCH
保存路径不再即时推 Runtime，以及 ``update_service_template_on_referencing_runtimes``
辅助函数自身的契约。
"""

from __future__ import annotations

from typing import Any

import pytest
from demo_payloads import container_templates, instance_create_body, service_config_templates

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


async def _bind_template(manager_api, cluster_id: str, template_id: str) -> None:
    await manager_api.handler.create(
        "instance_service_resource",
        {
            "resource_id": f"binding-{cluster_id}",
            "cluster_id": cluster_id,
            "ref_template_id": template_id,
            "resource_name": "runtime",
            "priority": 0,
            "enabled": True,
            "granted_by": "admin",
            "created_at": utc_now(),
            "updated_at": utc_now(),
        },
    )


async def _bound_online_cluster(manager_api, monkeypatch) -> str:
    """在线实例 + 主容器 + 运行时模板 + 服务资源引用；返回 template_id。"""
    # 置 online 会触发一次上线全量 sync：先装只回 ack 的桩，单测不发真 HTTP
    async def _ack(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(rcs, "runtime_request", _ack)
    cluster_id = await manager_api.create_instance()
    await manager_api.handler.update(
        "instance_info", {"cluster_id": cluster_id}, {"runtime_status": "online"}
    )
    _c_key, container_body = container_templates()[0]
    await manager_api.post_json("/container-templates", container_body)
    _s_key, svc_body = service_config_templates()[0]
    created = await manager_api.post_json(
        "/service-config-templates",
        {**svc_body, "data": {"demo": "s1"}},
    )
    await _bind_template(manager_api, cluster_id, created["template_id"])
    return created["template_id"]


async def _add_online_instance(manager_api, template_id: str, *, name: str, port: int) -> str:
    """再建一个引用同模板的在线实例（gateway_host / runtime_host 全局唯一，端口错开）。"""
    resp = await manager_api.http.post(
        manager_api.instances_url(),
        json=instance_create_body(
            cluster_name=name,
            gateway_host=f"http://127.0.0.1:{port}",
            runtime_host=f"http://127.0.0.1:{port + 1}",
        ),
    )
    assert resp.status_code == 200, resp.text
    cluster_id = resp.json()["data"]["cluster_id"]
    await manager_api.handler.update(
        "instance_info", {"cluster_id": cluster_id}, {"runtime_status": "online"}
    )
    await _bind_template(manager_api, cluster_id, template_id)
    return cluster_id


@pytest.mark.asyncio
async def test_container_image_saves_without_runtime_sync(manager_api, monkeypatch):
    await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=True)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    resp = await manager_api.http.patch(
        manager_api.templates_url("/container-templates/c-agentserver"),
        json={"image": "example/agent:v2"},
    )
    assert resp.status_code == 200
    assert sim.payloads == []

    stored = await manager_api.handler.get(
        "service_config_container", {"container_id": "c-agentserver"}
    )
    assert stored.image == "example/agent:v2"


@pytest.mark.asyncio
async def test_service_template_saves_without_runtime_sync(manager_api, monkeypatch):
    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=True)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    resp = await manager_api.http.patch(
        manager_api.templates_url(f"/service-config-templates/{template_id}"),
        json={"min_idle_pods": 7},
    )
    assert resp.status_code == 200
    assert sim.payloads == []

    stored = await manager_api.handler.get(
        "service_config_template", {"template_id": template_id}
    )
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


@pytest.mark.asyncio
async def test_template_override_is_required(manager_api, monkeypatch):
    """漏传目标模板行必须当场失败：None 会被投影判成"模板不存在"而删除线上配置。"""
    from manager_server.core.template import push_template_to_runtime as ptr

    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=False)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    with pytest.raises(TypeError):
        await ptr.update_service_template_on_referencing_runtimes(
            manager_api.handler, template_id
        )
    with pytest.raises(ValueError, match="template_override is required"):
        await ptr.update_service_template_on_referencing_runtimes(
            manager_api.handler, template_id, template_override=None
        )
    # 两种漏传都不得发出任何下发（更不能发出空载荷）
    assert sim.payloads == []


@pytest.mark.asyncio
async def test_inline_container_wires_saved_without_runtime_sync(manager_api, monkeypatch):
    """模板请求内联携带的容器 wire 只写 Manager，不推 Runtime。"""
    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=True)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    inline = {
        "container_id": "c-agentserver",
        "name": "agent-server",
        "image": "example/agent:inline",
        "imagePullPolicy": "IfNotPresent",
        "ports": [{"name": "sse", "containerPort": 8080}],
    }
    resp = await manager_api.http.patch(
        manager_api.templates_url(f"/service-config-templates/{template_id}"),
        json={"data": {"config_sync": {"containers": [inline]}}},
    )
    assert resp.status_code == 200
    assert sim.payloads == []

    stored = await manager_api.handler.get(
        "service_config_container", {"container_id": "c-agentserver"}
    )
    stored_template = await manager_api.handler.get(
        "service_config_template", {"template_id": template_id}
    )
    assert stored.image == "example/agent:inline"
    assert stored_template.data is None  # 容器已剥离出 data，与改动前一致


@pytest.mark.asyncio
async def test_partial_apply_no_longer_happens_on_template_patch(manager_api, monkeypatch):
    """多实例引用时 PATCH 仍只写 Manager，不因某个 Runtime 拒绝而回滚。"""
    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    await _add_online_instance(
        manager_api, template_id, name="ut-second-instance", port=28080
    )

    sim = _RuntimeSim(reject=True)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    resp = await manager_api.http.patch(
        manager_api.templates_url(f"/service-config-templates/{template_id}"),
        json={"min_idle_pods": 7},
    )
    assert resp.status_code == 200
    assert sim.payloads == []
    stored = await manager_api.handler.get(
        "service_config_template", {"template_id": template_id}
    )
    assert stored.min_idle_pods == 7


@pytest.mark.asyncio
async def test_inline_new_container_bound_in_same_request(manager_api, monkeypatch):
    """同请求内联新建容器并绑定：容器与模板都只写 Manager，不推 Runtime。"""
    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=True)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    new_sidecar = {
        "container_id": "c-side-new",
        "name": "box",
        "image": "example/box:1",
        "ports": [{"containerPort": 8321}],
    }
    resp = await manager_api.http.patch(
        manager_api.templates_url(f"/service-config-templates/{template_id}"),
        json={
            "sidecar_container_ids": ["c-side-new"],
            "data": {"config_sync": {"containers": [new_sidecar]}},
        },
    )
    assert resp.status_code == 200
    assert sim.payloads == []

    stored_container = await manager_api.handler.get(
        "service_config_container", {"container_id": "c-side-new"}
    )
    stored_template = await manager_api.handler.get(
        "service_config_template", {"template_id": template_id}
    )
    assert stored_container.image == "example/box:1"
    assert stored_template.sidecar_container_ids == ["c-side-new"]
