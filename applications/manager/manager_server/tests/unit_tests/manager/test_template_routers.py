# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""模板 CRUD API（template_routers）单元测试。"""

from __future__ import annotations

import asyncio

import pytest

from conftest import ManagerApiHarness
from demo_payloads import (
    container_templates,
    extension_config_templates,
    model_templates,
    mcp_templates,
    service_config_templates,
    expert_package_templates,
    skill_prebuilt_templates,
)
pytestmark = pytest.mark.unit

_TEMPLATE_CASES = [
    ("/model-templates", model_templates()[0][1]),
    ("/extension-config-templates", extension_config_templates()[0][1]),
    ("/skill-prebuilt-templates", skill_prebuilt_templates()[0][1]),
    ("/expert-package-templates", expert_package_templates()[0][1]),
    ("/mcp-templates", mcp_templates()[0][1]),
    ("/service-config-templates", service_config_templates()[0][1]),
]


@pytest.mark.parametrize("path,create_body", _TEMPLATE_CASES)
@pytest.mark.asyncio
async def test_template_crud_lifecycle(
    manager_api: ManagerApiHarness,
    path: str,
    create_body: dict,
):
    h = manager_api

    created = await h.post_json(path, create_body)
    template_id = created["template_id"]
    assert template_id
    assert created["template_name"] == create_body["template_name"]

    fetched = await h.get_json(f"{path}/{template_id}")
    assert fetched["template_id"] == template_id

    listed = await h.get_json(path, page=1, page_size=50)
    assert listed["total"] >= 1
    assert template_id in {item["template_id"] for item in listed["items"]}

    patched = await h.patch_json(
        f"{path}/{template_id}",
        {"enabled": False},
    )
    assert patched["enabled"] is False

    await h.delete_ok(f"{path}/{template_id}")

    missing = await h.http.get(h.templates_url(f"{path}/{template_id}"))
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_model_template_list_filter_by_model_type(manager_api: ManagerApiHarness):
    h = manager_api
    for _key, body in model_templates():
        await h.post_json("/model-templates", body)

    vision_rows = await h.get_json("/model-templates", model_type="vision")
    assert vision_rows["total"] >= 1
    for item in vision_rows["items"]:
        assert "vision" in item["model_type"]


@pytest.mark.asyncio
async def test_extension_config_template_list_filter(manager_api: ManagerApiHarness):
    h = manager_api
    for _key, body in extension_config_templates():
        await h.post_json("/extension-config-templates", body)

    gateway_hooks = await h.get_json(
        "/extension-config-templates",
        component="gateway",
        hook_type="pre_request",
    )
    assert gateway_hooks["total"] >= 1
    for item in gateway_hooks["items"]:
        assert item["component"] == "gateway"
        assert item["hook_type"] == "pre_request"


@pytest.mark.asyncio
async def test_runtime_json_batch_is_atomic_and_shares_containers(manager_api: ManagerApiHarness):
    api = manager_api.http
    url = "/api/v1/service-config-templates/import"
    shared = {"container_id": "batch-shared", "image": "test-agent:latest", "name": "agent"}
    first = {
        "template_name": "First",
        "main_container_id": shared["container_id"],
        "data": {"config_sync": {"containers": [shared]}},
    }
    second = {"template_name": "Second", "main_container_id": "missing"}
    rejected = await api.post(url, json={"templates": [first, second]})
    assert rejected.status_code == 400, rejected.text
    assert not await manager_api.handler.count_records("service_config_container", {})
    assert not await manager_api.handler.count_records("service_config_template", {})

    second["main_container_id"] = shared["container_id"]
    restored = await api.post(url, json={"templates": [first, second]})
    assert restored.status_code == 200, restored.text
    assert [row["template_name"] for row in restored.json()["data"]] == ["First", "Second"]
    assert await manager_api.handler.count_records("service_config_container", {}) == 1
    assert await manager_api.handler.count_records("service_config_template", {}) == 2

    second["template_name"] = "Must Roll Back"
    collision = await api.post(url, json={"templates": [first, second]})
    assert collision.status_code == 400, collision.text
    assert "conflicts with an existing record" in collision.text
    assert await manager_api.handler.count_records("service_config_container", {}) == 1
    assert await manager_api.handler.count_records("service_config_template", {}) == 2


# --- service_config_container（容器模板）---


@pytest.mark.asyncio
async def test_container_template_crud_lifecycle(manager_api: ManagerApiHarness):
    h = manager_api
    _key, create_body = container_templates()[0]

    created = await h.post_json("/container-templates", create_body)
    template_id = created["template_id"]
    assert template_id
    assert created["container_id"] == create_body["container_id"]
    assert created["reference_count"] == 0

    fetched = await h.get_json(f"/container-templates/{template_id}")
    assert fetched["template_id"] == template_id

    listed = await h.get_json("/container-templates", page=1, page_size=50)
    assert listed["total"] >= 1
    assert template_id in {item["template_id"] for item in listed["items"]}

    patched = await h.patch_json(
        f"/container-templates/{template_id}", {"template_name": "改名后的容器模板"}
    )
    assert patched["template_name"] == "改名后的容器模板"

    await h.delete_ok(f"/container-templates/{template_id}")
    missing = await h.http.get(h.templates_url(f"/container-templates/{template_id}"))
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_container_template_delete_blocked_when_bound(manager_api: ManagerApiHarness):
    """容器模板被运行时模板绑定时删除须 400。"""
    from httpx import codes

    h = manager_api
    c_key, container_body = container_templates()[0]
    container = await h.post_json("/container-templates", container_body)

    s_key, svc_body = service_config_templates()[0]
    await h.post_json("/service-config-templates", svc_body)

    resp = await h.http.delete(
        h.templates_url(f"/container-templates/{container['template_id']}")
    )
    assert resp.status_code == codes.BAD_REQUEST
    detail = resp.json()["detail"]
    assert detail["code"] == "container_referenced_by_runtimes"
    assert detail["count"] == 1


@pytest.mark.asyncio
async def test_container_template_disable_blocked_when_bound(manager_api: ManagerApiHarness):
    """容器模板被运行时模板绑定时禁用须 400。"""
    from httpx import codes

    h = manager_api
    _c_key, container_body = container_templates()[0]
    container = await h.post_json("/container-templates", container_body)

    _s_key, svc_body = service_config_templates()[0]
    await h.post_json("/service-config-templates", svc_body)

    resp = await h.http.patch(
        h.templates_url(f"/container-templates/{container['template_id']}"),
        json={"enabled": False},
    )
    assert resp.status_code == codes.BAD_REQUEST
    detail = resp.json()["detail"]
    assert detail["code"] == "container_referenced_by_runtimes"
    assert detail["count"] == 1
    fetched = await h.get_json(f"/container-templates/{container['template_id']}")
    assert fetched["enabled"] is True


@pytest.mark.asyncio
async def test_service_config_template_reference_count_and_guards(
    manager_api: ManagerApiHarness,
):
    """运行时模板返回被引用数；被集群运行时资源引用时不能禁用或删除。"""
    from httpx import codes

    from manager_server.infrastructure.utils import utc_now

    h = manager_api
    _c_key, container_body = container_templates()[0]
    await h.post_json("/container-templates", container_body)

    _s_key, svc_body = service_config_templates()[0]
    created = await h.post_json("/service-config-templates", svc_body)
    assert created["reference_count"] == 0

    await h.handler.create(
        "instance_service_resource",
        {
            "resource_id": "binding-runtime-ref",
            "cluster_id": "cluster-runtime-ref",
            "ref_template_id": created["template_id"],
            "resource_name": "runtime",
            "priority": 0,
            "enabled": True,
            "granted_by": "admin",
            "created_at": utc_now(),
            "updated_at": utc_now(),
        },
    )

    fetched = await h.get_json(f"/service-config-templates/{created['template_id']}")
    assert fetched["reference_count"] == 1
    listed = await h.get_json("/service-config-templates", page=1, page_size=50)
    by_id = {item["template_id"]: item for item in listed["items"]}
    assert by_id[created["template_id"]]["reference_count"] == 1

    disable = await h.http.patch(
        h.templates_url(f"/service-config-templates/{created['template_id']}"),
        json={"enabled": False},
    )
    assert disable.status_code == codes.BAD_REQUEST
    disable_detail = disable.json()["detail"]
    assert disable_detail["code"] == "runtime_referenced_by_services"
    assert disable_detail["count"] == 1

    delete = await h.http.delete(
        h.templates_url(f"/service-config-templates/{created['template_id']}")
    )
    assert delete.status_code == codes.BAD_REQUEST
    delete_detail = delete.json()["detail"]
    assert delete_detail["code"] == "runtime_referenced_by_services"
    assert delete_detail["count"] == 1
    still = await h.get_json(f"/service-config-templates/{created['template_id']}")
    assert still["enabled"] is True
    assert still["reference_count"] == 1


@pytest.mark.asyncio
async def test_service_config_template_rejects_unknown_container_binding(manager_api: ManagerApiHarness):
    """运行时模板绑定不存在的容器模板须 400。"""
    from httpx import codes

    h = manager_api
    _key, svc_body = service_config_templates()[0]
    body = {**svc_body, "main_container_id": "c-not-exist"}
    resp = await h.http.post(h.templates_url("/service-config-templates"), json=body)
    assert resp.status_code == codes.BAD_REQUEST


@pytest.mark.asyncio
async def test_service_config_template_out_bound_containers(manager_api: ManagerApiHarness):
    """Out 投影返回 bound_containers 绑定摘要，data 不再内联 containers。"""
    h = manager_api
    for _key, body in container_templates():
        await h.post_json("/container-templates", body)

    s_key, svc_body = service_config_templates()[0]
    svc_body = {
        **svc_body,
        "sidecar_container_ids": ["c-jiuwenbox"],
        "data": {
            "config_sync": {
                "containers": [_demo_container_wire("c-jiuwenbox")],
            },
        },
    }
    created = await h.post_json("/service-config-templates", svc_body)

    briefs = created["bound_containers"]
    assert briefs is not None
    by_cid = {b["container_id"]: b for b in briefs}
    assert set(by_cid) == {"c-agentserver", "c-jiuwenbox"}
    assert by_cid["c-agentserver"]["template_name"] == "默认 AgentServer 容器"
    assert by_cid["c-jiuwenbox"]["image"] == "jiuwenclaw/jiuwenbox:latest"

    # data 不再回填容器列表
    sync = (created.get("data") or {}).get("config_sync") or {}
    assert "containers" not in sync

    # 容器模板引用计数
    listed = await h.get_json("/container-templates", page=1, page_size=50)
    ref_by_cid = {
        item["container_id"]: item["reference_count"] for item in listed["items"]
    }
    assert ref_by_cid.get("c-agentserver") == 1
    assert ref_by_cid.get("c-jiuwenbox") == 1


@pytest.mark.asyncio
async def test_expert_package_template_accepts_connector_dependent_hub_asset(manager_api: ManagerApiHarness):
    created = await manager_api.post_json(
        "/expert-package-templates",
        {
            "template_name": "鸿蒙专家",
            "packages": [
                {
                    "kind": "agent_template",
                    "asset_id": "794db1bfe8884d6897d62d3584894a59",
                },
            ],
        },
    )
    assert [item["asset_id"] for item in created["packages"]] == [
        "794db1bfe8884d6897d62d3584894a59",
    ]


@pytest.mark.asyncio
async def test_expert_package_template_revision_occ_returns_409(
    manager_api: ManagerApiHarness,
):
    """创建 revision=0；正确 expected_revision 保存涨到 1；再用 0 保存应 409。"""
    h = manager_api
    created = await h.post_json("/expert-package-templates", expert_package_templates()[0][1])
    template_id = created["template_id"]
    assert created["revision"] == 0

    first = await h.patch_json(
        f"/expert-package-templates/{template_id}",
        {
            "packages": [
                {
                    "kind": "agent_template",
                    "asset_id": "sales-expert",
                    "version": "1.0.0",
                },
                {
                    "kind": "agent_group",
                    "asset_id": "sales-team",
                    "version": "2.0.0",
                },
                {
                    "kind": "agent_template",
                    "asset_id": "extra-expert",
                    "version": "1.0.0",
                },
            ],
            "expected_revision": 0,
        },
    )
    assert first["revision"] == 1
    assert {item["asset_id"] for item in first["packages"]} == {
        "sales-expert",
        "sales-team",
        "extra-expert",
    }

    resp = await h.http.patch(
        h.templates_url(f"/expert-package-templates/{template_id}"),
        json={
            "packages": [
                {
                    "kind": "agent_template",
                    "asset_id": "sales-expert",
                    "version": "1.0.0",
                },
            ],
            "expected_revision": 0,
        },
    )
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "stale_template"

    current = await h.get_json(f"/expert-package-templates/{template_id}")
    assert current["revision"] == 1
    assert {item["asset_id"] for item in current["packages"]} == {
        "sales-expert",
        "sales-team",
        "extra-expert",
    }


@pytest.mark.asyncio
async def test_expert_package_template_enabled_toggle_bumps_revision(
    manager_api: ManagerApiHarness,
):
    """仅 PATCH enabled 也涨 revision；旧 revision 编辑 409；用开关返回值编辑 200。"""
    h = manager_api
    created = await h.post_json("/expert-package-templates", expert_package_templates()[0][1])
    template_id = created["template_id"]
    assert created["revision"] == 0

    toggled = await h.patch_json(
        f"/expert-package-templates/{template_id}",
        {"enabled": False},
    )
    assert toggled["enabled"] is False
    assert toggled["revision"] == 1

    resp = await h.http.patch(
        h.templates_url(f"/expert-package-templates/{template_id}"),
        json={
            "template_name": created["template_name"],
            "packages": created["packages"],
            "expected_revision": 0,
        },
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "stale_template"

    ok = await h.patch_json(
        f"/expert-package-templates/{template_id}",
        {
            "template_name": created["template_name"],
            "packages": created["packages"],
            "expected_revision": toggled["revision"],
        },
    )
    assert ok["template_id"] == template_id
    assert ok["revision"] == 2


@pytest.mark.asyncio
async def test_expert_package_template_concurrent_same_revision(
    manager_api: ManagerApiHarness,
):
    """同 expected_revision 并发保存：一成一 409，库内容属于成功方。"""
    h = manager_api
    created = await h.post_json("/expert-package-templates", expert_package_templates()[0][1])
    template_id = created["template_id"]
    assert created["revision"] == 0

    body_a = {
        "template_name": "concurrent-winner-a",
        "packages": [
            {
                "kind": "agent_template",
                "asset_id": "sales-expert",
                "version": "1.0.0",
            },
        ],
        "expected_revision": 0,
    }
    body_b = {
        "template_name": "concurrent-winner-b",
        "packages": [
            {
                "kind": "agent_group",
                "asset_id": "sales-team",
                "version": "2.0.0",
            },
        ],
        "expected_revision": 0,
    }

    resp_a, resp_b = await asyncio.gather(
        h.http.patch(
            h.templates_url(f"/expert-package-templates/{template_id}"),
            json=body_a,
        ),
        h.http.patch(
            h.templates_url(f"/expert-package-templates/{template_id}"),
            json=body_b,
        ),
    )
    statuses = {resp_a.status_code, resp_b.status_code}
    assert statuses == {200, 409}
    loser = resp_a if resp_a.status_code == 409 else resp_b
    winner = resp_a if resp_a.status_code == 200 else resp_b
    assert loser.json()["detail"]["code"] == "stale_template"
    winner_data = winner.json()["data"]
    assert winner_data["revision"] == 1

    current = await h.get_json(f"/expert-package-templates/{template_id}")
    assert current["revision"] == 1
    assert current["template_name"] == winner_data["template_name"]
    assert {item["asset_id"] for item in current["packages"]} == {
        item["asset_id"] for item in winner_data["packages"]
    }


def _demo_container_wire(container_id: str) -> dict:
    return {
        "container_id": container_id,
        "name": "jiuwenbox",
        "image": "jiuwenclaw/jiuwenbox:latest",
        "imagePullPolicy": "IfNotPresent",
    }


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("zh", "预置技能模板不存在或已被删除，请刷新列表后重试"),
        (
            "en",
            "Preset skill template not found or deleted. Refresh the list and try again.",
        ),
    ],
)
@pytest.mark.asyncio
async def test_skill_prebuilt_not_found_detail_localized(
    manager_api: ManagerApiHarness,
    language: str,
    expected: str,
):
    """并发删除后保存：404 detail 按 X-Language 返回本地化文案。"""
    h = manager_api
    _key, create_body = skill_prebuilt_templates()[0]
    created = await h.post_json("/skill-prebuilt-templates", create_body)
    template_id = created["template_id"]
    await h.delete_ok(f"/skill-prebuilt-templates/{template_id}")

    resp = await h.http.patch(
        h.templates_url(f"/skill-prebuilt-templates/{template_id}"),
        json={"description": "并发删除后保存"},
        headers={"X-Language": language},
    )

    assert resp.status_code == 404
    detail = resp.json()["detail"]
    assert detail["code"] == "skill_prebuilt_template_not_found"
    assert detail["message"] == expected


@pytest.mark.asyncio
async def test_execution_guard_overflow_returns_structured_field_error(
    manager_api: ManagerApiHarness,
):
    import copy

    from manager_server.schemas.execution_guard_body import DEFAULT_EXECUTION_GUARD_BODY

    body = {
        "template_name": "guard-overflow",
        "body": copy.deepcopy(DEFAULT_EXECUTION_GUARD_BODY),
    }
    body["body"]["model_anomaly_detection_rail"]["max_retries"] = 2147483648
    resp = await manager_api.http.post(
        manager_api.templates_url("/execution-guard-templates"),
        json=body,
    )
    assert resp.status_code == 400, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "execution_guard_above_maximum"
    assert detail["field"] == "max_retries"
    assert detail["maximum"] == 2147483647


@pytest.mark.asyncio
async def test_runtime_template_invalid_timezone_returns_structured_error(
    manager_api: ManagerApiHarness,
):
    _key, create_body = service_config_templates()[0]
    local_body = {
        **create_body,
        "template_name": "tz-local",
        "periodic_refresh_enabled": True,
        "periodic_refresh_times": ["01:00"],
        "periodic_refresh_timezone": "local",
    }
    local_resp = await manager_api.http.post(
        manager_api.templates_url("/service-config-templates"),
        json=local_body,
    )
    assert local_resp.status_code == 400, local_resp.text
    local_detail = local_resp.json()["detail"]
    assert local_detail["code"] == "periodic_refresh_timezone_local"
    assert local_detail["field"] == "periodic_refresh_timezone"

    unresolved_body = {
        **create_body,
        "template_name": "tz-unresolved",
        "periodic_refresh_enabled": True,
        "periodic_refresh_times": ["01:00"],
        "periodic_refresh_timezone": "Asia/asss",
    }
    unresolved_resp = await manager_api.http.post(
        manager_api.templates_url("/service-config-templates/import"),
        json={"templates": [unresolved_body]},
    )
    assert unresolved_resp.status_code == 400, unresolved_resp.text
    unresolved_detail = unresolved_resp.json()["detail"]
    assert unresolved_detail["code"] == "periodic_refresh_timezone_unresolved"
    assert unresolved_detail["value"] == "Asia/asss"


@pytest.mark.asyncio
async def test_runtime_template_import_keeps_mixed_validation_errors(
    manager_api: ManagerApiHarness,
):
    _key, create_body = service_config_templates()[0]
    unresolved_body = {
        **create_body,
        "template_name": "tz-unresolved",
        "periodic_refresh_enabled": True,
        "periodic_refresh_times": ["01:00"],
        "periodic_refresh_timezone": "Asia/asss",
    }
    resp = await manager_api.http.post(
        manager_api.templates_url("/service-config-templates/import"),
        json={
            "templates": [
                unresolved_body,
                {"namespace": "default", "main_container_id": "c-1"},
            ]
        },
    )
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert isinstance(detail, list)
    messages = [str(item.get("msg") or "") for item in detail]
    assert any("Asia/asss" in msg and "cannot be resolved" in msg for msg in messages)
    assert any("Field required" in msg for msg in messages)


@pytest.mark.asyncio
async def test_model_template_invalid_headers_keeps_fastapi_validation_error(
    manager_api: ManagerApiHarness,
):
    _key, create_body = model_templates()[0]
    body = {
        **create_body,
        "template_name": "invalid-headers",
        "data": {"headers": "text"},
    }
    resp = await manager_api.http.post(
        manager_api.templates_url("/model-templates"),
        json=body,
    )
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert isinstance(detail, list)
    messages = [str(item.get("msg") or "") for item in detail]
    assert any("data.headers must be an object" in msg for msg in messages)
    assert all(
        not (isinstance(item, dict) and item.get("code") == "execution_guard_not_object")
        for item in detail
    )
