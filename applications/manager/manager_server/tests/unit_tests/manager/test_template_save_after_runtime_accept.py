# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""容器模板 / 运行时模板保存顺序（issue #7170）：Runtime 接受目标态后才落库。

Manager 先把目标态 config_sync 给 Runtime，全部在线实例接受才写自己的库；
Runtime 拒绝（如 409 CONFIG_SYNC_BUSY）时接口报错且库零改动——页面不会
留下一份未生效的配置。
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


async def _bind_template(manager_api, jiuwenclaw_id: str, template_id: str) -> None:
    await manager_api.handler.create(
        "instance_service_resource",
        {
            "resource_id": f"binding-{jiuwenclaw_id}",
            "jiuwenclaw_id": jiuwenclaw_id,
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
        "instance_info", {"jiuwenclaw_id": cluster_id}, {"runtime_status": "online"}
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
            jiuwenclaw_name=name,
            gateway_host=f"http://127.0.0.1:{port}",
            runtime_host=f"http://127.0.0.1:{port + 1}",
        ),
    )
    assert resp.status_code == 200, resp.text
    jiuwenclaw_id = resp.json()["data"]["jiuwenclaw_id"]
    await manager_api.handler.update(
        "instance_info", {"jiuwenclaw_id": jiuwenclaw_id}, {"runtime_status": "online"}
    )
    await _bind_template(manager_api, jiuwenclaw_id, template_id)
    return jiuwenclaw_id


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


# --- 目标模板行必传 / 内联容器延后落库 / 多实例部分生效 ---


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
@pytest.mark.parametrize("reject", [True, False])
async def test_inline_container_wires_saved_only_after_runtime_accepts(
    manager_api, monkeypatch, reject
):
    """模板请求内联携带的容器 wire 同样「接受后才落库」（容器目录不得被提前覆盖）。"""
    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=reject)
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
    # 下发载荷用的是内联目标态，不是库里的旧镜像
    pushed = {c["container_id"]: c for c in _rawdata(sim)["containers"]}
    assert pushed["c-agentserver"]["image"] == "example/agent:inline"
    assert "data" not in pushed["c-agentserver"]  # 内部簿记不出管理面

    stored = await manager_api.handler.get(
        "service_config_container", {"container_id": "c-agentserver"}
    )
    stored_template = await manager_api.handler.get(
        "service_config_template", {"template_id": template_id}
    )
    if reject:
        assert resp.status_code == 400
        assert stored.image == container_templates()[0][1]["image"]
        assert stored_template.data == {"demo": "s1"}
    else:
        assert resp.status_code == 200
        assert stored.image == "example/agent:inline"
        assert stored_template.data is None  # 容器已剥离出 data，与改动前一致


@pytest.mark.asyncio
async def test_partial_apply_names_already_switched_instances(manager_api, monkeypatch):
    """多实例下第一个接受、第二个拒绝：报错须点名已切换的实例，且仍不落库。"""
    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    # 再挂一个引用同模板的在线实例
    second = await _add_online_instance(
        manager_api, template_id, name="ut-second-instance", port=28080
    )
    # 推送按 jiuwenclaw_id 字典序进行：排前面的接受，排后面的被拒
    accepted, rejected = sorted([manager_api.jiuwenclaw_id, second])

    class _RejectLast(_RuntimeSim):
        async def __call__(self, jid, method, path, payload=None, **kwargs):
            self.payloads.append(dict(payload or {}))
            if jid != accepted:
                raise ValueError(_BUSY)
            return {"ok": True}

    sim = _RejectLast(reject=False)
    monkeypatch.setattr(rcs, "runtime_request", sim)

    resp = await manager_api.http.patch(
        manager_api.templates_url(f"/service-config-templates/{template_id}"),
        json={"min_idle_pods": 7},
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "pending reclaim" in detail          # 保留 Runtime 原因
    assert f"({accepted})" in detail            # 按「名称(id)」点名已切换的实例
    assert rejected not in detail               # 被拒的实例不算已切换
    assert "已切换到新配置" in detail
    stored = await manager_api.handler.get(
        "service_config_template", {"template_id": template_id}
    )
    assert stored.min_idle_pods == 2             # 仍不落库


@pytest.mark.asyncio
@pytest.mark.parametrize("reject", [True, False])
async def test_inline_new_container_bound_in_same_request(manager_api, monkeypatch, reject):
    """同请求内联新建容器并绑定：新容器必须进下发载荷，否则模板凑不齐容器、
    scope 会被全量契约整包删掉；落库同样延后到 Runtime 接受之后。"""
    template_id = await _bound_online_cluster(manager_api, monkeypatch)
    sim = _RuntimeSim(reject=reject)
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
    rawdata = _rawdata(sim)
    pushed = {c["container_id"]: c for c in rawdata["containers"]}
    assert pushed["c-side-new"]["image"] == "example/box:1"
    assert rawdata["templates"][0]["sidecar_container_ids"] == ["c-side-new"]
    assert len(rawdata["scopes"]) == 1

    stored_container = await manager_api.handler.get(
        "service_config_container", {"container_id": "c-side-new"}
    )
    stored_template = await manager_api.handler.get(
        "service_config_template", {"template_id": template_id}
    )
    if reject:
        assert resp.status_code == 400
        assert stored_container is None
        assert stored_template.sidecar_container_ids == []
    else:
        assert resp.status_code == 200
        assert stored_container.image == "example/box:1"
        assert stored_template.sidecar_container_ids == ["c-side-new"]
