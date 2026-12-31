# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved
"""部署任务 API 测试：defaults / 创建 / 列表 / 详情 / 日志 / 取消（执行器不启动，纯 CRUD 面）。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.asyncio

_DEPLOYMENTS = "/api/v1/deployments"

# 与工具树校验对齐的最小 env（create 经 defaults 播种路径补全，这里只放关键项；
# k8s 形态 SANDBOX_TYPE 留空派生 jiuwenbox，创建校验要求沙箱镜像）
_BASE_ENV = {
    "AGENT_RUNTIME_IMAGE": "swr.example/agent-runtime:1.0",
    "JIUWENBOX_IMAGE": "swr.example/jiuwenswarm-sandbox:1.0",
}


@pytest.fixture
def tool_available(monkeypatch: pytest.MonkeyPatch):
    """跳过 kubectl/yq/kubeconfig 环境探测（单元测试不依赖宿主机工具）。"""
    from manager_server.core.deployment import service as service_mod
    from manager_server.routers import deployment_routers as router_mod

    monkeypatch.setattr(service_mod, "check_tool_available", lambda: (True, ""))
    monkeypatch.setattr(router_mod, "check_tool_available", lambda: (True, ""))


async def test_defaults_seeded_and_masked(manager_api, tool_available, monkeypatch):
    # 播种源固定注入（.env.custom 唯一真源；不依赖仓里可能存在的未跟踪文件）
    from manager_server.core.deployment import service as service_mod

    monkeypatch.setattr(
        service_mod,
        "parse_env_custom",
        lambda *a, **k: {
            "MARIADB_IMAGE": "swr.example/mariadb-amd64:11.8",
            "MANAGER_SERVER_IMAGE": "swr.example/manager-server:15y",
            "MARIADB_ROOT_PASSWORD": "Root@123456",
            "CLUSTER_TYPE": "k8s",   # 白名单外 → 不播种
        },
    )
    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/defaults")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["available"] is True
    assert "tool_version" in data
    env = data["env"]
    assert env["MARIADB_IMAGE"] == "swr.example/mariadb-amd64:11.8"
    assert "CLUSTER_TYPE" not in env   # 白名单外不播种
    assert "MANAGER_SERVER_IMAGE" not in env   # 管理面镜像不展示（产品面才经部署）
    assert "MANAGER_WEB_REPLICAS" not in env   # 管理面副本同样不展示
    for key, value in env.items():
        if "PASSWORD" in key or "SECRET" in key:
            assert value in ("", "******")

    # PUT 写入真实密码后回读为掩码
    resp = await manager_api.http.put(
        f"{_DEPLOYMENTS}/defaults",
        json={"env": {"MARIADB_ROOT_PASSWORD": "Secret@1"}},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["env"]["MARIADB_ROOT_PASSWORD"] == "******"


async def test_defaults_update_and_mask_roundtrip(manager_api, tool_available):
    resp = await manager_api.http.put(
        f"{_DEPLOYMENTS}/defaults",
        json={"env": {"GATEWAY_REPLICAS": "3", "MARIADB_ROOT_PASSWORD": "NewP@ss"}},
    )
    assert resp.status_code == 200
    env = resp.json()["data"]["env"]
    assert env["GATEWAY_REPLICAS"] == "3"
    assert env["MARIADB_ROOT_PASSWORD"] == "******"

    # 掩码值原样传回不覆盖真实密码
    resp = await manager_api.http.put(
        f"{_DEPLOYMENTS}/defaults",
        json={"env": {"MARIADB_ROOT_PASSWORD": "******"}},
    )
    assert resp.status_code == 200

    resp = await manager_api.http.put(
        f"{_DEPLOYMENTS}/defaults",
        json={"env": {"NOT_A_KEY": "x"}},
    )
    assert resp.status_code == 400

    # PUT 之后存储不得混入强制键（历史 bug：混入后 POST 创建任务报"不支持的配置键"）
    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/defaults")
    stored = resp.json()["data"]["env"]
    assert "CLUSTER_TYPE" not in stored
    assert "MODE" not in stored


async def test_create_list_get_flow(manager_api, tool_available):
    resp = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={
            "namespace": "ns-flow",
            "cluster_name": "flow-instance",
            "deploy_mode": "full",
            "env": _BASE_ENV,
        },
    )
    assert resp.status_code == 200, resp.text
    deployment_id = resp.json()["data"]["deployment_id"]
    assert deployment_id.startswith("dp-")

    resp = await manager_api.http.get(_DEPLOYMENTS + "/", params={"namespace": "ns-flow"})
    assert resp.status_code == 200
    listed = resp.json()["data"]
    assert listed["total"] == 1
    assert listed["items"][0]["deployment_id"] == deployment_id

    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/{deployment_id}")
    assert resp.status_code == 200
    detail = resp.json()["data"]
    assert detail["status"] == "pending"
    assert detail["action"] == "up"
    assert detail["deploy_mode"] == "full"
    # deploy_mode 必须持久化进 params.env（执行器按 defaults+params.env 重新 merge）
    assert detail["params"]["env"]["AGENT_RUNTIME_DEPLOY_MODE"] == "full"
    assert "defaults_snapshot" not in detail   # 不外露（含密码）

    # 日志：任务未跑，空集
    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/{deployment_id}/logs")
    assert resp.status_code == 200
    assert resp.json()["data"]["items"] == []


async def test_defaults_route_not_swallowed_by_id(manager_api, tool_available):
    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/defaults")
    assert resp.status_code == 200
    assert "env" in resp.json()["data"]


async def test_create_conflict_same_namespace(manager_api, tool_available):
    body = {"namespace": "ns-conflict", "cluster_name": "a", "env": _BASE_ENV}
    resp = await manager_api.http.post(f"{_DEPLOYMENTS}/", json=body)
    assert resp.status_code == 200
    resp = await manager_api.http.post(f"{_DEPLOYMENTS}/", json=body)
    assert resp.status_code == 409


async def test_create_validation_errors(manager_api, tool_available):
    async def _create(payload: dict) -> int:
        resp = await manager_api.http.post(f"{_DEPLOYMENTS}/", json=payload)
        return resp.status_code

    assert await _create({"namespace": "Bad_NS", "cluster_name": "a", "env": _BASE_ENV}) == 400
    assert await _create({"namespace": "ns-v", "cluster_name": "a", "env": {"BAD_KEY": "1"}}) == 400
    assert await _create(
        {"namespace": "ns-v", "cluster_name": "a", "env": {"GATEWAY_IMAGE": "bad image"}}
    ) == 400
    assert await _create(
        {"namespace": "ns-v", "cluster_name": "a", "deploy_mode": "off", "env": _BASE_ENV}
    ) == 422   # pydantic 枚举校验


async def test_create_persists_optional_cluster_id(manager_api, tool_available):
    resp = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={
            "namespace": "ns-cluster-id",
            "cluster_name": "named",
            "cluster_id": " cluster-mz ",
            "env": _BASE_ENV,
        },
    )
    assert resp.status_code == 200, resp.text
    deployment_id = resp.json()["data"]["deployment_id"]
    detail = (
        await manager_api.http.get(f"{_DEPLOYMENTS}/{deployment_id}")
    ).json()["data"]
    assert detail["params"]["cluster_id"] == "cluster-mz"

    blank = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={
            "namespace": "ns-cluster-id-blank",
            "cluster_name": "named",
            "cluster_id": "  ",
            "env": _BASE_ENV,
        },
    )
    assert blank.status_code == 200, blank.text
    blank_id = blank.json()["data"]["deployment_id"]
    blank_detail = (
        await manager_api.http.get(f"{_DEPLOYMENTS}/{blank_id}")
    ).json()["data"]
    assert "cluster_id" not in blank_detail["params"]

    invalid = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={
            "namespace": "ns-cluster-id-bad",
            "cluster_name": "named",
            "cluster_id": "-bad",
            "env": _BASE_ENV,
        },
    )
    assert invalid.status_code == 400


async def test_cancel_pending_then_recreate_allowed(manager_api, tool_available):
    body = {"namespace": "ns-cancel", "cluster_name": "a", "env": _BASE_ENV}
    resp = await manager_api.http.post(f"{_DEPLOYMENTS}/", json=body)
    deployment_id = resp.json()["data"]["deployment_id"]

    resp = await manager_api.http.post(f"{_DEPLOYMENTS}/{deployment_id}/cancel")
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "cancelled"

    # 终态再取消 → 409；同 ns 重新创建放行
    resp = await manager_api.http.post(f"{_DEPLOYMENTS}/{deployment_id}/cancel")
    assert resp.status_code == 409
    resp = await manager_api.http.post(f"{_DEPLOYMENTS}/", json=body)
    assert resp.status_code == 200


async def test_get_missing_returns_404(manager_api, tool_available):
    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/dp-nothing")
    assert resp.status_code == 404
    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/dp-nothing/logs")
    assert resp.status_code == 404


async def test_defaults_sync_from_snapshot(manager_api, tool_available, monkeypatch):
    """manager up 注入的快照在启动同步时覆盖 defaults（开箱即用链路）。"""
    from manager_server.core.deployment import service as service_mod
    from manager_server.infrastructure.config import settings

    monkeypatch.setattr(
        settings,
        "deploy_env_snapshot",
        '{"GATEWAY_IMAGE":"swr.example/gw:16y","MARIADB_ROOT_PASSWORD":"should-drop",'
        '"EVIL_KEY":"x","DB_TYPE":"mysql"}',
    )
    synced = await service_mod.sync_defaults_from_snapshot(manager_api.handler)
    assert synced == 2   # 敏感键与白名单外键被剔除

    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/defaults")
    env = resp.json()["data"]["env"]
    assert env["GATEWAY_IMAGE"] == "swr.example/gw:16y"
    assert env["DB_TYPE"] == "mysql"
    assert "MARIADB_ROOT_PASSWORD" not in env   # 注入侧已剔除敏感键
    assert "EVIL_KEY" not in env

    # 二次同步：覆盖旧值（版本升级跟进），操作员自配键保留
    monkeypatch.setattr(
        settings, "deploy_env_snapshot", '{"GATEWAY_IMAGE":"swr.example/gw:17y"}'
    )
    await manager_api.http.put(
        f"{_DEPLOYMENTS}/defaults", json={"env": {"WEB_REPLICAS": "2"}}
    )
    await service_mod.sync_defaults_from_snapshot(manager_api.handler)
    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/defaults")
    env = resp.json()["data"]["env"]
    assert env["GATEWAY_IMAGE"] == "swr.example/gw:17y"   # 跟进新版
    assert env["WEB_REPLICAS"] == "2"                     # 操作员键保留


async def test_create_down_action_task(manager_api, tool_available):
    resp = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={
            "namespace": "ns-down",
            "cluster_name": "down-instance",
            "action": "down",
            "env": _BASE_ENV,
        },
    )
    assert resp.status_code == 200, resp.text
    deployment_id = resp.json()["data"]["deployment_id"]
    resp = await manager_api.http.get(f"{_DEPLOYMENTS}/{deployment_id}")
    detail = resp.json()["data"]
    assert detail["action"] == "down"
    assert detail["params"]["action"] == "down"


async def test_create_with_env_custom_text_import(manager_api, tool_available):
    """.env.custom 全量文本导入：解析生效、白名单拦脏键、显式 env 优先。"""
    text = (
        "# 注释行忽略\n"
        'GATEWAY_REPLICAS="3"\n'
        "WEB_REPLICAS=2\n"
        "TEAM_SKILLS_HUB_AUTH_MODE=keycloak\n"
        "TEAM_SKILLS_HUB_BASE_URL=https://hub.example.test\n"
        "TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF=skill-publish\n"
        "GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP=true\n"
        "JIUWENBOX_IMAGE=swr.example/jiuwenswarm-sandbox:1.0\n"   # k8s 派生沙箱需镜像（不依赖本地 .env.custom 播种）
        'MARIADB_ROOT_PASSWORD="Imported@123"\n'
        "CLUSTER_TYPE=k8s\n"          # 强制键：merge 时忽略
        "JUNK_LINE_WITHOUT_EQ\n"      # 无等号：宽容忽略
    )
    resp = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={
            "namespace": "ns-import",
            "cluster_name": "import-instance",
            "env_custom_text": text,
            # 与其它 create 用例一致：基础镜像项显式给，单元测试不依赖工具树
            # .env.custom；显式 env 优先于文本
            "env": {**_BASE_ENV, "GATEWAY_REPLICAS": "5"},
        },
    )
    assert resp.status_code == 200, resp.text
    deployment_id = resp.json()["data"]["deployment_id"]
    detail = (await manager_api.http.get(f"{_DEPLOYMENTS}/{deployment_id}")).json()["data"]
    task_env = detail["params"]["env"]
    assert task_env["GATEWAY_REPLICAS"] == "5"
    assert task_env["WEB_REPLICAS"] == "2"
    assert task_env["TEAM_SKILLS_HUB_AUTH_MODE"] == "keycloak"
    assert task_env["TEAM_SKILLS_HUB_BASE_URL"] == "https://hub.example.test"
    assert task_env["TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF"] == "skill-publish"
    assert task_env["GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP"] == "true"
    assert task_env["JIUWENBOX_IMAGE"].startswith("swr.example/")
    assert task_env["MARIADB_ROOT_PASSWORD"] == "******"   # 敏感键出参掩码
    assert "CLUSTER_TYPE" not in task_env

    # 文本含白名单外键 → 400 且指出键名
    resp = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={
            "namespace": "ns-import2",
            "cluster_name": "x",
            "env_custom_text": "NAMESPACE=ns-import2\nEVIL_KEY=1",
            "env": _BASE_ENV,
        },
    )
    assert resp.status_code == 400
    assert "EVIL_KEY" in resp.json()["detail"]


@pytest.mark.parametrize("source", ["env_custom_text", "env"])
async def test_import_generated_deployment_namespace(manager_api, tool_available, source):
    from manager_server.core.deployment.env_builder import build_env_custom, parse_env_custom_text

    namespace = "ns-import"
    text = build_env_custom({**_BASE_ENV, "GATEWAY_REPLICAS": "2"}, namespace=namespace)
    # The web form sends parsed keys in env. API clients can submit the original text.
    payload = text if source == "env_custom_text" else parse_env_custom_text(text)
    resp = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={"namespace": namespace, "cluster_name": "import", source: payload},
    )
    assert resp.status_code == 200, resp.text
    deployment_id = resp.json()["data"]["deployment_id"]
    detail = (await manager_api.http.get(f"{_DEPLOYMENTS}/{deployment_id}")).json()["data"]
    assert detail["namespace"] == namespace
    assert "NAMESPACE" not in detail["params"]["env"]
    assert detail["params"]["env"]["GATEWAY_REPLICAS"] == "2"


@pytest.mark.parametrize(
    ("text", "env"),
    [
        ("NAMESPACE=other", {"NAMESPACE": "ns-import"}),
        ("NAMESPACE=ns-import", {"NAMESPACE": "other"}),
    ],
)
async def test_reject_conflicting_deployment_namespace(manager_api, tool_available, text, env):
    resp = await manager_api.http.post(
        f"{_DEPLOYMENTS}/",
        json={
            "namespace": "ns-import",
            "cluster_name": "import",
            "env_custom_text": text,
            "env": {**_BASE_ENV, **env},
        },
    )
    assert resp.status_code == 400
    assert "NAMESPACE must match" in resp.json()["detail"]
