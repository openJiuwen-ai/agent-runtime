# coding: utf-8
"""AdxPodClient 单测：配置装配、模板转换、创建归属/幂等、卷映射、探活分类、回收语义。

全部通过 ``httpx.MockTransport`` 模拟 ADX 管理面与原生 Ingress，不访问真实环境。
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest

from agent_runtime.errors import DeployFailed
from agent_runtime.resource_manager.adx_client import (
    AdxPodClient,
    AdxVolumeMapping,
    parse_volume_map,
)
from agent_runtime.resource_manager.models import (
    DEAD_POD_STATUSES,
    PodDeployInfo,
)

API_BASE = "https://api.adx.test"
INGRESS_BASE = "https://ingress.adx.test"
API_KEY = "api-secret-key"
INGRESS_KEY = "ingress-secret-key"


# ---------------------------------------------------------------- 假 ADX 服务端


def _b64_json(value) -> str:
    return base64.b64encode(json.dumps(value).encode("utf-8")).decode("ascii")


def _envelope(data=None, *, code: int = 200, message: str = "ok") -> dict:
    return {
        "code": code,
        "message": message,
        "data": None if data is None else _b64_json(data),
    }


def _error(
    status: int,
    code: str,
    retry: str,
    outcome: str,
    *,
    message: str = "failed",
    **extra,
) -> dict:
    return {
        "code": status,
        "message": message,
        "data": None,
        "error": {
            "code": code,
            "retry": retry,
            "outcome": outcome,
            "requestId": "req-x",
            **extra,
        },
    }


class FakeAdx:
    """最小 ADX 管理面 + 原生 Ingress 假实现（线程内同步 handler，供 MockTransport）。"""

    def __init__(self) -> None:
        self.api_requests: list[httpx.Request] = []
        self.ingress_requests: list[httpx.Request] = []
        self.create_bodies: list[dict] = []
        self.volume_bodies: list[dict] = []
        self.delete_paths: list[str] = []
        self.environments: dict[str, dict] = {}
        self.volumes: dict[str, dict] = {}
        self.create_handler = None
        self.delete_handler = None
        self.instances_handler = None
        self.volume_handler = None
        self.ingress_handler = None
        self.ingress_status = 200
        self.ingress_statuses: list[int] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # -- 请求分发 --------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(API_BASE):
            self.api_requests.append(request)
            if request.headers.get("x-auth") != API_KEY:
                return httpx.Response(
                    401, json=_error(401, "UNAUTHENTICATED", "never", "not_started")
                )
            path = request.url.path
            if request.method == "POST" and path == "/api/environment/v1/environments":
                body = json.loads(request.content)
                self.create_bodies.append(body)
                if self.create_handler is not None:
                    return self.create_handler(request, body)
                return self._default_create(request, body)
            if request.method == "POST" and path == "/api/environment/v1/volumes":
                body = json.loads(request.content)
                self.volume_bodies.append(body)
                if self.volume_handler is not None:
                    return self.volume_handler(request, body)
                existing = self.volumes.get(body["id"])
                if existing is None:
                    existing = {
                        "uid": f"uid-{body['id']}",
                        "spec": dict(body),
                        "revision": 1,
                    }
                    self.volumes[body["id"]] = existing
                return httpx.Response(200, json=_envelope(existing))
            if (
                request.method == "DELETE"
                and path.startswith("/api/environment/v1/environments/")
            ):
                env_id = path.rsplit("/", 1)[-1]
                self.delete_paths.append(env_id)
                if self.delete_handler is not None:
                    return self.delete_handler(request, env_id)
                self.environments.pop(env_id, None)
                return httpx.Response(200, json=_envelope(None))
            if request.method == "GET" and path == "/api/instances":
                instance_id = request.url.params.get("instance_id")
                if self.instances_handler is not None:
                    return self.instances_handler(request, instance_id)
                view = self.environments.get(instance_id)
                if view is None:
                    return httpx.Response(
                        404,
                        json=_error(
                            404,
                            "NOT_FOUND",
                            "never",
                            "terminal",
                            message="environment or node not found",
                            environmentId=instance_id,
                        ),
                    )
                return httpx.Response(200, json=[view])
            return httpx.Response(
                404, json=_error(404, "NOT_FOUND", "never", "terminal")
            )
        if url.startswith(INGRESS_BASE):
            self.ingress_requests.append(request)
            if request.headers.get("x-auth") != INGRESS_KEY:
                return httpx.Response(401, text="unauthorized")
            if self.ingress_handler is not None:
                return self.ingress_handler(request)
            status = (
                self.ingress_statuses.pop(0)
                if self.ingress_statuses
                else self.ingress_status
            )
            if status == 200:
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(status, text=f"status {status}")
        raise AssertionError(f"unexpected request: {request.method} {url}")

    def _default_create(
        self, request: httpx.Request, body: dict
    ) -> httpx.Response:
        namespace = body.get("namespace") or "default"
        env_id = f"{namespace}-{body['name']}"
        request_id = request.headers["x-request-id"]
        self.environments[env_id] = {
            "id": env_id,
            "status": "running",
            "failure": None,
        }
        return httpx.Response(
            200,
            json=_envelope(
                {
                    "environmentId": env_id,
                    "status": "running",
                    "requestId": request_id,
                    "newlyCreated": True,
                }
            ),
        )


# ---------------------------------------------------------------- 测试夹具


def make_client(fake: FakeAdx | None = None, **overrides) -> tuple[AdxPodClient, FakeAdx]:
    fake = fake or FakeAdx()
    kwargs = {
        "api_url": API_BASE,
        "ingress_url": INGRESS_BASE,
        "api_key": API_KEY,
        "ingress_key": INGRESS_KEY,
        "namespace": "default",
        "name_prefix": "agentserver",
        "request_timeout": 5.0,
        "health_probe_timeout": 1.0,
        "transport": fake.transport(),
    }
    kwargs.update(overrides)
    return AdxPodClient(**kwargs), fake


def make_main(**overrides) -> dict:
    main = {
        "name": "agent",
        "image": "registry.example/agentserver:1.2.3",
        "image_pull_policy": "IfNotPresent",
        "command": None,
        "args": None,
        "ports": [{"name": "sse", "container_port": 8766}],
        "env": {
            "AGENT_HTTP_ENABLED": "true",
            "AGENT_HTTP_PORT": "8766",
            "LOG_LEVEL": "info",
        },
        "env_from": None,
        "resources": {
            "cpu_request": None,
            "memory_request": None,
            "cpu_limit": None,
            "memory_limit": None,
        },
        "host_path_mounts": [],
        "configmap_mounts": [],
        "secret_mounts": [],
        "pvc_mounts": [],
        "nfs_mounts": [],
        "empty_dir_mounts": [],
        "csi_mounts": [],
        "security_context": {
            "run_as_user": None,
            "run_as_group": None,
            "privileged": False,
            "capabilities_add": [],
            "capabilities_drop": [],
            "seccomp_unconfined": False,
            "apparmor_unconfined": False,
        },
        "readiness_probe": {
            "probe_type": "http",
            "path": "/api/v1/health",
            "initial_delay": 5,
            "period": 10,
            "timeout": None,
            "command": None,
        },
        "restart_policy": None,
    }
    main.update(overrides)
    return main


def make_pod_spec(**overrides) -> dict:
    spec = {
        "namespace": "default",
        "sse_path": "/api/v1/events/stream",
        "ready_timeout": 240,
        "ready_poll_interval": 0.2,
        "main_container": make_main(),
        "sidecars": None,
        "init_sidecars": None,
        "pod_labels": {},
    }
    spec.update(overrides)
    return spec


VOLUME_MAP_ENV = (
    '{"workspace-a": {"storage_domain": "sfs", "path": "allocated/workspace-a",'
    ' "access_mode": "shared", "create_if_missing": false}}'
)


# ---------------------------------------------------------------- 配置与装配


def test_from_env_requires_four_mandatory_variables(monkeypatch):
    for key in (
        "AGENT_RUNTIME_ADX_API_URL",
        "AGENT_RUNTIME_ADX_INGRESS_URL",
        "AGENT_RUNTIME_ADX_API_KEY",
        "AGENT_RUNTIME_ADX_INGRESS_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    base = {
        "AGENT_RUNTIME_ADX_API_URL": API_BASE,
        "AGENT_RUNTIME_ADX_INGRESS_URL": INGRESS_BASE,
        "AGENT_RUNTIME_ADX_API_KEY": API_KEY,
        "AGENT_RUNTIME_ADX_INGRESS_KEY": INGRESS_KEY,
    }
    for key, value in base.items():
        monkeypatch.setenv(key, value)
    AdxPodClient.from_env()  # 全量存在时成功
    monkeypatch.delenv("AGENT_RUNTIME_ADX_API_KEY")
    with pytest.raises(ValueError, match="AGENT_RUNTIME_ADX_API_KEY"):
        AdxPodClient.from_env()


def test_from_env_defaults_and_health_timeout_fallback(monkeypatch):
    monkeypatch.setenv("AGENT_RUNTIME_ADX_API_URL", API_BASE + "/")
    monkeypatch.setenv("AGENT_RUNTIME_ADX_INGRESS_URL", INGRESS_BASE + "/")
    monkeypatch.setenv("AGENT_RUNTIME_ADX_API_KEY", API_KEY)
    monkeypatch.setenv("AGENT_RUNTIME_ADX_INGRESS_KEY", INGRESS_KEY)
    for key in (
        "AGENT_RUNTIME_ADX_NAMESPACE",
        "AGENT_RUNTIME_ADX_NAME_PREFIX",
        "AGENT_RUNTIME_ADX_REQUEST_TIMEOUT",
        "AGENT_RUNTIME_ADX_HEALTH_PROBE_TIMEOUT",
        "AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT",
        "AGENT_RUNTIME_ADX_VOLUME_MAP",
    ):
        monkeypatch.delenv(key, raising=False)

    client = AdxPodClient.from_env()
    assert client.namespace == "default"
    assert client.default_namespace == "default"
    assert client.request_timeout == 30.0
    assert client.health_probe_timeout == 3.0
    assert client._api_url == API_BASE
    assert client._ingress_url == INGRESS_BASE

    # 回退全局 AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT；ADX 专用变量优先
    monkeypatch.setenv("AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT", "7")
    assert AdxPodClient.from_env().health_probe_timeout == 7.0
    monkeypatch.setenv("AGENT_RUNTIME_ADX_HEALTH_PROBE_TIMEOUT", "9")
    assert AdxPodClient.from_env().health_probe_timeout == 9.0
    # 构造实参覆盖环境变量（Sam 装配可透传 config.health_probe_timeout）
    assert AdxPodClient.from_env(health_probe_timeout=4.5).health_probe_timeout == 4.5

    monkeypatch.setenv("AGENT_RUNTIME_ADX_NAMESPACE", "probe")
    monkeypatch.setenv("AGENT_RUNTIME_ADX_NAME_PREFIX", "rt")
    monkeypatch.setenv("AGENT_RUNTIME_ADX_REQUEST_TIMEOUT", "12")
    monkeypatch.setenv("AGENT_RUNTIME_ADX_VOLUME_MAP", VOLUME_MAP_ENV)
    client = AdxPodClient.from_env()
    assert client.namespace == "probe"
    assert client.request_timeout == 12.0
    assert client._volume_map["workspace-a"].volume_id == "workspace-a"
    assert client._volume_map["workspace-a"].path == "allocated/workspace-a"


def test_config_rejects_invalid_urls_tokens_and_keys(monkeypatch):
    # 非 HTTPS
    with pytest.raises(ValueError, match="https"):
        make_client(api_url="http://api.adx.test")
    with pytest.raises(ValueError, match="https"):
        make_client(ingress_url="http://ingress.adx.test")
    # URL 内嵌凭据 / query 拒绝
    with pytest.raises(ValueError, match="credentials"):
        make_client(api_url="https://user:pw@api.adx.test")
    with pytest.raises(ValueError, match="query"):
        make_client(ingress_url="https://ingress.adx.test?x=1")
    # 空凭据
    with pytest.raises(ValueError, match="API_KEY"):
        make_client(api_key=" ")
    with pytest.raises(ValueError, match="INGRESS_KEY"):
        make_client(ingress_key="")
    # namespace/prefix 含 Redis 键分隔符或控制字符
    for bad in ("a:b", "a{b}", "bad\nname", ""):
        with pytest.raises(ValueError):
            make_client(namespace=bad)
        with pytest.raises(ValueError):
            make_client(name_prefix=bad)
    # 非法超时
    with pytest.raises(ValueError):
        make_client(request_timeout=0)
    with pytest.raises(ValueError):
        make_client(health_probe_timeout=-1)


def test_parse_volume_map_valid_and_invalid():
    mapping = parse_volume_map(
        '{"workspace-a": {"volume_id": "vol-a", "storage_domain": "sfs",'
        ' "path": "allocated/a", "access_mode": "exclusive",'
        ' "create_if_missing": true,'
        ' "create_options": {"uid": 10001, "gid": 10001, "mode": "0700"}}}'
    )
    item = mapping["workspace-a"]
    assert item.volume_id == "vol-a"
    assert item.access_mode == "exclusive"
    assert item.create_if_missing is True
    assert item.create_options == {"uid": 10001, "gid": 10001, "mode": "0700"}
    assert item.ensure_body() == {
        "id": "vol-a",
        "source": {"type": "directory", "storage_domain": "sfs", "path": "allocated/a"},
        "access_mode": "exclusive",
        "create_if_missing": True,
        "create_options": {"uid": 10001, "gid": 10001, "mode": "0700"},
    }
    assert parse_volume_map(None) == {}
    assert parse_volume_map("  ") == {}

    bad_cases = [
        ("not-json", "valid JSON"),
        ("[]", "JSON object"),
        ('{"a": []}', "must be an object"),
        ('{"a": {"path": "p"}}', "storage_domain"),
        ('{"a": {"storage_domain": "sfs"}}', "path"),
        ('{"a": {"storage_domain": "sfs", "path": "/abs"}}', "relative"),
        ('{"a": {"storage_domain": "sfs", "path": "a/../b"}}', "escapes"),
        ('{"a": {"storage_domain": "sfs", "path": "a//b"}}', "escapes"),
        ('{"a": {"storage_domain": "sfs", "path": "a/"}}', "trailing"),
        ('{"a": {"storage_domain": "sfs", "path": "a\\\\b"}}', "backslash"),
        ('{"a": {"storage_domain": "sfs", "path": "p", "volume_id": ".."}}', "volume_id"),
        ('{"a": {"storage_domain": "sfs", "path": "p", "volume_id": "a/b"}}', "volume_id"),
        ('{"a": {"storage_domain": "sfs", "path": "p", "access_mode": "rw"}}', "access_mode"),
        ('{"a": {"storage_domain": "sfs", "path": "p", "create_if_missing": "yes"}}', "boolean"),
        ('{"a": {"storage_domain": "sfs", "path": "p", "unknown": 1}}', "unknown keys"),
        (
            '{"a": {"storage_domain": "sfs", "path": "p",'
            ' "create_options": {"uid": 1, "gid": 1, "mode": "0700"}}}',
            "create_if_missing=true",
        ),
        (
            '{"a": {"storage_domain": "sfs", "path": "p", "create_if_missing": true,'
            ' "create_options": {"uid": 1, "gid": 1, "mode": "777"}}}',
            "four octal",
        ),
        (
            '{"a": {"storage_domain": "sfs", "path": "p", "volume_id": "v"},'
            ' "b": {"storage_domain": "sfs", "path": "q", "volume_id": "v"}}',
            "conflicting",
        ),
    ]
    for raw, needle in bad_cases:
        with pytest.raises(ValueError, match=needle):
            parse_volume_map(raw)


# ---------------------------------------------------------------- 模板转换拒绝


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (lambda s: s.update(sidecars=[{"name": "sc"}]), "sidecars"),
        (lambda s: s.update(init_sidecars=[{"name": "isc"}]), "init_sidecars"),
        (
            lambda s: s["main_container"].update(
                host_path_mounts=[{"host_path": "/data", "mount_path": "/data",
                                   "read_only": False, "host_path_type": None}]
            ),
            "host_path_mounts",
        ),
        (
            lambda s: s["main_container"].update(
                configmap_mounts=[{"config_map_name": "cm", "mount_path": "/cm",
                                   "sub_path": None, "items": None, "read_only": True}]
            ),
            "configmap_mounts",
        ),
        (
            lambda s: s["main_container"].update(
                secret_mounts=[{"secret_name": "sec", "mount_path": "/sec",
                                "sub_path": None, "items": None}]
            ),
            "secret_mounts",
        ),
        (
            lambda s: s["main_container"].update(
                nfs_mounts=[{"server": "nfs", "path": "/x", "mount_path": "/x", "read_only": False}]
            ),
            "nfs_mounts",
        ),
        (
            lambda s: s["main_container"].update(
                csi_mounts=[{"driver": "d", "mount_path": "/csi", "read_only": True,
                             "volume_attributes": {}}]
            ),
            "csi_mounts",
        ),
        (
            lambda s: s["main_container"]["security_context"].update(privileged=True),
            "security_context.privileged",
        ),
        (
            lambda s: s["main_container"]["security_context"].update(run_as_user=1000),
            "security_context.run_as_user",
        ),
        (
            lambda s: s["main_container"]["security_context"].update(run_as_non_root=True),
            "security_context.run_as_non_root",
        ),
        (
            lambda s: s["main_container"]["security_context"].update(
                allow_privilege_escalation=False
            ),
            "security_context.allow_privilege_escalation",
        ),
        (
            lambda s: s["main_container"]["security_context"].update(
                selinux_type="custom_agent_t"
            ),
            "security_context.selinux_type",
        ),
        (
            lambda s: s["main_container"]["security_context"].update(
                seccomp_localhost_profile="agent-profile.json"
            ),
            "security_context.seccomp_localhost_profile",
        ),
        (lambda s: s.update(node_name="node-1"), "node_name"),
        (lambda s: s.update(fs_group=1000), "fs_group"),
        (lambda s: s["main_container"].update(args=["--port", "8766"]), "args without command"),
        (lambda s: s["main_container"].update(image=""), "image is required"),
    ],
)
async def test_deploy_rejects_untranslatable_template_fields(mutate, needle):
    spec = make_pod_spec()
    mutate(spec)
    client, fake = make_client()
    with pytest.raises(DeployFailed, match=needle):
        await client.deploy(spec)
    assert fake.api_requests == []  # 任何网络调用之前显式拒绝


async def test_deploy_rejects_missing_volume_mapping_before_network():
    spec = make_pod_spec()
    spec["main_container"]["pvc_mounts"] = [
        {"claim_name": "workspace-a", "mount_path": "/workspace", "read_only": False}
    ]
    client, fake = make_client()  # 未配置 AGENT_RUNTIME_ADX_VOLUME_MAP
    with pytest.raises(DeployFailed, match="AGENT_RUNTIME_ADX_VOLUME_MAP"):
        await client.deploy(spec)
    assert fake.api_requests == []


async def test_deploy_rejects_duplicate_pvc_mount_targets():
    spec = make_pod_spec()
    spec["main_container"]["pvc_mounts"] = [
        {"claim_name": "workspace-a", "mount_path": "/workspace", "read_only": False},
        {"claim_name": "workspace-b", "mount_path": "/workspace", "read_only": True},
    ]
    vol_map = parse_volume_map(
        '{"workspace-a": {"storage_domain": "sfs", "path": "a"},'
        ' "workspace-b": {"storage_domain": "sfs", "path": "b"}}'
    )
    client, fake = make_client(volume_map=vol_map)
    with pytest.raises(DeployFailed, match="duplicate pvc mount target"):
        await client.deploy(spec)
    assert fake.api_requests == []


# ---------------------------------------------------------------- deploy 正常链路


async def test_deploy_happy_path_translates_template_and_returns_ingress_url():
    client, fake = make_client()
    spec = make_pod_spec(
        pod_labels={"team": "aidc"},
        main_container=make_main(
            command=["python", "-m", "jiuwenswarm.server.app_agentserver"],
            args=["--port", "8766"],
            ports=[
                {"name": "sse", "container_port": 8766},
                {"name": "http", "container_port": 8767},
            ],
            resources={
                "cpu_request": "500m",
                "cpu_limit": "2",
                "memory_request": "512Mi",
                "memory_limit": "2Gi",
            },
        ),
    )
    info = await client.deploy(spec)

    assert isinstance(info, PodDeployInfo)
    env_id = info.pod_id
    assert env_id.startswith("default-agentserver-")
    assert info.namespace == "default"
    assert info.pod_ip == "ingress.adx.test"
    assert info.published_port == 8766
    assert info.newly_created is True
    assert info.pod_sse_url == (
        f"{INGRESS_BASE}/{env_id}/8766/api/v1/events/stream"
    )

    assert len(fake.create_bodies) == 1
    body = fake.create_bodies[0]
    assert body["name"] == env_id.split("-", 1)[1]
    assert body["namespace"] == "default"
    assert body["image"] == "registry.example/agentserver:1.2.3"
    assert body["ports"] == ["8766", "8767"]
    assert body["env"] == {
        "AGENT_HTTP_ENABLED": "true",
        "AGENT_HTTP_PORT": "8766",
        "LOG_LEVEL": "info",
    }
    assert body["labels"] == {"team": "aidc"}
    assert body["process"] == {
        "commands": [["python", "-m", "jiuwenswarm.server.app_agentserver", "--port", "8766"]]
    }
    assert "inheritEntrypoint" not in body
    assert body["cpu"] == 500 and body["cpu_limit"] == 2000
    assert body["memory"] == 512 and body["mem_limit"] == 2048
    assert body["readinessProbe"] == {
        "httpGet": {"port": 8766, "path": "/api/v1/health"},
        "initialDelaySeconds": 5,
        "periodSeconds": 10,
    }
    # 预算：ready_timeout=240 → reserve=5 → create≈233，且满足 contract 规则
    c, s, i = (
        body["createTimeoutSeconds"],
        body["scheduleTimeoutSeconds"],
        body["initCallTimeoutSeconds"],
    )
    assert s == 30
    assert c >= s and c - s >= 30
    assert i == c - 60
    assert 200 <= c <= 235

    create_req = [r for r in fake.api_requests if r.method == "POST"][0]
    assert create_req.headers["x-auth"] == API_KEY
    assert create_req.headers["x-request-id"].startswith("create-")
    # 创建后经入口确认健康：带入口凭据并保留实例/端口/路径前缀
    assert len(fake.ingress_requests) == 1
    probe = fake.ingress_requests[0]
    assert str(probe.url) == f"{INGRESS_BASE}/{env_id}/8766/api/v1/health"
    assert probe.headers["x-auth"] == INGRESS_KEY
    # 凭据不进入 URL / 响应体
    assert API_KEY not in str(probe.url)
    assert INGRESS_KEY not in info.pod_sse_url


async def test_deploy_without_command_uses_inherit_entrypoint():
    client, fake = make_client()
    await client.deploy(make_pod_spec())
    body = fake.create_bodies[0]
    assert body["inheritEntrypoint"] is True
    assert "process" not in body


async def test_deploy_command_without_args_builds_process():
    client, fake = make_client()
    spec = make_pod_spec(
        main_container=make_main(command=["uvicorn", "server:app"]),
    )
    await client.deploy(spec)
    body = fake.create_bodies[0]
    assert body["process"] == {"commands": [["uvicorn", "server:app"]]}
    assert "inheritEntrypoint" not in body


async def test_deploy_rejects_unknown_main_container_field():
    spec = make_pod_spec()
    spec["main_container"]["bogus_field"] = "x"
    client, fake = make_client()
    with pytest.raises(DeployFailed, match="bogus_field"):
        await client.deploy(spec)
    assert fake.api_requests == []


async def test_deploy_small_budget_uses_min_create_timeout_combo():
    client, fake = make_client()
    spec = make_pod_spec(ready_timeout=61, ready_poll_interval=0.1)
    await client.deploy(spec)
    body = fake.create_bodies[0]
    assert (
        body["createTimeoutSeconds"],
        body["scheduleTimeoutSeconds"],
        body["initCallTimeoutSeconds"],
    ) == (31, 0, 0)


@pytest.mark.parametrize(
    "resources,needle",
    [
        ({"cpu_request": "abc"}, "cannot parse quantity"),
        ({"cpu_request": "0.0005"}, "exact positive millicores"),
        ({"cpu_request": "100n"}, "unsupported CPU quantity"),
        ({"memory_request": "1000"}, "exact positive MiB"),
        ({"memory_request": "1GiB"}, "unsupported memory quantity"),
        ({"cpu_request": "100m", "cpu_limit": "50m"}, "cpu_limit"),
        ({"memory_request": "1Gi", "memory_limit": "512Mi"}, "memory_limit"),
    ],
)
async def test_deploy_rejects_unrepresentable_resources_before_network(resources, needle):
    spec = make_pod_spec(main_container=make_main(resources=resources))
    client, fake = make_client()
    with pytest.raises(DeployFailed, match=needle):
        await client.deploy(spec)
    assert fake.api_requests == []


async def test_deploy_maps_limit_only_resources_and_decimal_quantities():
    client, fake = make_client()
    spec = make_pod_spec(
        main_container=make_main(
            resources={
                "cpu_request": None,
                "cpu_limit": "1.5",
                "memory_request": None,
                "memory_limit": "1.5Gi",
            }
        )
    )
    await client.deploy(spec)
    body = fake.create_bodies[0]
    # 仅设 limit 时 request 跟随 limit（K8s 语义）；1.5Gi = 1536Mi 可精确表示
    assert body["cpu"] == 1500 and body["cpu_limit"] == 1500
    assert body["memory"] == 1536 and body["mem_limit"] == 1536


async def test_deploy_volume_mapping_ensures_once_and_builds_reference_mounts():
    vol_map = parse_volume_map(
        '{"workspace-a": {"volume_id": "vol-a", "storage_domain": "sfs",'
        ' "path": "allocated/workspace-a", "access_mode": "shared",'
        ' "create_if_missing": true,'
        ' "create_options": {"uid": 10001, "gid": 10001, "mode": "0700"}}}'
    )
    spec = make_pod_spec()
    spec["main_container"]["pvc_mounts"] = [
        {"claim_name": "workspace-a", "mount_path": "/home/app/.jiuwenswarm/profile", "read_only": False},
        {"claim_name": "workspace-a", "mount_path": "/data/ro", "read_only": True},
    ]
    client, fake = make_client(volume_map=vol_map)
    info = await client.deploy(spec)

    assert len(fake.volume_bodies) == 1
    assert fake.volume_bodies[0] == vol_map["workspace-a"].ensure_body()
    body = fake.create_bodies[0]
    assert body["mounts"] == [
        {
            "type": "bind",
            "target": "/home/app/.jiuwenswarm/profile",
            "options": ["rw"],
            "volume_id": "vol-a",
            "volume_uid": "uid-vol-a",
        },
        {
            "type": "bind",
            "target": "/data/ro",
            "options": ["ro"],
            "volume_id": "vol-a",
            "volume_uid": "uid-vol-a",
        },
    ]
    # 释放只删 Environment，不删 Volume/目录
    await client.delete(info.pod_id, info.namespace)
    assert fake.delete_paths == [info.pod_id]
    assert not any(
        r.method == "DELETE" and "/volumes" in r.url.path
        for r in fake.api_requests
    )
    assert "vol-a" in fake.volumes


async def test_deploy_volume_definition_conflict_rejected_before_create():
    vol_map = parse_volume_map(
        '{"workspace-a": {"storage_domain": "sfs", "path": "allocated/workspace-a"}}'
    )
    fake = FakeAdx()
    fake.volumes["workspace-a"] = {
        "uid": "uid-existing",
        "spec": {
            "id": "workspace-a",
            "source": {"type": "directory", "storage_domain": "sfs", "path": "allocated/other"},
            "access_mode": "shared",
            "create_if_missing": False,
        },
        "revision": 3,
    }
    client, _ = make_client(fake, volume_map=vol_map)
    spec = make_pod_spec()
    spec["main_container"]["pvc_mounts"] = [
        {"claim_name": "workspace-a", "mount_path": "/workspace", "read_only": False}
    ]
    with pytest.raises(DeployFailed, match="conflict.*path mismatch"):
        await client.deploy(spec)
    assert fake.create_bodies == []


async def test_deploy_volume_ensure_error_rejected_before_create():
    vol_map = parse_volume_map('{"workspace-a": {"storage_domain": "sfs", "path": "a"}}')
    fake = FakeAdx()

    def volume_handler(request, body):
        return httpx.Response(403, json=_error(403, "PERMISSION_DENIED", "never", "not_started"))

    fake.volume_handler = volume_handler
    client, _ = make_client(fake, volume_map=vol_map)
    spec = make_pod_spec()
    spec["main_container"]["pvc_mounts"] = [
        {"claim_name": "workspace-a", "mount_path": "/workspace", "read_only": False}
    ]
    with pytest.raises(DeployFailed, match="ensure volume failed.*PERMISSION_DENIED"):
        await client.deploy(spec)
    assert fake.create_bodies == []


# ---------------------------------------------------------------- 创建归属/幂等/重试


async def test_create_retries_once_with_same_identity_after_unknown_outcome():
    client, fake = make_client()
    calls = {"n": 0}

    def create_handler(request, body):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("timed out")
        return fake._default_create(request, body)

    fake.create_handler = create_handler
    info = await client.deploy(make_pod_spec())
    assert info.newly_created is True
    creates = [r for r in fake.api_requests if r.method == "POST"]
    assert len(creates) == 2
    # 相同请求身份（X-Request-Id + 名称 + 请求体）重放，不换名重建
    assert creates[0].headers["x-request-id"] == creates[1].headers["x-request-id"]
    assert fake.create_bodies[0] == fake.create_bodies[1]
    assert client.uncertain_creates == {}


async def test_create_unknown_twice_records_uncertain_identity_without_deletable_id():
    client, fake = make_client()
    calls = {"n": 0}

    def create_handler(request, body):
        calls["n"] += 1
        raise httpx.ReadTimeout("timed out")

    fake.create_handler = create_handler
    with pytest.raises(DeployFailed, match="outcome unknown") as ei:
        await client.deploy(make_pod_spec())
    exc = ei.value
    assert getattr(exc, "pod_id", "") == ""
    assert getattr(exc, "namespace", "") == ""
    creates = [r for r in fake.api_requests if r.method == "POST"]
    assert len(creates) == 2
    assert creates[0].headers["x-request-id"] == creates[1].headers["x-request-id"]
    assert len(client.uncertain_creates) == 1
    record = next(iter(client.uncertain_creates.values()))
    assert record["request_id"] == creates[0].headers["x-request-id"]
    assert record["expected_environment_id"] == (
        "default-" + fake.create_bodies[0]["name"]
    )
    assert fake.delete_paths == []


@pytest.mark.parametrize(
    "result_patch,needle",
    [
        ({"newlyCreated": False}, "newlyCreated is not boolean true"),
        ({"newlyCreated": None}, "newlyCreated is not boolean true"),
        ({"newlyCreated": "true"}, "newlyCreated is not boolean true"),
        ({"newlyCreated": 1}, "newlyCreated is not boolean true"),
        ({"newlyCreated": True, "requestId": "create-someone-else"}, "creation requestId mismatch"),
        ({"newlyCreated": True, "environmentId": "other-ns-agentserver-x"}, "environmentId mismatch"),
        ({"newlyCreated": True, "status": "pending"}, "status is not running"),
    ],
)
async def test_create_reuse_or_unknown_ownership_rejected_without_pod_id(result_patch, needle):
    client, fake = make_client()

    def create_handler(request, body):
        env_id = f"{body['namespace']}-{body['name']}"
        result = {
            "environmentId": env_id,
            "status": "running",
            "requestId": request.headers["x-request-id"],
            "newlyCreated": True,
        }
        result.update(result_patch)
        fake.environments[env_id] = {"id": env_id, "status": "running", "failure": None}
        return httpx.Response(200, json=_envelope(result))

    fake.create_handler = create_handler
    with pytest.raises(DeployFailed, match=needle) as ei:
        await client.deploy(make_pod_spec())
    exc = ei.value
    # 不得向资源池暴露可删 ID，也不得触发补偿删除
    assert getattr(exc, "pod_id", "") == ""
    assert getattr(exc, "namespace", "") == ""
    assert fake.delete_paths == []
    assert len(fake.create_bodies) == 1  # 明确复用/归属不明不重试
    assert len(client.uncertain_creates) == 1
    assert fake.ingress_requests == []


async def test_create_missing_newly_created_field_rejected():
    client, fake = make_client()

    def create_handler(request, body):
        env_id = f"{body['namespace']}-{body['name']}"
        return httpx.Response(
            200,
            json=_envelope(
                {
                    "environmentId": env_id,
                    "status": "running",
                    "requestId": request.headers["x-request-id"],
                }
            ),
        )

    fake.create_handler = create_handler
    with pytest.raises(DeployFailed, match="newlyCreated is not boolean true"):
        await client.deploy(make_pod_spec())


async def test_create_definitive_failure_is_not_retried():
    client, fake = make_client()
    fake.create_handler = lambda request, body: httpx.Response(
        400,
        json=_error(400, "INVALID_ARGUMENT", "never", "not_started", message="bad template"),
    )
    with pytest.raises(DeployFailed, match="INVALID_ARGUMENT"):
        await client.deploy(make_pod_spec())
    assert len(fake.create_bodies) == 1
    assert client.uncertain_creates == {}


async def test_create_structured_unknown_error_retried_same_identity():
    client, fake = make_client()
    calls = {"n": 0}

    def create_handler(request, body):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(
                503,
                json=_error(503, "OUTCOME_UNKNOWN", "same_operation", "unknown"),
            )
        return fake._default_create(request, body)

    fake.create_handler = create_handler
    info = await client.deploy(make_pod_spec())
    assert info.newly_created is True
    assert len(fake.create_bodies) == 2
    as_list = [r.headers["x-request-id"] for r in fake.api_requests if r.method == "POST"]
    assert as_list[0] == as_list[1]


async def test_create_409_terminal_failure_not_retried():
    client, fake = make_client()
    fake.create_handler = lambda request, body: httpx.Response(
        409,
        json=_error(
            409,
            "CONFLICT",
            "never",
            "not_started",
            message="environment is paused",
            environmentId="default-existing",
        ),
    )
    with pytest.raises(DeployFailed, match="CONFLICT") as ei:
        await client.deploy(make_pod_spec())
    assert getattr(ei.value, "pod_id", "") == ""
    assert len(fake.create_bodies) == 1


async def test_deploy_ingress_not_ready_attaches_owned_id_for_compensation():
    client, fake = make_client()
    fake.ingress_status = 503
    spec = make_pod_spec(ready_timeout=2, ready_poll_interval=0.1)
    with pytest.raises(DeployFailed, match="not reachable through ingress") as ei:
        await client.deploy(spec)
    exc = ei.value
    env_id = list(fake.environments)[0]
    # 归属已确认后才允许把补偿 ID 交给上层兜底删除
    assert getattr(exc, "pod_id", "") == env_id
    assert getattr(exc, "namespace", "") == "default"
    assert client.uncertain_creates == {}


async def test_deploy_cancelled_during_create_records_uncertain(monkeypatch):
    import asyncio

    client, fake = make_client()

    def create_handler(request, body):
        raise asyncio.CancelledError

    fake.create_handler = create_handler
    with pytest.raises(asyncio.CancelledError):
        await client.deploy(make_pod_spec())
    assert len(client.uncertain_creates) == 1
    record = next(iter(client.uncertain_creates.values()))
    assert "cancelled" in record["reason"]


# ---------------------------------------------------------------- delete 语义


async def test_delete_idempotent_http_404_returns_success():
    client, fake = make_client()
    fake.delete_handler = lambda request, env_id: httpx.Response(
        404,
        json=_error(
            404,
            "NOT_FOUND",
            "never",
            "terminal",
            message="environment or node not found",
            environmentId=env_id,
        ),
    )
    assert await client.delete("default-agentserver-gone", "default") == "default-agentserver-gone"
    assert fake.delete_paths == ["default-agentserver-gone"]


async def test_delete_success_and_envelope_error_handling():
    client, fake = make_client()
    assert await client.delete("default-agentserver-a", "default") == "default-agentserver-a"
    assert fake.delete_paths == ["default-agentserver-a"]
    # 信封 code>=400（非 404）视为失败，交由 sweeper 下拍重试
    fake.delete_handler = lambda request, env_id: httpx.Response(
        200, json={"code": 503, "message": "busy", "data": None}
    )
    with pytest.raises(DeployFailed, match="envelope_code=503"):
        await client.delete("default-agentserver-b", "default")


async def test_delete_transport_or_5xx_error_raises_for_retry():
    client, fake = make_client()

    def delete_handler(request, env_id):
        raise httpx.ReadTimeout("timed out")

    fake.delete_handler = delete_handler
    with pytest.raises(DeployFailed, match="delete environment failed"):
        await client.delete("default-agentserver-x", "default")

    fake.delete_handler = lambda request, env_id: httpx.Response(
        503, json=_error(503, "OUTCOME_UNKNOWN", "same_operation", "unknown")
    )
    with pytest.raises(DeployFailed, match="OUTCOME_UNKNOWN"):
        await client.delete("default-agentserver-x", "default")


async def test_delete_and_get_skip_network_on_namespace_mismatch():
    client, fake = make_client()
    with pytest.raises(DeployFailed, match="namespace mismatch"):
        await client.delete("default-agentserver-x", "other-ns")
    assert await client.get_pod("default-agentserver-x", "other-ns") is None
    assert fake.api_requests == []


# ---------------------------------------------------------------- 状态查询


@pytest.mark.parametrize(
    "status,phase,ready,dead",
    [
        ("running", "Running", True, False),
        ("pending", "Pending", False, False),
        ("starting", "Pending", False, False),
        ("resuming", "Pending", False, False),
        ("pausing", "Pausing", False, False),
        ("paused", "Paused", False, False),
        ("failed", "Failed", False, True),
        ("deleting", "Terminating", False, True),
        ("deleted", "Terminating", False, True),
    ],
)
async def test_get_pod_maps_environment_status(status, phase, ready, dead):
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    view = {"id": env_id, "status": status}
    if status == "failed":
        view["failure"] = {"reason": "OomKilled", "message": "boom", "exit_code": 137}
    fake.environments[env_id] = view
    info = await client.get_pod(env_id, "default")
    assert info is not None
    assert info.pod_id == env_id
    assert info.namespace == "default"
    assert info.phase == phase
    assert info.ready is ready
    assert info.pod_ip == "ingress.adx.test"
    assert (info.phase in DEAD_POD_STATUSES) is dead
    if status == "failed":
        assert info.reason == "OomKilled"
    req = fake.api_requests[0]
    assert req.url.params["instance_id"] == env_id
    assert req.headers["x-auth"] == API_KEY


async def test_get_pod_confirmed_404_returns_none():
    client, fake = make_client()
    assert await client.get_pod("default-agentserver-missing", "default") is None


async def test_get_pod_unconfirmed_404_or_control_plane_error_raises():
    client, fake = make_client()
    fake.instances_handler = lambda request, instance_id: httpx.Response(
        404, text="<html>404 Not Found</html>"
    )
    with pytest.raises(DeployFailed, match="unconfirmed 404"):
        await client.get_pod("default-agentserver-x", "default")

    fake.instances_handler = lambda request, instance_id: httpx.Response(
        503, json=_error(503, "UNAVAILABLE", "after_backoff", "not_started")
    )
    with pytest.raises(DeployFailed, match="UNAVAILABLE"):
        await client.get_pod("default-agentserver-x", "default")

    fake.instances_handler = lambda request, instance_id: httpx.Response(
        200, json=[]
    )
    with pytest.raises(DeployFailed, match="empty array"):
        await client.get_pod("default-agentserver-x", "default")

    fake.instances_handler = lambda request, instance_id: httpx.Response(
        200, json=[{"id": "other-env", "status": "running"}]
    )
    with pytest.raises(DeployFailed, match="no matching instance"):
        await client.get_pod("default-agentserver-x", "default")

    def transport_error(request, instance_id):
        raise httpx.ConnectTimeout("timed out")

    fake.instances_handler = transport_error
    with pytest.raises(DeployFailed, match="get instance failed"):
        await client.get_pod("default-agentserver-x", "default")


async def test_get_pod_unknown_status_raises():
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    fake.environments[env_id] = {"id": env_id, "status": "mystery-state"}
    with pytest.raises(DeployFailed, match="unknown environment status"):
        await client.get_pod(env_id, "default")


# ---------------------------------------------------------------- 探活分类


async def test_probe_running_and_healthy_returns_true_and_uses_ingress_path():
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    fake.environments[env_id] = {"id": env_id, "status": "running"}
    ok = await client.probe_pod_health(
        pod_id=env_id,
        namespace="default",
        pod_ip="ingress.adx.test",
        sse_port=8766,
        health_path="/api/v1/health",
    )
    assert ok is True
    assert len(fake.ingress_requests) == 1
    req = fake.ingress_requests[0]
    assert str(req.url) == f"{INGRESS_BASE}/{env_id}/8766/api/v1/health"
    assert req.headers["x-auth"] == INGRESS_KEY


@pytest.mark.parametrize("status", ["paused", "pausing", "pending", "starting", "resuming"])
async def test_probe_skips_non_running_without_touching_ingress(status):
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    fake.environments[env_id] = {"id": env_id, "status": status}
    ok = await client.probe_pod_health(
        pod_id=env_id,
        namespace="default",
        pod_ip="ingress.adx.test",
        sse_port=8766,
        health_path="/api/v1/health",
    )
    # 不累计健康失败，也绝不主动访问入口（避免唤醒暂停实例）
    assert ok is True
    assert fake.ingress_requests == []


async def test_probe_app_500_returns_false():
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    fake.environments[env_id] = {"id": env_id, "status": "running"}
    fake.ingress_status = 500
    ok = await client.probe_pod_health(
        pod_id=env_id,
        namespace="default",
        pod_ip="ingress.adx.test",
        sse_port=8766,
        health_path="/api/v1/health",
    )
    assert ok is False
    assert len(fake.ingress_requests) == 1


async def test_probe_unexpected_non_200_app_response_returns_false():
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    fake.environments[env_id] = {"id": env_id, "status": "running"}
    fake.ingress_status = 204
    ok = await client.probe_pod_health(
        pod_id=env_id,
        namespace="default",
        pod_ip="ingress.adx.test",
        sse_port=8766,
        health_path="/api/v1/health",
    )
    assert ok is False


@pytest.mark.parametrize("code", [400, 401, 403, 404, 409, 426, 429, 502, 503, 504])
async def test_probe_ingress_or_ambiguous_status_raises_without_health_fail(code):
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    fake.environments[env_id] = {"id": env_id, "status": "running"}
    fake.ingress_status = code
    with pytest.raises(DeployFailed, match="ambiguous ingress"):
        await client.probe_pod_health(
            pod_id=env_id,
            namespace="default",
            pod_ip="ingress.adx.test",
            sse_port=8766,
            health_path="/api/v1/health",
        )


async def test_probe_network_error_raises_without_health_fail():
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    fake.environments[env_id] = {"id": env_id, "status": "running"}

    def ingress_error(request):
        raise httpx.ConnectError("connection refused")

    fake.ingress_handler = ingress_error
    with pytest.raises(DeployFailed, match="probe transport error"):
        await client.probe_pod_health(
            pod_id=env_id,
            namespace="default",
            pod_ip="ingress.adx.test",
            sse_port=8766,
            health_path="/api/v1/health",
        )


async def test_probe_management_query_failure_or_absent_raises_without_ingress():
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    # 确认不存在 → 抛异常（不计健康失败；Redis 条目由 sweeper 的 get_pod 回收）
    with pytest.raises(DeployFailed, match="confirmed absent"):
        await client.probe_pod_health(
            pod_id=env_id,
            namespace="default",
            pod_ip="ingress.adx.test",
            sse_port=8766,
            health_path="/api/v1/health",
        )
    assert fake.ingress_requests == []

    fake.instances_handler = lambda request, instance_id: httpx.Response(
        503, json=_error(503, "UNAVAILABLE", "after_backoff", "not_started")
    )
    with pytest.raises(DeployFailed, match="UNAVAILABLE"):
        await client.probe_pod_health(
            pod_id=env_id,
            namespace="default",
            pod_ip="ingress.adx.test",
            sse_port=8766,
            health_path="/api/v1/health",
        )
    assert fake.ingress_requests == []


async def test_probe_failed_or_deleting_environment_raises():
    client, fake = make_client()
    env_id = "default-agentserver-abc"
    fake.environments[env_id] = {"id": env_id, "status": "failed"}
    with pytest.raises(DeployFailed, match="not running"):
        await client.probe_pod_health(
            pod_id=env_id,
            namespace="default",
            pod_ip="ingress.adx.test",
            sse_port=8766,
            health_path="/api/v1/health",
        )
    assert fake.ingress_requests == []


async def test_probe_namespace_mismatch_raises():
    client, fake = make_client()
    with pytest.raises(DeployFailed, match="namespace mismatch"):
        await client.probe_pod_health(
            pod_id="default-agentserver-abc",
            namespace="other",
            pod_ip="ingress.adx.test",
            sse_port=8766,
            health_path="/api/v1/health",
        )
    assert fake.api_requests == []


async def test_probe_health_and_list_pods_rejected_explicitly():
    client, fake = make_client()
    with pytest.raises(DeployFailed, match="probe_pod_health"):
        await client.probe_health("ingress.adx.test", 8766, "/health")
    with pytest.raises(DeployFailed, match="list_pods"):
        await client.list_pods("default", "jiuwenswarm-component=agentserver")
    assert fake.api_requests == []


# ---------------------------------------------------------------- PodDeployInfo 兼容


def test_pod_deploy_info_new_fields_default_and_positional_compat():
    info = PodDeployInfo("pod-1", "default", "10.0.0.1", published_port=8766)
    assert info.pod_sse_url == ""
    assert info.newly_created is False
    legacy = PodDeployInfo("pod-2", "default", "127.0.0.1", "", "", 18080)
    assert legacy.published_port == 18080
    assert legacy.pod_sse_url == ""
    assert legacy.newly_created is False
    adx = PodDeployInfo(
        pod_id="default-rt-x",
        namespace="default",
        pod_ip="ingress.adx.test",
        published_port=8766,
        pod_sse_url="https://ingress.adx.test/default-rt-x/8766/api/v1/events/stream",
        newly_created=True,
    )
    assert adx.newly_created is True
    assert adx.pod_sse_url.endswith("/api/v1/events/stream")


def test_adx_volume_mapping_defaults():
    mapping = AdxVolumeMapping(
        claim_name="claim-1", volume_id="claim-1", storage_domain="sfs", path="a/b"
    )
    assert mapping.access_mode == "shared"
    assert mapping.create_if_missing is False
    assert mapping.create_options is None
    assert "create_options" not in mapping.ensure_body()


@pytest.mark.parametrize("mode", ["server", "local"])
def test_adx_runtime_assembly(mode, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from agent_runtime.config import AgentRuntimeConfig
    from agent_runtime.main import build_resources
    from openjiuwen_runtime.service import bootstrap

    for key, value in {"API_URL": API_BASE, "INGRESS_URL": INGRESS_BASE,
                       "API_KEY": API_KEY, "INGRESS_KEY": INGRESS_KEY,
                       "HEALTH_PROBE_TIMEOUT": "7"}.items():
        monkeypatch.setenv("AGENT_RUNTIME_ADX_" + key, value)
    monkeypatch.setenv("AGENT_RUNTIME_DEPLOY_MODE", "adx")
    monkeypatch.setenv("AGENT_RUNTIME_SQLITE_PATH", str(tmp_path / "runtime.db"))
    monkeypatch.setattr(bootstrap, "build_db_handler", lambda _: object())
    monkeypatch.setattr(bootstrap, "build_redis_client", lambda _: object())
    arc = AgentRuntimeConfig(mode=mode, deploy_mode=AgentRuntimeConfig.from_env().deploy_mode)
    with pytest.raises(ValueError, match="mTLS"):
        build_resources(None, arc, SimpleNamespace(enforced=True))
    _, _, client = build_resources(None, arc, SimpleNamespace(enforced=False))
    assert isinstance(client, AdxPodClient)
    assert client.health_probe_timeout == 7


@pytest.mark.parametrize("body", [b'{"ok":false}', b'{}', b'not json'])
async def test_adx_probe_rejects_unhealthy_200(body):
    client, fake = make_client()
    env_id = "default-agentserver-test"
    fake.environments[env_id] = {"id": env_id, "status": "running"}
    fake.ingress_handler = lambda _: httpx.Response(200, content=body)
    assert not await client.probe_pod_health(
        pod_id=env_id, namespace="default", pod_ip="ingress.adx.test",
        sse_port=8766, health_path="/api/v1/health")


async def test_adx_registration_and_cleanup():
    from unittest.mock import AsyncMock
    from agent_runtime.errors import InvalidParams
    from agent_runtime.resource_manager.orchestrator import ResourceOrchestrator

    client, fake = make_client()
    state = AsyncMock()
    rm = ResourceOrchestrator(state, client, deploy_mode="adx")
    pod_id, url = await rm._deploy_and_register(
        "scope", make_pod_spec(sse_path="/sse"), "1", "token", idle_flag=False)
    assert url == f"{INGRESS_BASE}/{pod_id}/8766/api/v1/events/stream"
    assert state.register_pod.await_args.kwargs["pod_sse_url"] == url
    with pytest.raises(InvalidParams):
        await rm.cleanup(None, None)
    assert pod_id in fake.environments


@pytest.mark.parametrize("result", ["absent", "registered", "unknown", "reuse"])
async def test_adx_register_failure_protects_existing_instance(result):
    from unittest.mock import AsyncMock
    from agent_runtime.resource_manager.orchestrator import ResourceOrchestrator

    client, state = AsyncMock(), AsyncMock()
    client.deploy.return_value = PodDeployInfo(
        "default-test", "default", "ingress.adx.test",
        pod_sse_url=INGRESS_BASE + "/default-test/8766/api/v1/events/stream",
        newly_created=result != "reuse")
    state.register_pod.side_effect = TimeoutError()
    state.pod_info.return_value = {} if result == "absent" else {"scope_id": "scope"}
    if result == "unknown":
        state.pod_info.side_effect = TimeoutError()
    rm = ResourceOrchestrator(state, client, deploy_mode="adx")
    with pytest.raises(DeployFailed):
        await rm._deploy_and_register("scope", make_pod_spec(), "1", "token", idle_flag=True)
    state.clear_deploy_token.assert_awaited_once_with("scope", "token")
    if result == "reuse":
        state.register_pod.assert_not_awaited()
    if result == "absent":
        client.delete.assert_awaited_once_with("default-test", "default")
    else:
        client.delete.assert_not_awaited()


async def test_adx_watch_skips_paused():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from agent_runtime.resource_manager.sweeper import ResourceSweeper

    client, state = AsyncMock(), AsyncMock()
    state.k = Mock()
    state.all_pod_ids.return_value = ["default-test"]
    state.pod_info.return_value = {"pod_ip": "ingress.adx.test", "sse_port": "8766"}
    client.get_pod.return_value = SimpleNamespace(phase="Paused", ready=False)
    await ResourceSweeper(state, client, None, deploy_mode="adx").watch_once()
    client.get_pod.assert_awaited_once()
    client.probe_pod_health.assert_not_awaited()
    state.reset_health_fail.assert_not_awaited()


def test_adx_gateway_origin_rejects_base_path():
    with pytest.raises(ValueError, match="origin"):
        make_client(ingress_url=INGRESS_BASE + "/unroutable")


async def test_adx_invalid_sse_suffix_rejected_before_creation():
    client, fake = make_client()
    with pytest.raises(DeployFailed, match="sse_path"):
        await client.deploy(make_pod_spec(sse_path="/other"))
    assert not fake.environments


# ---------------------------------------------------------------- envFrom 可信目录解析


def _write_env_source(root: Path, kind: str, name: str, files: dict[str, str]) -> Path:
    base = root / kind / name
    base.mkdir(parents=True, exist_ok=True)
    for key, value in files.items():
        (base / key).write_text(value, encoding="utf-8")
    return base


def _env_from_spec(entries: list[dict]) -> dict:
    spec = make_pod_spec()
    spec["main_container"]["env_from"] = entries
    return spec


def _cm_entry(name: str, *, prefix: str | None = None, optional: bool = False) -> dict:
    return {"prefix": prefix, "config_map_ref": {"name": name, "optional": optional}, "secret_ref": None}


def _secret_entry(name: str, *, prefix: str | None = None, optional: bool = False) -> dict:
    return {"prefix": prefix, "config_map_ref": None, "secret_ref": {"name": name, "optional": optional}}


async def test_env_from_requires_sources_dir_when_declared():
    spec = _env_from_spec([_secret_entry("jiuwenswarm-secret-configmap")])
    client, fake = make_client()
    with pytest.raises(DeployFailed, match="AGENT_RUNTIME_ADX_ENV_SOURCES_DIR"):
        await client.deploy(spec)
    assert fake.api_requests == []


async def test_env_from_resolves_from_trusted_dir_with_prefix_order_and_env_override(tmp_path, caplog):
    cm = _write_env_source(
        tmp_path,
        "configmap",
        "jiuwenswarm-agentserver-env",
        {
            "AGENT_HTTP_ENABLED": "true",
            "AGENT_HTTP_PORT": "8766",
            "LOG_LEVEL": "info",
        },
    )
    _write_env_source(
        tmp_path,
        "secret",
        "jiuwenswarm-secret-configmap",
        {
            "GATEWAY_DB_PASSWORD": "super-secret-db-pass",
            # 后列 secret 覆盖前列 configmap（K8s envFrom 顺序语义）
            "AGENT_HTTP_ENABLED": "false",
        },
    )
    # K8s 卷投影元数据 / 隐藏项 / 非合法环境变量名均跳过
    (cm / "..data").mkdir()
    (cm / ".hidden").write_text("hidden-value", encoding="utf-8")
    (cm / "1BAD").write_text("bad-value", encoding="utf-8")
    # K8s 卷投影以符号链接暴露真实 key（entry.is_file() 跟随链接）
    real = cm / "..data" / "LINKED_KEY"
    real.write_text("linked-value", encoding="utf-8")
    (cm / "LINKED_KEY").symlink_to(real)

    spec = _env_from_spec([
        _cm_entry("jiuwenswarm-agentserver-env"),
        _secret_entry("jiuwenswarm-secret-configmap", prefix="PRE_"),
    ])
    spec["main_container"]["env"] = {"LOG_LEVEL": "debug"}  # 显式 env 覆盖 envFrom
    client, fake = make_client(env_sources_dir=str(tmp_path))
    await client.deploy(spec)

    env = fake.create_bodies[0]["env"]
    assert env["AGENT_HTTP_ENABLED"] == "true"
    assert env["AGENT_HTTP_PORT"] == "8766"
    assert env["LOG_LEVEL"] == "debug"
    assert env["LINKED_KEY"] == "linked-value"
    assert env["PRE_GATEWAY_DB_PASSWORD"] == "super-secret-db-pass"
    assert env["PRE_AGENT_HTTP_ENABLED"] == "false"
    for skipped in ("1BAD", ".hidden", "..data", "hidden-value", "bad-value"):
        assert skipped not in env
    # 解析值绝不进入日志（仅记录来源与键数量）
    assert "super-secret-db-pass" not in caplog.text
    assert "linked-value" not in caplog.text


async def test_env_from_optional_missing_source_skipped(tmp_path):
    spec = _env_from_spec([_secret_entry("missing-secret", optional=True)])
    client, fake = make_client(env_sources_dir=str(tmp_path))
    await client.deploy(spec)
    env = fake.create_bodies[0]["env"]
    assert env == {
        "AGENT_HTTP_ENABLED": "true",
        "AGENT_HTTP_PORT": "8766",
        "LOG_LEVEL": "info",
    }


async def test_env_from_required_missing_source_rejected_before_network(tmp_path):
    spec = _env_from_spec([_secret_entry("missing-secret")])
    client, fake = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(
        DeployFailed, match="env_from source secret/missing-secret is missing"
    ):
        await client.deploy(spec)
    assert fake.api_requests == []


async def test_env_from_rejects_path_traversal_name_before_network(tmp_path):
    spec = _env_from_spec([_secret_entry("../escape")])
    client, fake = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(DeployFailed, match="name is invalid"):
        await client.deploy(spec)
    assert fake.api_requests == []


async def test_env_from_rejects_non_utf8_value_without_leaking_value(tmp_path):
    base = _write_env_source(tmp_path, "secret", "binary-secret", {})
    (base / "TOKEN").write_bytes(b"\xff\xfe\x00secret-bytes")
    spec = _env_from_spec([_secret_entry("binary-secret")])
    client, fake = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(DeployFailed, match="cannot read env_from source secret/binary-secret") as ei:
        await client.deploy(spec)
    assert "secret-bytes" not in str(ei.value)
    assert fake.api_requests == []


def test_env_sources_dir_config_validation_and_from_env(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="absolute"):
        make_client(env_sources_dir="relative/env-sources")
    client, _ = make_client(env_sources_dir=str(tmp_path))
    assert client.env_sources_dir == str(tmp_path)

    for key, value in {
        "API_URL": API_BASE,
        "INGRESS_URL": INGRESS_BASE,
        "API_KEY": API_KEY,
        "INGRESS_KEY": INGRESS_KEY,
    }.items():
        monkeypatch.setenv("AGENT_RUNTIME_ADX_" + key, value)
    monkeypatch.setenv("AGENT_RUNTIME_ADX_ENV_SOURCES_DIR", str(tmp_path))
    assert AdxPodClient.from_env().env_sources_dir == str(tmp_path)
    monkeypatch.delenv("AGENT_RUNTIME_ADX_ENV_SOURCES_DIR")
    assert AdxPodClient.from_env().env_sources_dir is None


# ---------------------------------------------------------------- emptyDir 临时目录映射


async def test_single_empty_dir_maps_to_ephemeral_cwd_with_nested_pvc():
    vol_map = parse_volume_map(
        '{"workspace-a": {"storage_domain": "sfs", "path": "allocated/workspace-a"}}'
    )
    spec = make_pod_spec()
    spec["main_container"]["empty_dir_mounts"] = [
        {
            "volume_name": "jiuwenswarm-home",
            "mount_path": "/home/app/.jiuwenswarm",
            "read_only": False,
        }
    ]
    spec["main_container"]["pvc_mounts"] = [
        {
            "claim_name": "workspace-a",
            "mount_path": "/home/app/.jiuwenswarm/profile",
            "read_only": False,
        }
    ]
    client, fake = make_client(volume_map=vol_map, empty_dir_cwd="/home/app/.jiuwenswarm")
    info = await client.deploy(spec)
    assert info.newly_created is True
    body = fake.create_bodies[0]
    assert body["cwd"] == "/home/app/.jiuwenswarm"
    assert body["mounts"] == [
        {
            "type": "bind",
            "target": "/home/app/.jiuwenswarm/profile",
            "options": ["rw"],
            "volume_id": "workspace-a",
            "volume_uid": "uid-workspace-a",
        }
    ]


async def test_without_empty_dir_no_cwd_is_sent():
    client, fake = make_client()
    await client.deploy(make_pod_spec())
    assert "cwd" not in fake.create_bodies[0]


@pytest.mark.parametrize(
    "mutate,needle",
    [
        (
            lambda m: m.update(empty_dir_mounts=[
                {"volume_name": "h", "mount_path": "/work", "read_only": True}
            ]),
            "read_only",
        ),
        (
            lambda m: m.update(empty_dir_mounts=[
                {"volume_name": "a", "mount_path": "/work/a", "read_only": False},
                {"volume_name": "b", "mount_path": "/work/b", "read_only": False},
            ]),
            "multiple empty_dir_mounts",
        ),
        (
            lambda m: m.update(empty_dir_mounts=[
                {"volume_name": "h", "mount_path": "/data/tmp", "read_only": False}
            ]),
            "nested under pvc",
        ),
        (
            lambda m: m.update(empty_dir_mounts=[
                {"volume_name": "h", "mount_path": "/workspace", "read_only": False}
            ]),
            "collides with pvc",
        ),
        (
            lambda m: m.update(empty_dir_mounts=[
                {"volume_name": "h", "mount_path": "relative", "read_only": False}
            ]),
            "absolute path",
        ),
        (
            lambda m: m.update(empty_dir_mounts=[
                {"mount_path": "/work", "medium": None, "size_limit": None}
            ]),
            "unsupported keys",
        ),
    ],
)
async def test_empty_dir_unmappable_shapes_rejected_before_network(mutate, needle):
    vol_map = parse_volume_map(
        '{"workspace-a": {"storage_domain": "sfs", "path": "allocated/workspace-a"}}'
    )
    spec = make_pod_spec()
    mutate(spec["main_container"])
    if needle in ("nested under pvc", "collides with pvc"):
        spec["main_container"]["pvc_mounts"] = [
            {
                "claim_name": "workspace-a",
                "mount_path": "/data" if needle == "nested under pvc" else "/workspace",
                "read_only": False,
            }
        ]
    client, fake = make_client(volume_map=vol_map)
    with pytest.raises(DeployFailed, match=needle):
        await client.deploy(spec)
    assert fake.api_requests == []


async def test_enterprise_template_shape_deploys_with_env_from_empty_dir_and_pvc(tmp_path):
    """企业版 agentserver 模板形态：configMapRef + secretRef + emptyDir + 嵌套 PVC。

    env 值来自可信本地目录（模拟部署侧只读挂载的 ConfigMap/Secret 投影），
    模板与创建请求里不出现密钥字面量；emptyDir 映射为 Environment 临时工作目录。
    """
    _write_env_source(
        tmp_path,
        "configmap",
        "jiuwenswarm-agentserver-env",
        {
            "AGENT_HTTP_ENABLED": "true",
            "AGENT_HTTP_HOST": "0.0.0.0",
            "AGENT_HTTP_PORT": "8766",
            "JIUWENSWARM_EDITION": "enterprise",
            "LOG_ROOT_PATH": "/home/app",
        },
    )
    _write_env_source(
        tmp_path,
        "secret",
        "jiuwenswarm-secret-configmap",
        {
            "GATEWAY_DB_PASSWORD": "db-pass-from-secret-projection",
            "REDIS_PASSWORD": "redis-pass-from-secret-projection",
        },
    )
    vol_map = parse_volume_map(
        '{"jiuwenswarm-pvc": {"storage_domain": "sfs", "path": "allocated/jiuwenswarm"}}'
    )
    spec = make_pod_spec(
        pod_labels={"app": "jiuwenswarm-agentserver"},
    )
    spec["main_container"].update(
        image="swr.example/jiuwenswarm-agentserver:1.0.0",
        env={},
        ports=[{"name": "sse", "container_port": 8766}],
        env_from=[
            {
                "prefix": None,
                "config_map_ref": {"name": "jiuwenswarm-agentserver-env", "optional": False},
                "secret_ref": None,
            },
            {
                "prefix": None,
                "config_map_ref": None,
                "secret_ref": {"name": "jiuwenswarm-secret-configmap", "optional": False},
            },
        ],
        empty_dir_mounts=[
            {
                "volume_name": "jiuwenswarm-home",
                "mount_path": "/home/app/.jiuwenswarm",
                "read_only": False,
            }
        ],
        pvc_mounts=[
            {
                "claim_name": "jiuwenswarm-pvc",
                "mount_path": "/home/app/.jiuwenswarm/profile",
                "read_only": False,
            }
        ],
        readiness_probe={
            "probe_type": "http",
            "path": "/api/v1/health",
            "initial_delay": 5,
            "period": 10,
            "timeout": None,
            "command": None,
        },
    )
    client, fake = make_client(
        volume_map=vol_map, env_sources_dir=str(tmp_path), empty_dir_cwd="/home/app/.jiuwenswarm"
    )
    info = await client.deploy(spec)

    body = fake.create_bodies[0]
    assert body["cwd"] == "/home/app/.jiuwenswarm"
    assert body["env"]["AGENT_HTTP_ENABLED"] == "true"
    assert body["env"]["AGENT_HTTP_PORT"] == "8766"
    assert body["env"]["JIUWENSWARM_EDITION"] == "enterprise"
    assert body["env"]["GATEWAY_DB_PASSWORD"] == "db-pass-from-secret-projection"
    assert body["env"]["REDIS_PASSWORD"] == "redis-pass-from-secret-projection"
    assert body["ports"] == ["8766"]
    assert body["readinessProbe"]["httpGet"] == {
        "port": 8766,
        "path": "/api/v1/health",
    }
    assert body["mounts"] == [
        {
            "type": "bind",
            "target": "/home/app/.jiuwenswarm/profile",
            "options": ["rw"],
            "volume_id": "jiuwenswarm-pvc",
            "volume_uid": "uid-jiuwenswarm-pvc",
        }
    ]
    assert body["inheritEntrypoint"] is True
    assert info.pod_sse_url == (
        f"{INGRESS_BASE}/{info.pod_id}/8766/api/v1/events/stream"
    )
    # 密钥只存在于创建请求 env 与可信目录，不进入模板 spec / 日志
    assert "db-pass-from-secret-projection" not in json.dumps(spec)
    assert "db-pass-from-secret-projection" not in info.pod_sse_url


@pytest.mark.parametrize("source, expected", [
    ("/health", "/api/v1/health"),
    ("/api/v1/health", "/api/v1/health"),
    ("/custom/ready", "/custom/ready"),
])
async def test_adx_health_path_across_creation_registration_and_watch(source, expected):
    from unittest.mock import AsyncMock
    from agent_runtime.resource_manager.orchestrator import ResourceOrchestrator

    client, fake = make_client()
    state = AsyncMock()
    spec = make_pod_spec()
    spec["main_container"]["readiness_probe"]["path"] = source
    rm = ResourceOrchestrator(state, client, deploy_mode="adx")
    pod_id, _ = await rm._deploy_and_register("scope", spec, "1", "token", idle_flag=False)
    assert fake.create_bodies[0]["readinessProbe"]["httpGet"]["path"] == expected
    assert state.register_pod.await_args.kwargs["health_path"] == expected
    # Also cover already registered records with the old path.
    assert await client.probe_pod_health(
        pod_id=pod_id, namespace="default", pod_ip="ingress.adx.test",
        sse_port=8766, health_path=source)
    assert [req.url.path for req in fake.ingress_requests] == [f"/{pod_id}/8766{expected}"] * 2


@pytest.mark.parametrize("allowed", [None, "/other"])
async def test_cwd_requires_exact_opt_in(allowed):
    client, fake = make_client(empty_dir_cwd=allowed)
    spec = make_pod_spec()
    spec["main_container"]["empty_dir_mounts"] = [{"mount_path": "/data", "read_only": False}]
    with pytest.raises(DeployFailed, match="EMPTY_DIR_CWD"):
        await client.deploy(spec)
    assert not fake.api_requests


@pytest.mark.parametrize("escape", ["directory", "key"])
async def test_env_source_projection_must_stay_local(tmp_path, escape):
    base = _write_env_source(tmp_path, "secret", "other", {"TOKEN": "private"})
    source = base.parent / "allowed"
    if escape == "directory":
        source.symlink_to(base)
    else:
        source.mkdir()
        (source / "TOKEN").symlink_to(base / "TOKEN")
    client, fake = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(DeployFailed, match="symlink|escapes"):
        await client.deploy(_env_from_spec([_secret_entry("allowed")]))
    assert not fake.api_requests


async def test_create_error_does_not_log_echoed_env(tmp_path, caplog):
    _write_env_source(tmp_path, "secret", "sample", {"TOKEN": "private-test-value"})
    client, fake = make_client(env_sources_dir=str(tmp_path))
    fake.create_handler = lambda request, body: httpx.Response(
        400, json=_error(400, "INVALID_ARGUMENT", "never", "not_started",
                         message=body["env"]["TOKEN"]))
    with pytest.raises(DeployFailed) as failure:
        await client.deploy(_env_from_spec([_secret_entry("sample")]))
    assert "private-test-value" not in str(failure.value) + caplog.text


async def test_backend_free_text_not_exposed_in_delete_or_pod_info(caplog):
    client, fake = make_client()
    env_id = "default-agentserver-test"
    marker = "private-backend-output"
    fake.delete_handler = lambda *_: httpx.Response(
        200, json={"code": 503, "message": marker})
    with pytest.raises(DeployFailed, match="envelope_code=503") as err:
        await client.delete(env_id, "default")
    fake.environments[env_id] = {
        "id": env_id, "status": "failed",
        "failure": {"reason": marker, "message": marker},
    }
    info = await client.get_pod(env_id, "default")
    assert info.reason == "Failure"
    assert marker not in str(err.value) + repr(info) + caplog.text


# ---------------------------------------------------------------- develop 规范化适配


async def test_develop_default_security_context_is_accepted():
    from agent_runtime.containers import SECCTX_DEFAULT

    spec = make_pod_spec()
    spec["main_container"]["security_context"] = dict(SECCTX_DEFAULT)
    client, fake = make_client()
    info = await client.deploy(spec)
    assert info.newly_created is True
    assert fake.create_bodies[0]["inheritEntrypoint"] is True


# ---------------------------------------------------------------- agent RPC verifier / bearer 防护

_RPC_DIGEST_VALUE = "a" * 64
_RPC_BEARER_SENTINEL = "bearer-token-must-not-reach-agentserver"


def _stock_rpc_spec(tmp_path, *, legacy_bearer: bool = False) -> dict:
    """stock 模板（name=jiuwenswarm-agentserver + jiuwenswarm-agentserver-env）。"""
    _write_env_source(
        tmp_path,
        "configmap",
        "jiuwenswarm-agentserver-env",
        {"AGENT_HTTP_PORT": "8766"},
    )
    spec = make_pod_spec()
    env_from = [
        {
            "prefix": None,
            "config_map_ref": {"name": "jiuwenswarm-agentserver-env", "optional": False},
            "secret_ref": None,
        }
    ]
    if legacy_bearer:
        env_from.append(
            {
                "prefix": None,
                "config_map_ref": None,
                "secret_ref": {"name": "jiuwenswarm-agent-rpc", "optional": False},
            }
        )
    spec["main_container"].update(name="jiuwenswarm-agentserver", env_from=env_from)
    return spec


def _write_verifier_projection(tmp_path) -> None:
    _write_env_source(
        tmp_path,
        "secret",
        "jiuwenswarm-agent-rpc-verifier",
        {"JIUWENSWARM_AGENT_RPC_TOKEN_SHA256": _RPC_DIGEST_VALUE},
    )


def _write_legacy_bearer_projection(tmp_path) -> None:
    # 旧 bearer Secret 即使出现在投影目录也不得被读取/转发。
    _write_env_source(
        tmp_path,
        "secret",
        "jiuwenswarm-agent-rpc",
        {"JIUWENSWARM_AGENT_RPC_TOKEN": _RPC_BEARER_SENTINEL},
    )


@pytest.mark.parametrize("configured", ["jiuwenswarm-agent-rpc-verifier", "jiuwenswarm-agent-rpc"])
@pytest.mark.parametrize("legacy_bearer", [True, False])
async def test_stock_template_uses_verifier_on_route_and_autoscale(
    monkeypatch, tmp_path, caplog, configured, legacy_bearer
):
    from agent_runtime.resource_manager.orchestrator import _stored_spec_json

    monkeypatch.setenv("AGENT_RUNTIME_AGENT_RPC_SECRET", configured)
    _write_verifier_projection(tmp_path)
    _write_legacy_bearer_projection(tmp_path)
    route_spec = _stock_rpc_spec(tmp_path, legacy_bearer=legacy_bearer)

    client, fake = make_client(env_sources_dir=str(tmp_path))
    await client.deploy(route_spec)
    route_body = fake.create_bodies[0]
    env = route_body["env"]
    assert env["JIUWENSWARM_AGENT_RPC_TOKEN_SHA256"] == _RPC_DIGEST_VALUE
    assert env["AGENT_HTTP_PORT"] == "8766"
    assert "JIUWENSWARM_AGENT_RPC_TOKEN" not in env
    assert _RPC_BEARER_SENTINEL not in env.values()

    # autoscale 使用缓存 pod_spec_json（上游 _stored_spec_json 投影）
    stored_json = _stored_spec_json(route_spec)
    stored_spec = json.loads(stored_json)
    stored_refs = [
        entry.get("secret_ref", {}).get("name")
        for entry in stored_spec["main_container"]["env_from"]
        if entry.get("secret_ref")
    ]
    assert stored_refs == ["jiuwenswarm-agent-rpc-verifier"]
    # 投影值不进 Redis（pod_spec_json 只保存 secret 引用名）
    assert _RPC_DIGEST_VALUE not in stored_json
    assert _RPC_BEARER_SENTINEL not in stored_json

    client2, fake2 = make_client(env_sources_dir=str(tmp_path))
    await client2.deploy(stored_spec)
    autoscale_body = fake2.create_bodies[0]
    assert autoscale_body["env"] == route_body["env"]
    assert autoscale_body.get("mounts", []) == route_body.get("mounts", [])
    assert autoscale_body["readinessProbe"] == route_body["readinessProbe"]
    assert autoscale_body["image"] == route_body["image"]
    # 投影值不进入日志（含旧 bearer 哨兵与会话日志）
    assert _RPC_DIGEST_VALUE not in caplog.text
    assert _RPC_BEARER_SENTINEL not in caplog.text


async def test_stock_template_missing_verifier_projection_fails(monkeypatch, tmp_path):
    from agent_runtime.resource_manager.orchestrator import _stored_spec_json

    monkeypatch.setenv("AGENT_RUNTIME_AGENT_RPC_SECRET", "jiuwenswarm-agent-rpc-verifier")
    spec = _stock_rpc_spec(tmp_path, legacy_bearer=True)
    client, fake = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(
        DeployFailed,
        match="env_from source secret/jiuwenswarm-agent-rpc-verifier is missing",
    ):
        await client.deploy(spec)
    assert fake.api_requests == []

    # autoscale 缓存路径同样明确失败
    stored_spec = json.loads(_stored_spec_json(spec))
    client2, fake2 = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(
        DeployFailed,
        match="env_from source secret/jiuwenswarm-agent-rpc-verifier is missing",
    ):
        await client2.deploy(stored_spec)
    assert fake2.api_requests == []

    # 未配置投影目录时同样失败（不静默内联/忽略）
    client3, fake3 = make_client()
    with pytest.raises(DeployFailed, match="AGENT_RUNTIME_ADX_ENV_SOURCES_DIR"):
        await client3.deploy(spec)
    assert fake3.api_requests == []


async def test_ordinary_templates_unaffected_by_agent_rpc_config(monkeypatch, tmp_path):
    # 显式配置 verifier 但不属于 stock 模板（无 env_from）→ 不需要 verifier 投影
    monkeypatch.setenv("AGENT_RUNTIME_AGENT_RPC_SECRET", "jiuwenswarm-agent-rpc-verifier")
    client, fake = make_client(env_sources_dir=str(tmp_path))
    await client.deploy(make_pod_spec())
    env = fake.create_bodies[0]["env"]
    assert env == {
        "AGENT_HTTP_ENABLED": "true",
        "AGENT_HTTP_PORT": "8766",
        "LOG_LEVEL": "info",
    }

    # stock 形态但未启用 RPC（仅 configmap env_from、无 verifier 配置）同样兼容
    monkeypatch.delenv("AGENT_RUNTIME_AGENT_RPC_SECRET", raising=False)
    spec = _stock_rpc_spec(tmp_path, legacy_bearer=False)
    client2, fake2 = make_client(env_sources_dir=str(tmp_path))
    await client2.deploy(spec)
    env2 = fake2.create_bodies[0]["env"]
    assert env2["AGENT_HTTP_PORT"] == "8766"
    assert "JIUWENSWARM_AGENT_RPC_TOKEN_SHA256" not in env2
    assert "JIUWENSWARM_AGENT_RPC_TOKEN" not in env2


@pytest.mark.parametrize("mode", ["stock-legacy-bearer", "non-stock-bearer"])
async def test_adx_rejects_legacy_bearer_secret(monkeypatch, tmp_path, mode):
    monkeypatch.delenv("AGENT_RUNTIME_AGENT_RPC_SECRET", raising=False)
    if mode == "stock-legacy-bearer":
        spec = _stock_rpc_spec(tmp_path, legacy_bearer=True)
    else:
        _write_env_source(
            tmp_path,
            "configmap",
            "jiuwenswarm-agentserver-env",
            {"AGENT_HTTP_PORT": "8766"},
        )
        spec = make_pod_spec(
            main_container=make_main(
                env_from=[
                    {
                        "prefix": None,
                        "config_map_ref": None,
                        "secret_ref": {"name": "jiuwenswarm-agent-rpc", "optional": False},
                    }
                ]
            )
        )
    _write_legacy_bearer_projection(tmp_path)
    client, fake = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(DeployFailed, match="Gateway bearer token"):
        await client.deploy(spec)
    assert fake.api_requests == []


async def test_adx_rejects_bearer_token_env_before_network(tmp_path, caplog):
    # 模板显式 env 携带旧 bearer 变量
    spec = make_pod_spec()
    spec["main_container"]["env"]["JIUWENSWARM_AGENT_RPC_TOKEN"] = _RPC_BEARER_SENTINEL
    client, fake = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(DeployFailed, match="JIUWENSWARM_AGENT_RPC_TOKEN") as ei:
        await client.deploy(spec)
    assert _RPC_BEARER_SENTINEL not in str(ei.value)
    assert _RPC_BEARER_SENTINEL not in caplog.text
    assert fake.api_requests == []

    # 投影来源（ConfigMap）携带旧 bearer 变量：解析后、网络前拒绝
    _write_env_source(
        tmp_path,
        "configmap",
        "legacy-token-env",
        {"JIUWENSWARM_AGENT_RPC_TOKEN": _RPC_BEARER_SENTINEL},
    )
    spec2 = make_pod_spec(
        main_container=make_main(
            env_from=[
                {
                    "prefix": None,
                    "config_map_ref": {"name": "legacy-token-env", "optional": False},
                    "secret_ref": None,
                }
            ]
        )
    )
    client2, fake2 = make_client(env_sources_dir=str(tmp_path))
    with pytest.raises(DeployFailed, match="JIUWENSWARM_AGENT_RPC_TOKEN") as ei2:
        await client2.deploy(spec2)
    assert _RPC_BEARER_SENTINEL not in str(ei2.value)
    assert _RPC_BEARER_SENTINEL not in caplog.text
    assert fake2.api_requests == []


@pytest.mark.parametrize("response", [
    httpx.Response(307, headers={"location": "/login"}),
    httpx.Response(200, text="not ADX"),
    httpx.Response(200, json={"code": 200}),
    httpx.Response(200, json={"code": 200, "data": None, "error": {}}),
    httpx.Response(404, text="route not found"),
    httpx.Response(404, json={"error": {"code": "NOT_FOUND"}}),
    httpx.Response(404, json={"error": {"code": "NOT_FOUND", "environmentId": "different"}}),
    httpx.Response(202),
    httpx.Response(204),
])
async def test_sweeper_retains_unconfirmed_delete_until_retry(response):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from agent_runtime.resource_manager.sweeper import ResourceSweeper

    client, fake = make_client()
    pod = "default-agentserver-test"
    fake.delete_handler = lambda *_: response
    state = AsyncMock()
    state.pod_info.return_value = {"namespace": "default"}
    sweep = SimpleNamespace(state=state, k8s=client, sm=AsyncMock())
    await ResourceSweeper._purge_and_notify(sweep, pod)
    state.purge.assert_not_awaited()
    sweep.sm.notify_pod_dead.assert_not_awaited()
    fake.delete_handler = None
    await ResourceSweeper._purge_and_notify(sweep, pod)
    assert fake.delete_paths == [pod, pod]
    state.purge.assert_awaited_once_with(pod)
    sweep.sm.notify_pod_dead.assert_awaited_once_with(pod)


@pytest.mark.parametrize("case", ["missing", "malformed", "short", "override", "configmap"])
async def test_rpc_digest_must_come_from_configured_projection(tmp_path, monkeypatch, caplog, case):
    from agent_runtime.resource_manager.orchestrator import _stored_spec_json

    secret = "jiuwenswarm-agent-rpc-verifier"
    monkeypatch.setenv("AGENT_RUNTIME_AGENT_RPC_SECRET", secret)
    key = "JIUWENSWARM_AGENT_RPC_TOKEN_SHA256"
    spec = _stock_rpc_spec(tmp_path)
    digest = {"short": "a" * 63, "malformed": "z" * 64}.get(case, _RPC_DIGEST_VALUE)
    _write_env_source(tmp_path, "secret", secret, {"OTHER" if case == "missing" else key: digest})
    if case == "override":
        spec["main_container"]["env"][key] = "b" * 64
    if case == "configmap":
        (tmp_path / "configmap" / "jiuwenswarm-agentserver-env" / key).write_text("b" * 64)
    client, fake = make_client(env_sources_dir=str(tmp_path))
    for source in (spec, json.loads(_stored_spec_json(spec))):
        with pytest.raises(DeployFailed, match="RPC verifier") as error:
            await client.deploy(source)
        assert digest not in str(error.value) + caplog.text
        assert "b" * 64 not in str(error.value) + caplog.text
    assert not fake.api_requests


@pytest.mark.parametrize("cancel", [False, True])
async def test_multi_volume_ensure_shares_deadline_and_propagates_cancel(cancel):
    import asyncio

    fake = FakeAdx()
    second = asyncio.Event()
    timeouts = []

    async def handle(req):
        timeouts.append(req.extensions["timeout"]["read"])
        if len(timeouts) == 1:
            await asyncio.sleep(0.01)
            return fake.handle(req)
        second.set()
        await asyncio.sleep(2)
        return fake.handle(req)

    keys = ("one", "two", "three")
    client, _ = make_client(
        fake, transport=httpx.MockTransport(handle),
        volume_map={k: AdxVolumeMapping(k, k, "sfs", "tmp/" + k) for k in keys},
    )
    spec = make_pod_spec(ready_timeout=1)
    spec["main_container"]["pvc_mounts"] = [
        dict(claim_name=k, mount_path="/" + k, read_only=False) for k in keys
    ]
    from unittest.mock import AsyncMock

    from agent_runtime.resource_manager.orchestrator import ResourceOrchestrator

    state = AsyncMock()
    rm = ResourceOrchestrator(state, client, deploy_mode="adx")
    task = asyncio.create_task(rm._deploy_and_register("scope", spec, "v1", "token", idle_flag=False))
    if cancel:
        await asyncio.wait_for(second.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        with pytest.raises(DeployFailed, match="volume ensure exceeded"):
            await task
    state.clear_deploy_token.assert_awaited_once_with("scope", "token")
    state.register_pod.assert_not_awaited()
    assert len(timeouts) == 2
    assert 0 < timeouts[1] < timeouts[0] <= 0.8
    assert not fake.create_bodies
