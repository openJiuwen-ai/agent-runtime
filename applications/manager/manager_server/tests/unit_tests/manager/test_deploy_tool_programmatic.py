# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved
"""部署工具程序化调用契约测试：隔离目录 + --render-only + JSON 进度行可解析（离线）。

验证 deploy/jiuwenswarm-ee 的 DEPLOY_ENV_FILE / DEPLOY_CONF_DIR / DEPLOY_TMP_DIR /
DEPLOY_JSON_PROGRESS 环境变量覆盖（manager-server 部署模块依赖的调用契约）。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path

import pytest
import yaml

from manager_server.core.deployment.toolkit import resolve_tool_dir

pytestmark = pytest.mark.asyncio

# 与 var_handler.sh 校验对齐的最小可渲染 env（full 模式产品面）
_MIN_ENV_CUSTOM = """\
MARIADB_IMAGE="mariadb:11.8"
MYSQL_IMAGE="mysql:8.0"
POSTGRESQL_IMAGE="postgres:16"
REDIS_IMAGE="redis:7-alpine"
MINIO_IMAGE="quay.io/minio/minio:latest"
AGENTSERVER_IMAGE="example/jiuwenswarm-core:1.0"
GATEWAY_IMAGE="example/jiuwenswarm-core:1.0"
JIUWENBOX_IMAGE="example/jiuwenswarm-sandbox:1.0"
WEB_IMAGE="example/jiuwenswarm-web:1.0"
WEB_SERVER_IMAGE="example/jiuwenswarm-web-server:1.0"
IDENTITY_IMAGE="example/jiuwenswarm-identity:1.0"
MANAGER_SERVER_IMAGE="example/jiuwenswarm-manager-server:1.0"
MANAGER_WEB_IMAGE="example/jiuwenswarm-manager-web:1.0"
AGENT_RUNTIME_IMAGE="example/jiuwenswarm-agent-runtime:1.0"
AGENT_RUNTIME_DEPLOY_MODE="full"
CLUSTER_TYPE=k8s
"""


def _tool_available() -> bool:
    tool_dir = resolve_tool_dir()
    return (tool_dir / "deploy.sh").is_file() and shutil.which("yq") is not None


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not _tool_available(), reason="部署工具树或 yq 不可用"),
]


async def _run_render_only(tmp_path: Path, namespace: str) -> tuple[int, str, Path, Path]:
    work = tmp_path / "work"
    conf_dir, tmp_dir = work / "conf", work / "tmp"
    conf_dir.mkdir(parents=True)
    tmp_dir.mkdir()
    env_file = work / ".env.custom"
    env_file.write_text(_MIN_ENV_CUSTOM, encoding="utf-8")

    sub_env = dict(os.environ)
    sub_env.update(
        {
            "DEPLOY_ENV_FILE": str(env_file),
            "DEPLOY_CONF_DIR": str(conf_dir),
            "DEPLOY_TMP_DIR": str(tmp_dir),
            "DEPLOY_JSON_PROGRESS": "1",
        }
    )
    proc = await asyncio.create_subprocess_exec(
        "bash", "deploy.sh", "-n", namespace, "up", "--render-only",
        cwd=str(resolve_tool_dir()),
        env=sub_env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
    return proc.returncode or 0, stdout.decode("utf-8", errors="replace"), conf_dir, work


async def test_render_only_isolated_dirs_and_json_progress(tmp_path: Path):
    code, output, conf_dir, work = await _run_render_only(tmp_path, "ut-render")
    assert code == 0, output
    gateway_env = yaml.safe_load((conf_dir / "gateway-env.configmap.yaml").read_text())["data"]
    assert "TEAM_SKILLS_HUB_AUTH_MODE" not in gateway_env
    assert gateway_env["GATEWAY_IDENTITY_CENTER_URL"] == "http://jiuwenswarm-identity:8770"
    assert not (conf_dir / "agent-memory.yaml").exists()
    assert "JIUWEN_MEMORY_" not in (conf_dir / "agentserver-env.configmap.yaml").read_text(encoding="utf-8")

    # JSON 进度行全部可解析，且含阶段与终态事件
    events = []
    for line in output.splitlines():
        if line.startswith("@@DEPLOY_JSON@@"):
            events.append(json.loads(line[len("@@DEPLOY_JSON@@") :]))
    assert events, "未输出结构化进度行"
    kinds = {e.get("event") for e in events}
    assert "phase" in kinds and "summary" in kinds
    assert any(e.get("status") == "success" for e in events if e.get("event") == "summary")

    # 产物落每任务隔离目录；up 只渲染产品面（用户面 web/web-server 随 manager 组渲染）
    for manifest in ("redis.yaml", "runtime.yaml", "gateway.yaml"):
        assert (conf_dir / manifest).is_file(), f"缺渲染产物 {manifest}"
    assert not (conf_dir / "web-server.yaml").exists()
    assert not (conf_dir / "web.yaml").exists()
    # env 隔离：工具树自身 conf/ 不被创建/污染
    assert not (resolve_tool_dir() / "conf" / "gateway.yaml").exists()
    # 工作目录无 .env.custom 泄漏到工具树
    assert work.joinpath(".env.custom").is_file()


_PUBLISH_ENV = (
    "TEAM_SKILLS_HUB_AUTH_MODE=keycloak\n"
    "TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF=skill-publish\n"
    "TEAM_SKILLS_HUB_BASE_URL=https://hub.example.test\n"
)
_HTTP_OPT_IN = "GATEWAY_IDENTITY_CENTER_ALLOW_INSECURE_HTTP"


def _workload_containers(path: Path) -> list[dict]:
    docs = yaml.safe_load_all(path.read_text(encoding="utf-8"))
    obj = next(doc for doc in docs if doc["kind"] in {"Deployment", "StatefulSet"})
    return obj["spec"]["template"]["spec"]["containers"]


@pytest.mark.parametrize("platform", ["openshift", "k8s"])
@pytest.mark.parametrize("mode", ["full", "routing", "off"])
async def test_keycloak_publish_reaches_both_consumers(tmp_path: Path, platform: str, mode: str):
    env = _MIN_ENV_CUSTOM.replace("CLUSTER_TYPE=k8s", f"CLUSTER_TYPE={platform}")
    env = env.replace('AGENT_RUNTIME_DEPLOY_MODE="full"', f"AGENT_RUNTIME_DEPLOY_MODE={mode}")
    env += _PUBLISH_ENV + "CLUSTER_API_SERVER=https://cluster.example.test:6443\n"
    env += f"{_HTTP_OPT_IN}=true\nJIUWENSWARM_GATEWAY_INTERNAL_TOKEN=synthetic-render-marker\n"
    args = ["-n", "ut-publish", "up", "--render-only"]
    code, output = _run_render_only_sync(env, args, tmp_path)
    assert code == 0, output
    conf = tmp_path / "conf"
    assert "synthetic-render-marker" not in output
    for path in conf.iterdir():
        if path.is_file():
            assert b"synthetic-render-marker" not in path.read_bytes()
    secret = {"secretRef": {"name": "skill-publish"}}
    gateway_config = yaml.safe_load((conf / "gateway-env.configmap.yaml").read_text())
    agent_config = yaml.safe_load((conf / "agentserver-env.configmap.yaml").read_text())
    for config in (gateway_config, agent_config):
        data = config["data"]
        assert data["TEAM_SKILLS_HUB_BASE_URL"] == "https://hub.example.test"
        assert data["TEAM_SKILLS_HUB_AUTH_MODE"] == "keycloak"
        assert "JIUWENSWARM_GATEWAY_INTERNAL_TOKEN" not in data
    assert gateway_config["data"]["GATEWAY_IDENTITY_CENTER_URL"] == "http://jiuwenswarm-identity:8770"
    assert gateway_config["data"][_HTTP_OPT_IN] == "true"
    assert _HTTP_OPT_IN not in agent_config["data"]

    gateway = next(c for c in _workload_containers(conf / "gateway.yaml") if c["name"] == "gateway")
    assert {"configMapRef": {"name": gateway_config["metadata"]["name"]}} in gateway["envFrom"]
    assert gateway["envFrom"].count(secret) == 1
    agents = []
    if mode != "full":
        containers = _workload_containers(conf / "agentserver.yaml")
        agents.append(next(c for c in containers if c["name"] == "jiuwenswarm-agentserver"))
    if mode != "off":
        for container in _workload_containers(conf / "runtime.yaml"):
            assert secret not in container.get("envFrom", [])
        imported = json.loads((conf / "agentserver.json").read_text())["rawdata"]["containers"]
        agents.append(next(c for c in imported if c["container_id"] == "c-agentserver"))
    agent_ref = {"configMapRef": {"name": agent_config["metadata"]["name"]}}
    for agent in agents:
        assert agent_ref in agent["envFrom"]
        assert agent["envFrom"].count(secret) == 1


async def test_publish_from_manager_repeated_render(tmp_path: Path, monkeypatch):
    from manager_server.core.deployment import env_builder

    monkeypatch.setenv("MANAGER_PLANE_NS", "management")
    defaults = env_builder.parse_env_custom_text(_MIN_ENV_CUSTOM)
    overrides = env_builder.parse_env_custom_text(_PUBLISH_ENV + f"{_HTTP_OPT_IN}=1\n")
    merged = env_builder.merge_env(defaults, overrides)
    env = env_builder.build_env_custom(merged, namespace="ut-publish")
    conf = tmp_path / "conf"
    for _ in range(2):
        code, output = _run_render_only_sync(env, ["up", "--render-only"], tmp_path)
        assert code == 0, output
        data = yaml.safe_load((conf / "gateway-env.configmap.yaml").read_text())["data"]
        assert data["GATEWAY_IDENTITY_CENTER_URL"] == "http://jiuwenswarm-identity.management:8770"
        assert data[_HTTP_OPT_IN] == "true"
        assert data["TEAM_SKILLS_HUB_AUTH_MODE"] == "keycloak"
        for file in ("gateway.yaml", "agentserver.json"):
            assert (conf / file).read_text().count("skill-publish") == 1

    merged["TEAM_SKILLS_HUB_AUTH_MODE"] = "gitcode"
    env = env_builder.build_env_custom(merged, namespace="ut-publish")
    code, output = _run_render_only_sync(env, ["up", "--render-only"], tmp_path)
    assert code == 0, output
    data = yaml.safe_load((conf / "gateway-env.configmap.yaml").read_text())["data"]
    assert data["TEAM_SKILLS_HUB_AUTH_MODE"] == "gitcode"
    assert _HTTP_OPT_IN not in data
    for file in ("gateway.yaml", "agentserver.json"):
        assert "skill-publish" not in (conf / file).read_text()


@pytest.mark.parametrize("url", ["https://identity.example.test/sso", "http://[::1]:8770"])
async def test_publish_identity_without_http_exception(tmp_path: Path, url: str):
    env = _MIN_ENV_CUSTOM + _PUBLISH_ENV + f"GATEWAY_IDENTITY_CENTER_URL={url}\n"
    code, output = _run_render_only_sync(env, ["-n", "ut-gw", "up", "gateway", "--render-only"], tmp_path)
    assert code == 0, output
    data = yaml.safe_load((tmp_path / "conf/gateway-env.configmap.yaml").read_text())["data"]
    assert data["GATEWAY_IDENTITY_CENTER_URL"] == url
    assert _HTTP_OPT_IN not in data


@pytest.mark.parametrize("extra, expected", [
    ("", _HTTP_OPT_IN),
    (f"{_HTTP_OPT_IN}=false", _HTTP_OPT_IN),
    (f"{_HTTP_OPT_IN}=invalid", _HTTP_OPT_IN),
    ("TEAM_SKILLS_HUB_AUTH_MODE=invalid", "TEAM_SKILLS_HUB_AUTH_MODE"),
    ("TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF=", "TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF"),
    ("TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF=bad/name", "TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF"),
    ("TEAM_SKILLS_HUB_BASE_URL=https://swarmskills.openjiuwen.com", "TEAM_SKILLS_HUB_BASE_URL"),
    ("TEAM_SKILLS_HUB_BASE_URL=http://hub.example.test", "TEAM_SKILLS_HUB_BASE_URL"),
    ("GATEWAY_IDENTITY_CENTER_URL=https://user@host", "GATEWAY_IDENTITY_CENTER_URL"),
])
async def test_invalid_publish_config_fails_before_render(tmp_path: Path, extra: str, expected: str):
    env = _MIN_ENV_CUSTOM + _PUBLISH_ENV + extra + "\n"
    code, output = _run_render_only_sync(env, ["-n", "ut-invalid", "up", "--render-only"], tmp_path)
    assert code != 0
    assert expected in output
    assert not (tmp_path / "conf/gateway.yaml").exists()


@pytest.mark.parametrize("data,valid", [
    ({"JIUWENSWARM_GATEWAY_INTERNAL_TOKEN": "dGVzdA=="}, True),
    ({"JIUWENSWARM_GATEWAY_INTERNAL_TOKEN": ""}, False),
    ({"JIUWENSWARM_GATEWAY_INTERNAL_TOKEN": "dGVzdA==", "EXTRA": "YQ=="}, False),
    ({"UNRELATED": "dGVzdA=="}, False),
])
async def test_keycloak_publish_secret_preflight(tmp_path: Path, data: dict, valid: bool):
    import subprocess

    source = tmp_path / "input.json"
    source.write_text(json.dumps({"data": data}))
    script = """
        source ./common.sh
        source ./deploy_handler.sh
        declare -A DEPLOY_VARS=([TEAM_SKILLS_HUB_AUTH_MODE]=keycloak [TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF]=test-publish)
        KCTL_NS=test
        kctl_tmpdir() { echo "$TEST_DIR"; }
        kctl_kind_path() { echo "/api/v1/namespaces/test/secrets"; }
        kctl_http() { cp "$TEST_DIR/input.json" "$3" && printf 200; }
        jq() { exit 127; }
        check_skill_publish_secret
    """
    check = subprocess.run(
        ["bash", "-c", script], cwd=resolve_tool_dir(), env={**os.environ, "TEST_DIR": str(tmp_path)},
        capture_output=True, text=True, timeout=10,
    )
    assert (check.returncode == 0) == valid
    assert "dGVzdA==" not in check.stdout + check.stderr
    assert not list(tmp_path.glob("publish-secret.*"))


async def test_render_only_two_namespaces_parallel(tmp_path: Path):
    async def one(ns: str) -> tuple[int, str, Path]:
        return await _run_render_only(tmp_path / ns, ns)

    (c1, o1, conf1, _), (c2, o2, conf2, _) = await asyncio.gather(one("ut-para-a"), one("ut-para-b"))
    assert c1 == 0, o1
    assert c2 == 0, o2
    ns1 = _first_namespace(conf1 / "gateway.yaml")
    ns2 = _first_namespace(conf2 / "gateway.yaml")
    assert ns1 == "ut-para-a" and ns2 == "ut-para-b"


def _first_namespace(manifest: Path) -> str:
    import subprocess

    out = subprocess.run(
        ["yq", ".metadata.namespace", str(manifest)],
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip().splitlines()[0]


async def test_manager_render_injects_env_snapshot(tmp_path: Path):
    """manager up 渲染时把 .env.custom 非敏感键注入 MANAGER_DEPLOY_ENV_JSON（敏感键剔除）。"""
    import subprocess

    tool_dir = resolve_tool_dir()
    work = tmp_path / "work"
    (work / "conf").mkdir(parents=True)
    env_file = work / ".env.custom"
    env_file.write_text(
        _MIN_ENV_CUSTOM
        + 'MARIADB_ROOT_PASSWORD="Root@123456"\n'
        + 'DB_TYPE="mysql"\n'
        + _PUBLISH_ENV
        + f"{_HTTP_OPT_IN}=true\n"
        + "JIUWENSWARM_GATEWAY_INTERNAL_TOKEN=synthetic-render-marker\n"
        + 'MODE=product\n',
        encoding="utf-8",
    )
    sub_env = dict(os.environ)
    sub_env.update(
        {
            "DEPLOY_ENV_FILE": str(env_file),
            "DEPLOY_CONF_DIR": str(work / "conf"),
            "DEPLOY_TMP_DIR": str(work / "tmp"),
        }
    )
    (work / "tmp").mkdir()
    proc = await asyncio.create_subprocess_exec(
        "bash", "deploy.sh", "-n", "ut-snap", "manager", "up", "--render-only",
        cwd=str(tool_dir), env=sub_env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
    assert proc.returncode == 0, stdout.decode()

    manifest = work / "conf" / "manager-server.yaml"
    assert manifest.is_file()
    value = subprocess.run(
        [
            "yq",
            ".spec.template.spec.containers[0].env[]"
            " | select(.name == \"MANAGER_DEPLOY_ENV_JSON\") | .value",
            str(manifest),
        ],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    snapshot = json.loads(value)
    assert snapshot["GATEWAY_IMAGE"].endswith(":1.0")
    assert snapshot["DB_TYPE"] == "mysql"
    assert snapshot["TEAM_SKILLS_HUB_PUBLISH_CREDENTIAL_REF"] == "skill-publish"
    assert snapshot[_HTTP_OPT_IN] == "true"
    assert "synthetic-render-marker" not in stdout.decode() + manifest.read_text()
    assert "MARIADB_ROOT_PASSWORD" not in snapshot   # 敏感键剔除
    assert "MODE" not in snapshot                     # 工具内部/强制键剔除（管理面恒 product）
    assert "CLUSTER_TYPE" not in snapshot             # 工具内部键剔除


async def test_numeric_namespace_renders_quoted(tmp_path: Path):
    """纯数字命名空间合法（K8s DNS label），模板必须引号包裹防 YAML 解析成整数
    （线上实测回归：ns=111 渲染出 namespace: 111 → kubectl unmarshal number 失败）。"""
    import subprocess

    code, output, conf_dir, _ = await _run_render_only(tmp_path, "111")
    assert code == 0, output
    for manifest in ("gateway.yaml", "redis.yaml", "runtime.yaml"):
        ns = subprocess.run(
            ["yq", ".metadata.namespace | type", str(conf_dir / manifest)],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        types = [line for line in ns.splitlines() if line and line != "---"]
        assert types and all(t == "!!str" for t in types), (
            f"{manifest} 命名空间应为字符串: {types}"
        )
    cm = subprocess.run(
        ["yq", ".data.NAMESPACE | type", str(conf_dir / "gateway-env.configmap.yaml")],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert cm == "!!str", f"ConfigMap NAMESPACE 应为字符串: {cm}"


def _run_render_only_sync(env_custom: str, args: list[str], work: Path) -> tuple[int, str]:
    import subprocess

    (work / "conf").mkdir(parents=True, exist_ok=True)
    (work / "tmp").mkdir(exist_ok=True)
    env_file = work / ".env.custom"
    env_file.write_text(env_custom, encoding="utf-8")
    sub_env = dict(os.environ)
    sub_env.update(
        {
            "DEPLOY_ENV_FILE": str(env_file),
            "DEPLOY_CONF_DIR": str(work / "conf"),
            "DEPLOY_TMP_DIR": str(work / "tmp"),
        }
    )
    proc = subprocess.run(
        ["bash", "deploy.sh", *args],
        cwd=str(resolve_tool_dir()),
        env=sub_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc.returncode, proc.stdout + proc.stderr


async def _offline_deploy(
    work: Path, *args: str, memory: bool = False, policy_status: int = 200,
    workload: str = "StatefulSet", other_status: int = 404, openshift: bool = False,
    vector_index: str = "unknown", replicas: int = 1,
) -> tuple[int, str]:
    """Run the CLI with real templates and capture deployment targets or deletes offline."""
    env_file = work / ".env.custom"
    defaults = _MIN_ENV_CUSTOM
    if openshift:
        ocp_env = "CLUSTER_TYPE=openshift\nCLUSTER_API_SERVER=https://api.ocp.example:6443"
        defaults = defaults.replace("CLUSTER_TYPE=k8s", ocp_env)
    env_file.write_text(
        defaults + f'AGENT_MEMORY_WORKLOAD="{workload}"\nAGENT_MEMORY_VECTOR_INDEX="{vector_index}"\n'
        + f'AGENT_MEMORY_REPLICAS={replicas}\n'
        + ('AGENT_MEMORY_IMAGE="example/agent-memory:ee"\n' if memory else ""),
        encoding="utf-8",
    )
    script = """
        set -uo pipefail
        source ./deploy.sh
        CONF_DIR="$DEPLOY_TMP_DIR/conf"
        check_dependency() { :; }
        kctl_ensure_namespace() { :; }
        resolve_storage_class_vars() { :; }
        kctl_http() {
            if [ "${DEPLOY_VARS[CLUSTER_TYPE]}" = openshift ]; then
                local resource="$DEPLOY_TMP_DIR/live/${2##*/ns-a/}"
                case "$2" in
                    */jiuwenswarm-agent-memory|*/jiuwenswarm-agent-runtime|*/jiuwenswarm-agent-runtime-pods|*/jiuwenswarm-manager-server)
                        if [ -f "$resource" ]; then cp "$resource" "$3"; echo 200; else echo 404; fi
                        return;;
                esac
            fi
            case "$2" in
                /apis/apps/v1/namespaces/ns-a/"$OTHER_RESOURCE"/jiuwenswarm-agent-memory) echo "$OTHER_STATUS";;
                /apis/networking.k8s.io/v1/namespaces/ns-a/networkpolicies/jiuwenswarm-agent-memory) echo "$POLICY_STATUS";;
                *) echo 200;;
            esac
        }
        deploy_component() { echo "APPLY $1"; }
        maybe_import_runtime_defaults() { :; }
        has_alive_dependents() { return 1; }
        component_teardown() { :; }
        wait_deleted() { :; }
        gc_orphan_shared_deps() { :; }
        kctl_delete_pods_by_label() { :; }
        kctl_delete_resource() {
            kctl_resource_fields "$1"
            echo "DELETE $KCTL_RES_NS/$KCTL_KIND/$KCTL_NAME"
        }
        main "$@"
    """
    env = dict(
        os.environ, DEPLOY_ENV_FILE=str(env_file), DEPLOY_TMP_DIR=str(work), KUBECONFIG=os.devnull,
        POLICY_STATUS=str(policy_status),
        OTHER_RESOURCE="deployments" if workload == "StatefulSet" else "statefulsets",
        OTHER_STATUS=str(other_status),
        TOKEN="offline",
    )
    env.pop("DEPLOY_CONF_DIR", None)
    proc = await asyncio.create_subprocess_exec(
        "bash", "-c", script, "deploy.sh", *args, cwd=str(resolve_tool_dir()),
        env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=120)
    return proc.returncode or 0, out.decode("utf-8", errors="replace")


@pytest.mark.parametrize(("policy_status", "expected"), [(404, ["agent-memory", "runtime"]), (200, ["runtime"])])
async def test_runtime_reuses_memory_with_ingress_policy(tmp_path: Path, policy_status: int, expected: list[str]):
    """A missing ingress policy requires Agent Memory before Runtime, even if its Service still exists."""
    code, output = await _offline_deploy(
        tmp_path, "up", "runtime", "-n", "ns-a", memory=True, policy_status=policy_status,
    )
    assert code == 0, output
    assert [line for line in output.splitlines() if line.startswith("APPLY ")] == [f"APPLY {name}" for name in expected]
    conf = tmp_path / "conf"
    assert (conf / "agent-memory.yaml").exists() == (policy_status == 404)
    assert "agent-memory-keys" not in (conf / "runtime.yaml").read_text(encoding="utf-8")


async def test_agentserver_renders_memory_offline(tmp_path: Path):
    env = _MIN_ENV_CUSTOM.replace('AGENT_RUNTIME_DEPLOY_MODE="full"', 'AGENT_RUNTIME_DEPLOY_MODE="routing"')
    env += 'AGENT_MEMORY_IMAGE="example/agent-memory:ee"\n'
    code, output = await asyncio.to_thread(_run_render_only_sync, env, ["up", "agentserver", "--render-only"], tmp_path)
    assert code == 0, output
    memory = (tmp_path / "conf" / "agent-memory.yaml").read_text(encoding="utf-8")
    _, _, workload, claim = yaml.safe_load_all(memory)
    assert claim["kind"] == "PersistentVolumeClaim" and claim["metadata"]["name"] == "agent-memory"
    volumes = workload["spec"]["template"]["spec"]["volumes"]
    assert volumes[0]["persistentVolumeClaim"]["claimName"] == "agent-memory"
    assert volumes[1]["hostPath"]["path"] == "/tmp/agent-memory-config.yml"
    container = workload["spec"]["template"]["spec"]["containers"][0]
    probe = {"httpGet": {"path": "/healthz", "port": "http"}}
    assert container["startupProbe"] == {**probe, "periodSeconds": 5, "failureThreshold": 36}
    assert container["livenessProbe"] == {**probe, "periodSeconds": 20, "timeoutSeconds": 5}
    manifest = (tmp_path / "conf" / "agentserver.yaml").read_text(encoding="utf-8")
    assert "agent-memory-keys" not in manifest
    assert "jiuwenswarm-memory-gateway" in manifest


@pytest.mark.parametrize(("workload", "status"), [("Deployment", 200), ("StatefulSet", 200), ("Deployment", 403)])
async def test_memory_kind_conflict_preserves_installed_manifest(tmp_path, workload, status):
    installed = "StatefulSet" if workload == "Deployment" else "Deployment"
    manifest = tmp_path / "conf" / "agent-memory.yaml"
    manifest.parent.mkdir()
    original = f"kind: {installed}\nmetadata: {{namespace: ns-a, name: jiuwenswarm-agent-memory}}\n"
    manifest.write_text(original, encoding="utf-8")
    code, output = await _offline_deploy(tmp_path, "up", "agent-memory", "-n", "ns-a", memory=True,
                                         workload=workload, other_status=status)
    assert code != 0 and "APPLY " not in output, output
    assert ("down agent-memory" if status == 200 else "HTTP 403") in output
    assert manifest.read_text(encoding="utf-8") == original
    code, output = await _offline_deploy(tmp_path, "up", "agent-memory", "-n", "ns-a", memory=True,
                                         workload=workload, other_status=404)
    assert code == 0 and "APPLY agent-memory" in output, output
    assert f"kind: {workload}" in manifest.read_text(encoding="utf-8")


async def test_openshift_memory_upgrade_requires_managed_resources_before_render(tmp_path):
    args = ("up", "runtime", "-n", "ns-a")
    code, output = await _offline_deploy(tmp_path, *args, memory=True, openshift=True)
    assert code == 0 and "APPLY agent-memory" in output, output
    conf = tmp_path / "conf"
    paths = {"Deployment": "deployments", "StatefulSet": "statefulsets", "Service": "services",
             "NetworkPolicy": "networkpolicies", "Role": "roles"}
    for manifest in ("agent-memory.yaml", "runtime.yaml"):
        for doc in yaml.safe_load_all((conf / manifest).read_text(encoding="utf-8")):
            if not doc or doc["kind"] not in paths:
                continue
            path = tmp_path / "live" / paths[doc["kind"]] / doc["metadata"]["name"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(doc), encoding="utf-8")
    code, output = await _offline_deploy(tmp_path, *args, memory=True, openshift=True)
    assert code == 0 and "APPLY runtime" in output and "APPLY agent-memory" not in output, output
    saved = conf / "agent-memory.yaml"
    saved.write_text("installed", encoding="utf-8")
    code, output = await _offline_deploy(tmp_path, "up", "agent-memory", "-n", "ns-a", memory=True,
                                         openshift=True, replicas=2)
    assert code != 0 and "per-replica claims" in output and "APPLY " not in output, output
    assert saved.read_text(encoding="utf-8") == "installed"
    for resource in ("statefulsets/jiuwenswarm-agent-memory", "networkpolicies/jiuwenswarm-agent-memory",
                     "deployments/jiuwenswarm-agent-runtime", "roles/jiuwenswarm-agent-runtime-pods"):
        path = tmp_path / "live" / resource
        original = path.read_text(encoding="utf-8")
        doc = json.loads(original)
        if doc["kind"] == "Role":
            doc["rules"][-1]["verbs"] = ["get"]
        elif doc["kind"] == "NetworkPolicy":
            doc["spec"]["ingress"].pop()
        else:
            doc["spec"]["template"]["spec"]["containers"][0]["envFrom"].pop()
        path.write_text(json.dumps(doc), encoding="utf-8")
        code, output = await _offline_deploy(tmp_path, *args, memory=True, openshift=True)
        assert code != 0 and "APPLY " not in output, output
        assert "OpenShift" in output and "recreate" in output and doc["metadata"]["name"] in output
        assert saved.read_text(encoding="utf-8") == "installed"
        path.write_text(original, encoding="utf-8")


async def test_openshift_memory_reuse_checks_vector_index_before_render(tmp_path):
    args = (tmp_path, "up", "agent-memory", "-n", "ns-a")
    options = {"memory": True, "openshift": True, "workload": "Deployment"}
    code, output = await _offline_deploy(*args, **options)
    assert code == 0, output
    manifest = tmp_path / "conf" / "agent-memory.yaml"
    saved = manifest.read_text(encoding="utf-8")
    workload = next(doc for doc in yaml.safe_load_all(saved) if doc and doc["kind"] == "Deployment")
    live = tmp_path / "live" / "deployments" / "jiuwenswarm-agent-memory"
    live.parent.mkdir(parents=True)
    live.write_text(json.dumps(workload), encoding="utf-8")
    code, output = await _offline_deploy(*args, **options, vector_index="false")
    assert code != 0 and "APPLY " not in output, output
    assert "AGENT_MEMORY_VECTOR_INDEX=false" in output and "recreate" in output
    assert manifest.read_text(encoding="utf-8") == saved
    env = workload["spec"]["template"]["spec"]["containers"][0]["env"]
    marker = next(item for item in env if item["name"] == "AGENT_MEMORY_VECTOR_INDEX")
    assert marker["value"] == "unknown"
    marker["value"] = "false"
    live.write_text(json.dumps(workload), encoding="utf-8")
    code, output = await _offline_deploy(*args, **options, vector_index="false")
    assert code == 0 and "APPLY agent-memory" in output, output


async def test_memory_manager_secret_is_reused_and_removed_only_after_both_consumers(tmp_path):
    import subprocess

    script = """
        source ./deploy.sh
        set -e
        DEPLOY_VARS[CLUSTER_TYPE]=openshift
        DEPLOY_VARS[AGENT_MEMORY_IMAGE]=memory
        KCTL_NS=ut-product
        state="$DEPLOY_TMP_DIR/manager.json"
        link_mtls_prepare() { :; }
        teardown_link_mtls() { :; }
        teardown_manager_server() { :; }
        component_probe_code() { echo "$peer_status"; }
        kctl_http() {
            local collection=/api/v1/namespaces/ut-product/secrets
            case "$1 $2" in
                "GET $collection/jiuwenswarm-memory-manager")
                    if [ -s "$state" ]; then cp "$state" "$3"; echo 200; else echo 404; fi;;
                "POST $collection") cp "$4" "$state"; echo 201;;
                "DELETE $collection/jiuwenswarm-memory-manager") echo deleted > "$state"; echo 200;;
                *) echo 400;;
            esac
        }
        component_prepare runtime
        component_prepare manager-server
        peer_status=200
        component_teardown runtime
        cp "$state" "$DEPLOY_TMP_DIR/retained.json"
        peer_status=404
        component_teardown manager-server
    """
    result = await asyncio.to_thread(
        subprocess.run, ["bash", "-c", script], cwd=resolve_tool_dir(),
        env={**os.environ, "DEPLOY_TMP_DIR": str(tmp_path), "KUBECONFIG": os.devnull,
             "AGENT_MEMORY_MANAGER_TOKEN": "manager"}, capture_output=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    retained_data = json.loads((tmp_path / "retained.json").read_text())["data"]
    assert retained_data == {"AGENT_MEMORY_MANAGER_TOKEN": "bWFuYWdlcg=="}
    assert (tmp_path / "manager.json").read_text().strip() == "deleted"


async def test_openshift_memory_manager_requires_its_own_secret(tmp_path):
    args = ("manager", "up", "-n", "ns-a")
    code, output = await _offline_deploy(tmp_path, *args, memory=True, openshift=True)
    assert code == 0 and "APPLY manager-server" in output and "APPLY agent-memory" not in output, output
    manifest = (tmp_path / "conf" / "manager-server.yaml").read_text(encoding="utf-8")
    assert "jiuwenswarm-memory-control" not in manifest and "AGENT_MEMORY_MANAGER_TOKEN" not in manifest
    doc = next(d for d in yaml.safe_load_all(manifest) if d and d["kind"] == "Deployment")
    refs = doc["spec"]["template"]["spec"]["containers"][0]["envFrom"]
    refs.remove({"secretRef": {"name": "jiuwenswarm-memory-manager"}})
    live = tmp_path / "live" / "deployments"
    live.mkdir(parents=True)
    (live / "jiuwenswarm-manager-server").write_text(json.dumps(doc), encoding="utf-8")
    code, output = await _offline_deploy(tmp_path, *args, memory=True, openshift=True)
    assert code != 0 and "recreate" in output and "APPLY " not in output, output


async def test_default_down_skips_foreign_memory(tmp_path: Path):
    """Rendering B without memory leaves A's memory manifest in the shared directory."""
    for ns, enabled in (("ns-a", True), ("ns-b", False)):
        code, output = await _offline_deploy(tmp_path, "up", "--render-only", "-n", ns, memory=enabled)
        assert code == 0, output

    conf = tmp_path / "conf"
    assert (conf / "agentserver.json").is_file()
    assert (conf / "agent-memory.yaml").is_file()
    code, output = await _offline_deploy(tmp_path, "down", "-n", "ns-b")
    assert code == 0, output
    assert "DELETE ns-b/Deployment/jiuwenswarm-gateway" in output
    assert "DELETE ns-a/" not in output
    assert "jiuwenswarm-agent-memory" not in output


async def test_default_down_removes_local_memory_after_image_cleared(tmp_path: Path):
    """Clearing the image after installation must not strand the original service."""
    code, output = await _offline_deploy(tmp_path, "up", "--render-only", "-n", "ns-a", memory=True)
    assert code == 0, output
    code, output = await _offline_deploy(tmp_path, "down", "-n", "ns-a")
    assert code == 0, output
    assert "DELETE ns-a/NetworkPolicy/jiuwenswarm-agent-memory" in output
    assert "DELETE ns-a/Service/jiuwenswarm-agent-memory" in output
    assert "DELETE ns-a/StatefulSet/jiuwenswarm-agent-memory" in output
    assert "DELETE ns-a/PersistentVolumeClaim/agent-memory" not in output


@pytest.mark.parametrize("namespace", ["ns-a", "ns-b"])
async def test_down_checks_all_manifests_before_delete(tmp_path: Path, namespace: str):
    """A foreign file or a foreign second document must abort the whole uninstall."""
    conf = tmp_path / "conf"
    conf.mkdir()
    (conf / "redis.yaml").write_text(
        "kind: Deployment\nmetadata: {name: redis, namespace: ns-b}\n", encoding="utf-8",
    )
    (conf / "agent-memory.yaml").write_text(
        f"kind: Service\nmetadata: {{name: memory, namespace: {namespace}}}\n"
        "---\nkind: StatefulSet\nmetadata: {name: memory, namespace: ns-a}\n",
        encoding="utf-8",
    )
    code, output = await _offline_deploy(tmp_path, "down", "redis", "agent-memory", "-n", "ns-b")
    assert code != 0, output
    assert "agent-memory.yaml" in output and "ns-a" in output
    assert "DELETE " not in output


@pytest.mark.parametrize(
    ("precreated", "explicit", "expected_writes"),
    [
        (False, False, ["POST", "DELETE"]),
        (False, True, ["POST"]),
        (True, False, []),
    ],
)
async def test_memory_gateway_secret_lifecycle(
    tmp_path: Path, precreated: bool, explicit: bool, expected_writes: list[str],
):
    """Run the real component hooks twice on install and once on uninstall, stubbing only cluster I/O."""
    import subprocess

    secret = tmp_path / "secret.json"
    if precreated:
        secret.write_text(json.dumps({"data": {"JIUWEN_MEMORY_API_KEY": "dGVzdA=="}}), encoding="utf-8")
    script = """
        source ./deploy.sh
        set -e
        DEPLOY_VARS[CLUSTER_TYPE]=openshift
        KCTL_NS=ut-memory
        TARGETS_EXPLICIT="$1"
        state="$DEPLOY_TMP_DIR/secret.json"
        control="$DEPLOY_TMP_DIR/control.json"
        echo '{"metadata":{"annotations":{"jiuwenswarm.io/auto-created":"deploy"}}}' > "$control"
        kctl_http() {
            local collection=/api/v1/namespaces/ut-memory/secrets
            local gateway="$collection/jiuwenswarm-memory-gateway"
            case "$1 $2" in
                "GET $collection/jiuwenswarm-memory-control") cp "$control" "$3"; echo 200; return;;
                "DELETE $collection/jiuwenswarm-memory-control") echo deleted > "$control"; echo 200; return;;
                "GET $gateway")
                    if [ -f "$state" ]; then cp "$state" "$3"; echo 200; else echo 404; fi
                    return;;
                "POST $collection") cp "$4" "$state";;
                "DELETE $gateway") :;;
                *) echo unexpected >> "$DEPLOY_TMP_DIR/writes"; echo 400; return;;
            esac
            echo "$1" >> "$DEPLOY_TMP_DIR/writes"
            echo 200
        }
        : > "$DEPLOY_TMP_DIR/writes"
        component_prepare agent-memory
        test -s "$state"
        component_prepare agent-memory
        DEPLOY_VARS[AGENT_MEMORY_IMAGE]=""
        component_teardown agent-memory
    """
    await asyncio.to_thread(
        subprocess.run, ["bash", "-c", script, "deploy.sh", str(int(explicit))],
        cwd=resolve_tool_dir(), env={**os.environ, "DEPLOY_TMP_DIR": str(tmp_path), "KUBECONFIG": os.devnull},
        check=True, capture_output=True, timeout=15,
    )
    assert (tmp_path / "writes").read_text(encoding="utf-8").splitlines() == expected_writes
    assert ((tmp_path / "control.json").read_text(encoding="utf-8").strip() == "deleted") == (not explicit)
    if not precreated:
        created = json.loads(secret.read_text(encoding="utf-8"))
        assert created["metadata"]["name"] == "jiuwenswarm-memory-gateway"
        assert created["metadata"]["namespace"] == "ut-memory"
        assert created["metadata"]["annotations"]["jiuwenswarm.io/auto-created"] == "deploy"
        assert set(created["data"]) == {"JIUWEN_MEMORY_API_KEY"}
        assert created["data"]["JIUWEN_MEMORY_API_KEY"]


@pytest.mark.parametrize(("workload", "replicas"), [("StatefulSet", 1), ("StatefulSet", 2), ("Deployment", 2)])
async def test_memory_nfs_storage_isolation(tmp_path, workload, replicas):
    env = _MIN_ENV_CUSTOM + (
        'AGENT_MEMORY_IMAGE="example/agent-memory:ee"\nMOUNT_TYPE=nfs\n'
        'NFS_SERVER_ADDR=nfs.example.test\nNFS_SHARE_PATH=/data\n'
        f'AGENT_MEMORY_WORKLOAD={workload}\nAGENT_MEMORY_REPLICAS={replicas}\n'
    )
    args = ["up", "agent-memory", "-n", "ut-memory", "--render-only"]
    code, output = await asyncio.to_thread(_run_render_only_sync, env, args, tmp_path)
    assert code == 0, output
    _, _, resource = yaml.safe_load_all((tmp_path / "conf" / "agent-memory.yaml").read_text())
    assert resource["kind"] == workload
    assert "volumeClaimTemplates" not in resource["spec"]
    pod = resource["spec"]["template"]["spec"]
    volume, = pod["volumes"]
    mount, = pod["containers"][0]["volumeMounts"]
    if workload == "Deployment":
        assert volume == {"name": "agent-memory-data", "emptyDir": {}}
        assert "subPathExpr" not in mount
    else:
        assert volume["nfs"] == {"server": "nfs.example.test", "path": "/data/ut-memory/agent-memory"}
        assert mount.get("subPathExpr") == ("$(POD_NAME)" if replicas > 1 else None)


@pytest.mark.parametrize("workload", ["StatefulSet", "Deployment"])
async def test_agent_memory_deployment_from_manager(tmp_path: Path, workload: str):
    """Isolate data and control traffic for both supported workload forms."""
    from manager_server.core.deployment import env_builder

    defaults = env_builder.parse_env_custom_text(_MIN_ENV_CUSTOM)
    memory = {
        "AGENT_MEMORY_IMAGE": "example/agent-memory:ee",
        "AGENT_MEMORY_STORAGE_SIZE": "8Gi",
        "AGENT_MEMORY_WORKLOAD": workload,
        "AGENT_MEMORY_REPLICAS": "2",
        "AGENT_MEMORY_VECTOR_INDEX": "true",
    }
    env = env_builder.build_env_custom(env_builder.merge_env(defaults, memory), namespace="ut-memory")
    code, output = await asyncio.to_thread(_run_render_only_sync, env, ["up", "--render-only"], tmp_path)
    assert code == 0, output
    server = (tmp_path / "conf" / "agent-memory.yaml").read_text(encoding="utf-8")
    policy, service, resource = yaml.safe_load_all(server)
    assert policy["kind"] == "NetworkPolicy"
    assert policy["spec"]["podSelector"]["matchLabels"] == service["spec"]["selector"]
    assert policy["spec"]["ingress"] == [{
        "from": [{"podSelector": {"matchLabels": {"jiuwenswarm-component": "agentserver"}}}],
        "ports": [{"protocol": "TCP", "port": 8137}],
    }, {
        "from": [{"podSelector": {"matchLabels": {"app": "jiuwenswarm-agent-runtime"}}}],
        "ports": [{"protocol": "TCP", "port": 8138}],
    }]
    assert service["kind"] == "Service" and service["spec"]["ports"][0]["port"] == 8137
    assert resource["kind"] == workload and resource["spec"]["replicas"] == 2
    pod = resource["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert container["image"] == memory["AGENT_MEMORY_IMAGE"]
    assert {"name": "JIUWEN_MEMORY_EE_INTERNAL", "value": "true"} in container["env"]
    assert pod["securityContext"]["fsGroup"] == 1000
    assert container["securityContext"]["runAsUser"] == container["securityContext"]["runAsGroup"] == 1000
    assert pod["terminationGracePeriodSeconds"] == 330
    assert "hostPath" not in server and "AGENT_MEMORY_CONTROL_TOKEN" not in server
    assert {e["name"] for e in container["env"]} >= {"POD_NAME", "POD_UID", "AGENT_RUNTIME_URL"}
    assert container["volumeMounts"] == [
        {"name": "agent-memory-data", "mountPath": "/app/agent-memory/data"},
    ]
    assert not pod.get("initContainers")
    flags = {e["name"]: e.get("value") for e in container["env"]}
    assert flags["AGENT_MEMORY_VECTOR_INDEX"] == "true"
    if workload == "StatefulSet":
        assert resource["spec"]["podManagementPolicy"] == "Parallel"
        claim, = resource["spec"]["volumeClaimTemplates"]
        assert claim["spec"]["resources"]["requests"]["storage"] == "8Gi"
        assert flags["AGENT_MEMORY_PVC"] == "true"
    else:
        assert "podManagementPolicy" not in resource["spec"]
        assert flags["AGENT_MEMORY_PVC"] == "false"
        assert "volumeClaimTemplates" not in resource["spec"]
        assert pod["volumes"] == [{"name": "agent-memory-data", "emptyDir": {}}]
    conf = tmp_path / "conf"
    env = yaml.safe_load((conf / "agentserver-env.configmap.yaml").read_text(encoding="utf-8"))["data"]
    assert env["JIUWEN_MEMORY_EXTERNAL_ENABLED"] == "true"
    assert env["JIUWEN_MEMORY_BASE_URL"] == "http://jiuwenswarm-agent-memory:8137"
    assert "JIUWEN_MEMORY_EE_KEY_DIR" not in env
    assert "JIUWEN_MEMORY_API_KEY" not in env
    reference = {"secretRef": {"name": "jiuwenswarm-memory-gateway"}}
    control = {"secretRef": {"name": "jiuwenswarm-memory-control"}}
    assert container["envFrom"] == [reference, control]
    runtime = (conf / "runtime.yaml").read_text(encoding="utf-8")
    assert "jiuwenswarm-memory-control" in runtime
    assert "jiuwenswarm-memory-manager" in runtime
    assert "jiuwenswarm-memory-manager" not in server
    assert "jiuwenswarm-memory-manager" not in (conf / "agentserver.json").read_text()
    role = next(doc for doc in yaml.safe_load_all(runtime) if doc and doc["kind"] == "Role")
    assert role["metadata"]["name"] == "jiuwenswarm-agent-runtime-pods"
    assert [rule for rule in role["rules"] if "apps" in rule["apiGroups"]] == [{
        "apiGroups": ["apps"], "resources": ["statefulsets", "deployments"],
        "resourceNames": ["jiuwenswarm-agent-memory"], "verbs": ["get", "patch"],
    }]
    assert "jiuwenswarm-memory-control" not in (conf / "agentserver.json").read_text()
    dynamic = yaml.safe_load((conf / "agentserver.json").read_text(encoding="utf-8"))
    assert reference in dynamic["rawdata"]["containers"][0]["envFrom"]
    assert "jiuwenswarm-memory-gateway" not in (conf / "runtime.yaml").read_text(encoding="utf-8")
    for name in ("agentserver.json", "runtime.yaml"):
        manifest = (conf / name).read_text(encoding="utf-8")
        assert "agent-memory-keys" not in manifest
        assert "JIUWEN_MEMORY_ISSUER_SOCKET" not in manifest


def test_check_dependency_openshift_token_skips_oc(monkeypatch, tmp_path):
    """TOKEN 在手时 openshift 形态免 oc（PATH 掏空仍应通过 check_dependency）。"""
    import subprocess

    tool_dir = resolve_tool_dir()
    env_custom = _MIN_ENV_CUSTOM.replace("CLUSTER_TYPE=k8s", "CLUSTER_TYPE=openshift")
    work = tmp_path / "w"
    env_file = work / ".env.custom"
    env_file.parent.mkdir(parents=True)
    env_file.write_text(env_custom, encoding="utf-8")
    # source 级：掏空 PATH + TOKEN 注入，调 check_dependency 期待不因缺 oc 报错
    # Keep the required tools visible even when installed outside /usr/bin.
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    for tool in ("yq", "jq"):
        executable = shutil.which(tool)
        assert executable, f"Missing OpenShift dependency: {tool}"
        (stub_bin / tool).symlink_to(executable)
    bash = shutil.which("bash") or "bash"
    base_env = {"PATH": f"{stub_bin}:/usr/bin:/bin", "HOME": "/root"}
    script = (
        "set -e; source ./kubectl.sh\n"
        'declare -A DEPLOY_VARS=( ["CLUSTER_TYPE"]="openshift" )\n'
        "check_dependency && echo DEP_OK\n"
    )
    proc = subprocess.run(
        [bash, "-c", script],
        cwd=str(tool_dir),
        env={**base_env, "TOKEN": "sha256~x"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "DEP_OK" in proc.stdout, proc.stdout + proc.stderr
    # 反证：无 TOKEN 时缺 oc 应报错
    proc2 = subprocess.run(
        [bash, "-c", script],
        cwd=str(tool_dir),
        env=dict(base_env),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "DEP_OK" not in proc2.stdout
    assert "oc" in (proc2.stdout + proc2.stderr)


async def test_openshift_render_injects_token_credential(tmp_path: Path):
    """openshift 形态 manager 渲染：token 卷/env 三件套 + Route 保留。"""
    import subprocess

    env_custom = _MIN_ENV_CUSTOM.replace(
        "CLUSTER_TYPE=k8s", "CLUSTER_TYPE=openshift\nCLUSTER_API_SERVER=https://api.ocp.example:6443"
    ).replace(
        'JIUWENBOX_IMAGE="example/jiuwenbox:1.0"\nAGENT_RUNTIME_DEPLOY_MODE="full"',
        'AGENT_RUNTIME_DEPLOY_MODE="routing"',
    )
    work = tmp_path / "ocp"
    code, output = _run_render_only_sync(env_custom, ["-n", "ut-ocp", "manager", "up", "--render-only"], work)
    assert code == 0, output

    manifest = work / "conf" / "manager-server.yaml"
    envs = subprocess.run(
        ["yq", "-o=json", 'select(.kind == "Deployment") | .spec.template.spec.containers[0].env', str(manifest)],
        capture_output=True, text=True, check=True,
    ).stdout
    names = {e["name"]: e.get("value") for e in json.loads(envs)}
    assert names.get("MANAGER_DEPLOY_TOKEN") == "/etc/manager/deploy-token"
    assert names.get("MANAGER_DEPLOY_CLUSTER_TYPE") == "openshift"
    assert names.get("MANAGER_DEPLOY_API_SERVER") == "https://api.ocp.example:6443"
    vols = subprocess.run(
        ["yq", '-o=json', 'select(.kind == "Deployment") | .spec.template.spec.volumes', str(manifest)],
        capture_output=True, text=True, check=True,
    ).stdout
    assert any(v.get("secret", {}).get("secretName") == "manager-deploy-token" for v in json.loads(vols))
    # Route 不被剥离（openshift 形态）
    kinds = subprocess.run(
        ["yq", '.kind', str(work / "conf" / "manager-web.yaml")],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert "Route" in kinds


def _write_kubectl_stub(stub_bin: Path, record: Path, create_rc: int, create_stderr: str) -> None:
    stub = stub_bin / "kubectl"
    stub.write_text(
        "#!/bin/bash\n"
        'case "$1" in\n'
        '  get) echo \'Error from server (NotFound): secrets "ut-secret" not found\' >&2; exit 1;;\n'
        # create -f <清单>：记录参数并把清单内容存档（源进程退出时 trap 会清掉临时目录）
        '  create) printf \'%s\\n\' "$@" >> "$KCTL_STUB_RECORD"; prev=""; for a in "$@"; do [ "$prev" = "-f" ] && cp "$a" "$KCTL_STUB_MANIFEST"; prev="$a"; done; echo "' + create_stderr + '" >&2; exit ' + str(create_rc) + ';;\n'
        "esac\n"
        "exit 1\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)


def _run_ensure_secret(tmp_path: Path, tool_dir: Path, stub_bin: Path, record: Path):
    import subprocess

    bash = shutil.which("bash") or "bash"
    script = (
        "set -e; source ./kubectl.sh\n"
        'declare -A DEPLOY_VARS=( ["CLUSTER_TYPE"]="k8s" )\n'
        'if _ensure_deploy_secret_via_kctl ut-ns ut-secret kubeconfig aGVsbG8=; then echo ENSURE_CREATED; else echo ENSURE_REUSED; fi\n'
    )
    return subprocess.run(
        [bash, "-c", script],
        cwd=str(tool_dir),
        env={
            "PATH": f"{stub_bin}:/usr/bin:/bin",
            "HOME": "/root",
            "DEPLOY_TMP_DIR": str(tmp_path),
            "KCTL_STUB_RECORD": str(record),
            "KCTL_STUB_MANIFEST": str(record.parent / "stub-manifest.yaml"),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


async def test_ensure_deploy_secret_k8s_uses_file_verb(tmp_path: Path):
    """k8s 形态凭证 Secret 自动创建：raw POST 不支持，须走清单文件 + kubectl create -f。"""
    import subprocess

    tool_dir = resolve_tool_dir()
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    record = tmp_path / "stub-record"
    yq_path = subprocess.run(["sh", "-c", "command -v yq"], capture_output=True, text=True).stdout.strip()
    (stub_bin / "yq").symlink_to(yq_path)

    # 创建成功路径：探测 404 → kubectl create -f <清单>，清单含 Secret data
    _write_kubectl_stub(stub_bin, record, create_rc=0, create_stderr="")
    proc = _run_ensure_secret(tmp_path, tool_dir, stub_bin, record)
    assert "ENSURE_CREATED" in proc.stdout, proc.stdout + proc.stderr
    args = record.read_text(encoding="utf-8").splitlines()
    assert args[:2] == ["create", "-f"], args
    manifest = record.parent / "stub-manifest.yaml"
    assert manifest.is_file()
    content = manifest.read_text(encoding="utf-8")
    assert "name: ut-secret" in content
    assert "namespace: ut-ns" in content
    assert "kubeconfig: aGVsbG8=" in content

    # 已存在（AlreadyExists → 409）路径：视为并发创建沿用，不报错
    record.unlink()
    _write_kubectl_stub(stub_bin, record, create_rc=1, create_stderr='Error from server (AlreadyExists): secrets "ut-secret" already exists')
    proc = _run_ensure_secret(tmp_path, tool_dir, stub_bin, record)
    assert "ENSURE_REUSED" in proc.stdout, proc.stdout + proc.stderr


async def test_render_manager_plane_urls_cross_namespace(tmp_path: Path):
    """MANAGER_PLANE_NS 注入时 web/web-server 的 IDP/manager 上游跨 ns 改写；
    未注入（CLI 单 ns 全量部署）维持同 ns 短名。"""
    work_cross = tmp_path / "cross"
    code, output = _run_render_only_sync(
        _MIN_ENV_CUSTOM + 'MANAGER_PLANE_NS="ut-mgr"\n',
        ["-n", "ut-prod", "up", "web-server", "web", "--render-only"], work_cross,
    )
    assert code == 0, output
    for manifest in ("web-server.yaml", "web.yaml"):
        content = (work_cross / "conf" / manifest).read_text(encoding="utf-8")
        assert "jiuwenswarm-identity.ut-mgr:8770" in content, manifest
        assert "jiuwenswarm-manager-server.ut-mgr:8765" in content, manifest
        assert "value: \"http://jiuwenswarm-identity:8770\"" not in content, manifest

    work_plain = tmp_path / "plain"
    code, output = _run_render_only_sync(
        _MIN_ENV_CUSTOM, ["-n", "ut-prod2", "up", "web-server", "web", "--render-only"], work_plain,
    )
    assert code == 0, output
    for manifest in ("web-server.yaml", "web.yaml"):
        content = (work_plain / "conf" / manifest).read_text(encoding="utf-8")
        assert "value: \"http://jiuwenswarm-identity:8770\"" in content, manifest
        assert "value: \"http://jiuwenswarm-manager-server:8765\"" in content, manifest


async def test_render_manager_plane_db_overrides_derived_names(tmp_path: Path):
    """管理面注入 DB 三元组时：web-server 连管理面真实库/只读账号，
    不再按产品面 ns 派生 manager_<ns>（该库无人建，ready 永不通过）。"""
    work = tmp_path / "db"
    code, output = _run_render_only_sync(
        _MIN_ENV_CUSTOM
        + 'MANAGER_PLANE_NS="ut-mgr"\n'
        + 'MANAGER_DB_NAME="manager_wmq"\n'
        + 'WEB_SERVER_DB_USER="user_backend_wmq"\n'
        + 'WEB_SERVER_DB_PASSWORD="Readonly@1"\n',
        ["-n", "ut-prod", "up", "web-server", "--render-only"], work,
    )
    assert code == 0, output
    content = (work / "conf" / "web-server.yaml").read_text(encoding="utf-8")
    assert "manager_wmq" in content
    assert "manager_ut-prod" not in content
    assert "user_backend_wmq" in content
    assert "web_server_ut_prod" not in content
    secret = (work / "conf" / "configmap-secret.yaml").read_text(encoding="utf-8")
    assert "Readonly@1" in secret


async def test_k8s_manager_render_default_kubeconfig_credential(tmp_path: Path):
    """k8s 形态部署凭证默认开（开箱即用）：未配置也注入默认名 Secret 卷/env；显式置空禁用。"""
    work = tmp_path / "k8s-default"
    code, output = _run_render_only_sync(
        _MIN_ENV_CUSTOM, ["-n", "ut-k8s", "manager", "up", "--render-only"], work,
    )
    assert code == 0, output
    content = (work / "conf" / "manager-server.yaml").read_text(encoding="utf-8")
    assert "manager-deploy-kubeconfig" in content
    assert "MANAGER_DEPLOY_KUBECONFIG" in content
    assert "MANAGER_DEPLOY_CLUSTER_TYPE" in content and "k8s" in content

    work_off = tmp_path / "k8s-off"
    code, output = _run_render_only_sync(
        _MIN_ENV_CUSTOM + 'MANAGER_DEPLOY_KUBECONFIG_SECRET=""\n',
        ["-n", "ut-k8s2", "manager", "up", "--render-only"], work_off,
    )
    assert code == 0, output
    content = (work_off / "conf" / "manager-server.yaml").read_text(encoding="utf-8")
    assert "MANAGER_DEPLOY_KUBECONFIG" not in content


async def test_render_cross_namespace_covers_gateway_upstream(tmp_path: Path):
    """跨 ns 定位覆盖全部产品面消费方：gateway 的 manager 上游同用 <<MANAGER_SVC_URL>>。"""
    work = tmp_path / "gw"
    code, output = _run_render_only_sync(
        _MIN_ENV_CUSTOM + 'MANAGER_PLANE_NS="ut-mgr"\n',
        ["-n", "ut-prod", "up", "--render-only"], work,
    )
    assert code == 0, output
    content = (work / "conf" / "gateway-env.configmap.yaml").read_text(encoding="utf-8")
    assert "GATEWAY_MANAGER_HTTP_URL: http://jiuwenswarm-manager-server.ut-mgr:8765" in content
    # 未注入时回落同 ns 短名
    work2 = tmp_path / "gw-plain"
    code, output = _run_render_only_sync(
        _MIN_ENV_CUSTOM, ["-n", "ut-prod2", "up", "--render-only"], work2,
    )
    assert code == 0, output
    assert "GATEWAY_MANAGER_HTTP_URL: http://jiuwenswarm-manager-server:8765" in (
        work2 / "conf" / "gateway-env.configmap.yaml"
    ).read_text(encoding="utf-8")


def test_missing_kubeconfig_disables_credential_injection(tmp_path: Path):
    """kubeconfig 缺失：置空 MANAGER_DEPLOY_KUBECONFIG_SECRET，apply 阶段不再注入卷
    （确保清单引用的 Secret 一定存在，manager-server 不因悬空引用卡 ContainerCreating）。"""
    import subprocess

    tool_dir = resolve_tool_dir()
    bash = shutil.which("bash") or "bash"
    empty_home = tmp_path / "home"
    empty_home.mkdir()
    script = (
        "set -e; source ./kubectl.sh\n"
        'DEPLOY_VARS["CLUSTER_TYPE"]="k8s"\n'
        'TARGETS=(manager-server)\n'
        'KCTL_NS="ut-ns"\n'
        'ensure_manager_deploy_credentials\n'
        'echo "SECRET_AFTER=${DEPLOY_VARS[MANAGER_DEPLOY_KUBECONFIG_SECRET]:-<empty>}"\n'
    )
    proc = subprocess.run(
        [bash, "-c", script],
        cwd=str(tool_dir),
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(empty_home),
            "KUBECONFIG": str(tmp_path / "nonexistent"),
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    combined = proc.stdout + proc.stderr
    assert "SECRET_AFTER=<empty>" in combined, combined
    assert "跳过部署凭证注入" in combined
