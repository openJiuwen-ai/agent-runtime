"""Offline tests of RPC credential creation, reuse and workload references."""

import base64
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
NAME = "jiuwenswarm-agent-rpc"
KEY = "JIUWENSWARM_AGENT_RPC_TOKEN"
VERIFIER = NAME + "-verifier"
DIGEST = KEY + "_SHA256"


def test_smoke_verifier_reuses_client_secret(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT.parents[1] / "applications/agent_runtime/scripts"))
    import agent_rpc_secret as rpc

    token = b"ab" * 32
    secrets = {NAME: {KEY: base64.b64encode(token).decode()}}

    def get(command, **kwargs):
        name = command[5]
        return json.dumps({"data": secrets[name]}).encode() if name in secrets else b""

    def create(command, **kwargs):
        manifest = json.loads(kwargs["input"])
        assert manifest["metadata"]["name"] == VERIFIER
        assert list(manifest["stringData"]) == [DIGEST]
        value = manifest["stringData"][DIGEST]
        assert value == hashlib.sha256(token).hexdigest()
        secrets[VERIFIER] = {DIGEST: base64.b64encode(value.encode()).decode()}

    monkeypatch.setattr(rpc.subprocess, "check_output", get)
    monkeypatch.setattr(rpc.subprocess, "run", create)
    rpc.ensure_rpc_secret("example")
    rpc.ensure_rpc_secret("example")
    secrets[VERIFIER][DIGEST] = base64.b64encode(b"0" * 64).decode()
    with pytest.raises(RuntimeError, match="does not match"):
        rpc.ensure_rpc_secret("example")
    for key in (KEY, DIGEST):
        with pytest.raises(ValueError):
            rpc.needs_rpc_secret({key: "untrusted"})


def test_rpc_templates():
    templates = ROOT / "templates"
    for role in ("gateway", "agentserver", "runtime"):
        text = (templates / f"{role}.template.yaml").read_text(encoding="utf-8")
        docs = yaml.safe_load_all(re.sub(r"<<[A-Z0-9_]+>>", "1", text))
        workloads = (doc for doc in docs if doc and doc["kind"] in ("Deployment", "StatefulSet"))
        spec = next(workloads)["spec"]["template"]["spec"]
        env = {v["name"]: v for v in spec["containers"][0]["env"]}
        if role == "runtime":
            assert env["AGENT_RUNTIME_AGENT_RPC_SECRET"]["value"] == VERIFIER
            assert KEY not in env
        elif role == "agentserver":
            assert KEY not in env
            assert env[DIGEST]["valueFrom"]["secretKeyRef"] == {"name": VERIFIER, "key": DIGEST}
        else:
            assert env[KEY]["valueFrom"]["secretKeyRef"] == {"name": NAME, "key": KEY}
    main = json.loads((templates / "agentserver.template.json").read_text(encoding="utf-8"))["rawdata"]["containers"][0]
    assert {"secretRef": {"name": VERIFIER}} in main["envFrom"]
    assert {"secretRef": {"name": NAME}} not in main["envFrom"]


@pytest.mark.parametrize("cluster", ["k8s", "openshift"])
def test_secret_lifecycle_and_upgrade(tmp_path, cluster):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("requires bash")
    for name in ("common.sh", "k8s_handler.sh", "deploy_handler.sh"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
    script = r"""
set -eu
DEPLOY_JSON_PROGRESS=1
source ./common.sh
_CURRENT_COMPONENT=agentserver
source ./k8s_handler.sh
source ./deploy_handler.sh
declare -A DEPLOY_VARS=([JIUWENSWARM_LINK_MTLS_MODE]=off)
KCTL_NS=enterprise
python3() { "$PYTHON" "$@"; }
kctl_tmpdir() { echo .; }
info() { :; }
warning() { :; }
is_k8s_cluster() { test "$CLUSTER" = k8s; }
save_secret() {
  python3 - "$1" <<'PY'
import json, sys, yaml
with open(sys.argv[1]) as stream:
    data = yaml.safe_load(stream)
with open(data["metadata"]["name"] + ".json", "x") as stream:
    json.dump(data, stream)
PY
}
kubectl() { test "$1" = create && save_secret "$3"; }
kctl_http() {
  if test "$1" = POST; then save_secret "$4"; echo 201; return; fi
  if test -f "${2##*/}.json"; then cp "${2##*/}.json" "$3"; echo 200; else echo 404; fi
}
kctl_patch_strategic() { printf '%s' "$2" > "${1##*/}.json"; echo 200; }
component_prepare agentserver
for role in gateway runtime agentserver; do reconcile_agent_rpc_env "$role"; done
"""

    def run():
        return subprocess.run([bash, "-c", script], cwd=tmp_path, capture_output=True,
                              env={**os.environ, "CLUSTER": cluster, "PYTHON": Path(sys.executable).as_posix()})

    result = run()
    assert result.returncode == 0, result.stderr
    created = tmp_path / f"{NAME}.json"
    secret = yaml.safe_load(created.read_bytes())
    assert secret["metadata"]["name"] == NAME
    raw = base64.b64decode(secret["data"][KEY])
    assert len(raw) == 64 and raw not in result.stdout + result.stderr
    verifier = tmp_path / f"{VERIFIER}.json"
    expected = {DIGEST: base64.b64encode(hashlib.sha256(raw).hexdigest().encode()).decode()}
    assert json.loads(verifier.read_bytes())["data"] == expected
    for role in ("gateway", "agent-runtime", "agentserver"):
        patch = json.loads((tmp_path / f"jiuwenswarm-{role}.json").read_bytes())
        container = patch["spec"]["template"]["spec"]["containers"][0]
        entry = container["env"][0]
        if role == "agent-runtime":
            assert entry["value"] == VERIFIER
        elif role == "agentserver":
            assert entry["name"] == DIGEST and entry["valueFrom"]["secretKeyRef"]["name"] == VERIFIER
            assert container["env"][1] == {"name": KEY, "$patch": "delete"}
        else:
            assert entry["name"] == KEY
        if role == "gateway":
            assert container["readinessProbe"]["httpGet"]["path"] == "/api/v1/health/agent-rpc"
    assert run().returncode == 0
    verifier.unlink()
    assert run().returncode == 0
    assert json.loads(verifier.read_bytes())["data"] == expected
    verifier.write_text('{}', encoding="utf-8")
    failed = run()
    assert failed.returncode == 1
    events = [json.loads(line.removeprefix(b"@@DEPLOY_JSON@@")) for line in failed.stdout.splitlines()
              if line.startswith(b"@@DEPLOY_JSON@@")]
    assert [event["event"] for event in events] == ["component", "summary"]
    assert events[0]["state"] == "fail" and events[0]["component"] == "agentserver"
    assert "verifier" in events[0]["message"]
    assert events[1]["status"] == "failed"
    assert b"Traceback" not in failed.stderr and raw not in failed.stdout + failed.stderr
    created.write_text('{"data":{}}', encoding="utf-8")
    verifier.unlink()
    assert run().returncode != 0 and not verifier.exists()


@pytest.mark.parametrize("mode,backend", [("full", "runtime"), ("routing", "agentserver")])
def test_upgrade_order_and_readiness(tmp_path, mode, backend):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("requires bash")
    for name in ("common.sh", "deploy_handler.sh"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
    script = r"""
set -eu
source ./common.sh
source ./deploy_handler.sh
declare -A DEPLOY_VARS=([AGENT_RUNTIME_DEPLOY_MODE]="$MODE" [JIUWENSWARM_LINK_MTLS_MODE]=off [GATEWAY_IMAGE]=gateway:v2)
KCTL_NS=enterprise
python3() { "$PYTHON" "$@"; }
kctl_tmpdir() { echo .; }
error() { exit 1; }
component_probe_code() { echo "$CODE"; }
kctl_http() { cp deployment.json "$3"; echo 200; }
TARGETS=(secret "$BACKEND" gateway web)
CODE=404
plan_agent_rpc_upgrade
test "${TARGETS[*]}" = "secret $BACKEND gateway web"
CODE=200
plan_agent_rpc_upgrade
test "${TARGETS[*]}" = "secret gateway $BACKEND web"
test "$RPC_UPGRADE_BACKEND" = "$BACKEND"
WAIT_TIMEOUT_SECS=0
wait_gateway_rpc_upgrade
TARGETS=("$BACKEND")
plan_agent_rpc_upgrade
test "${TARGETS[*]}" = "$BACKEND"
"""
    env = {"name": KEY, "valueFrom": {"secretKeyRef": {"name": NAME, "key": KEY}}}
    container = {"name": "gateway", "env": [env], "image": "gateway:v2",
                 "readinessProbe": {"httpGet": {"path": "/api/v1/health/agent-rpc"}}}
    status = {"observedGeneration": 2, "replicas": 2, "updatedReplicas": 2, "availableReplicas": 2}
    deployment = {"metadata": {"generation": 2}, "status": status,
                  "spec": {"replicas": 2, "template": {"spec": {"containers": [container]}}}}

    def run():
        (tmp_path / "deployment.json").write_text(json.dumps(deployment), encoding="utf-8")
        return subprocess.run([bash, "-c", script], cwd=tmp_path, capture_output=True,
                              env={**os.environ, "MODE": mode, "BACKEND": backend,
                                   "PYTHON": Path(sys.executable).as_posix()})

    result = run()
    assert result.returncode == 0, result.stderr
    for field in status:
        status[field] = 1
        assert run().returncode != 0
        status[field] = 2
    container["image"] = "gateway:v1"
    assert run().returncode != 0
    container["image"] = "gateway:v2"
    probe = container.pop("readinessProbe")
    assert run().returncode != 0
    container["readinessProbe"] = probe
    container["env"] = []
    assert run().returncode != 0


def test_lite_pair_uses_one_private_credential(tmp_path):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("requires bash")
    lib = ROOT.parent / "jiuwenswarm-ee-lite" / "lib" / "services.sh"
    (tmp_path / "services.sh").write_bytes(lib.read_bytes().replace(b"\r\n", b"\n"))
    script = r"""
set -e
source ./services.sh
unset JIUWENSWARM_AGENT_RPC_TOKEN
spawn() {
  test "${#JIUWENSWARM_AGENT_RPC_TOKEN}" -eq 64
  [[ "$*" != *"$JIUWENSWARM_AGENT_RPC_TOKEN"* ]]
  if [ "$1" = runtime ]; then
    saved=$("$VENV_RUNTIME_PY" -c 'import os; assert "JIUWENSWARM_AGENT_RPC_TOKEN" not in os.environ; print(os.environ["JIUWENSWARM_AGENT_RPC_TOKEN_SHA256"])')
  else
    test "$1" = gateway
    actual=$("$VENV_RUNTIME_PY" -c 'import hashlib, os; assert "JIUWENSWARM_AGENT_RPC_TOKEN_SHA256" not in os.environ; print(hashlib.sha256(os.environ["JIUWENSWARM_AGENT_RPC_TOKEN"].encode()).hexdigest())')
    test "$saved" = "$actual"
    paired=true
  fi
}
start_runtime_and_gateway
test "$paired" = true
test -z "${JIUWENSWARM_AGENT_RPC_TOKEN:-}"
"""
    result = subprocess.run([bash, "-c", script], cwd=tmp_path, capture_output=True,
                            env={**os.environ, "VENV_RUNTIME_PY": Path(sys.executable).as_posix()})
    assert result.returncode == 0, result.stderr
    assert not result.stdout and not result.stderr


def test_agentserver_network_policy_is_opt_in(tmp_path):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("requires bash")
    name = "agentserver-network-policy.yaml"
    handler = (ROOT / "component_handler.sh").read_bytes().replace(b"\r\n", b"\n")
    (tmp_path / "component_handler.sh").write_bytes(handler)
    script = r"""
set -eu
source ./component_handler.sh
declare -A DEPLOY_VARS=([AGENT_RUNTIME_DEPLOY_MODE]=full)
nfs_direct_mode() { return 1; }
[[ "$(component_files runtime)" != *network-policy* ]]
DEPLOY_VARS[AGENTSERVER_NETWORK_POLICY_ENABLED]=true
[[ "$(component_files runtime)" = agentserver-network-policy.yaml* ]]
DEPLOY_VARS[AGENT_RUNTIME_DEPLOY_MODE]=routing
[[ "$(component_files runtime)" != *network-policy* ]]
[[ "$(component_files agentserver)" = agentserver-network-policy.yaml* ]]
"""
    subprocess.run([bash, "-c", script], cwd=tmp_path, check=True)
    source = (ROOT / "templates" / name.replace(".yaml", ".template.yaml")).read_text(encoding="utf-8")
    policies = list(yaml.safe_load_all(source.replace("<<NAMESPACE>>", "test")))
    assert [p["spec"]["podSelector"]["matchLabels"] for p in policies] == [
        {"app": "jiuwenswarm-agentserver"}, {"jiuwenswarm-component": "agentserver"}]
    for policy in policies:
        assert policy["metadata"]["namespace"] == "test"
        assert policy["spec"]["policyTypes"] == ["Ingress"]
        rules = policy["spec"]["ingress"]
        assert all(r["from"][0]["podSelector"]["matchLabels"] for r in rules)
        ports = {p["port"] for r in rules for p in r["ports"]}
        assert ports == {8766, 18092, 8775, 8321}
        assert rules[0]["from"][0]["podSelector"]["matchLabels"]["app"] == "jiuwenswarm-gateway"


@pytest.mark.parametrize("case,success", [
    ("ready", True), ("empty", True), ("terminated", True), ("terminating", True),
    ("rolling", True), ("audit_budget", True), ("zero_audit_budget", False), ("bad_budget", False),
    ("old", False), ("missing", False), ("mixed", False), ("denied", False), ("invalid", False),
    ("routing", True), ("unrelated", True),
])
def test_live_agentserver_audit(tmp_path, case, success):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("requires bash")
    for name in ("common.sh", "deploy_handler.sh"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
    script = r"""
set -eu
DEPLOY_JSON_PROGRESS=1
source ./common.sh
source ./deploy_handler.sh
declare -A DEPLOY_VARS=([AGENT_RUNTIME_DEPLOY_MODE]=full [AGENTSERVER_IMAGE]=agent:v2)
TARGETS=(runtime)
KCTL_NS=example
WAIT_TIMEOUT_SECS=0
unset AGENT_RPC_AUDIT_TIMEOUT_SECS
case "$CASE" in
  rolling) WAIT_TIMEOUT_SECS=30;;
  audit_budget) AGENT_RPC_AUDIT_TIMEOUT_SECS=30;;
  zero_audit_budget) WAIT_TIMEOUT_SECS=30; AGENT_RPC_AUDIT_TIMEOUT_SECS=0;;
  bad_budget) DEPLOY_VARS[AGENT_RPC_AUDIT_TIMEOUT_SECS]=invalid;;
  routing) DEPLOY_VARS[AGENT_RUNTIME_DEPLOY_MODE]=routing;;
  unrelated) TARGETS=(gateway);;
esac
kctl_http() {
  echo request >> calls
  cp pods.json "$3"
  if [ "$CASE" = denied ]; then echo 403; else echo 200; fi
}
kctl_tmpdir() { echo .; }
python3() { "$PYTHON" "$@"; }
sleep() { cp ready.json pods.json; }
audit_agent_rpc_pods
progress_json summary status=success elapsed="$SECONDS"
"""
    main = {"name": "jiuwenswarm-agentserver", "image": "agent:v2", "envFrom": [{"secretRef": {"name": VERIFIER}}]}
    pod = {"metadata": {"name": "test-agent"}, "spec": {"containers": [main]}}
    (tmp_path / "ready.json").write_text(json.dumps({"items": [pod]}), encoding="utf-8")
    if case in ("rolling", "audit_budget", "zero_audit_budget", "old", "terminated", "terminating"):
        main["image"] = "agent:v1"
    if case == "terminated":
        pod["status"] = {"phase": "Succeeded"}
    if case == "terminating":
        pod["metadata"]["deletionTimestamp"] = "2026-12-25T00:00:00Z"
        pod["status"] = {"phase": "Running"}
        main["envFrom"] = []
    if case == "mixed":
        main["envFrom"].append({"secretRef": {"name": NAME}})
    if case == "missing":
        main["envFrom"] = []
    items = {"empty": [], "invalid": {}}.get(case, [pod])
    (tmp_path / "pods.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    result = subprocess.run([bash, "-c", script], cwd=tmp_path, capture_output=True, timeout=15,
                            env={**os.environ, "PYTHON": Path(sys.executable).as_posix(), "CASE": case})
    assert result.returncode == (0 if success else 1), (result.stdout, result.stderr)
    events = [json.loads(line.removeprefix(b"@@DEPLOY_JSON@@")) for line in result.stdout.splitlines()
              if line.startswith(b"@@DEPLOY_JSON@@")]
    assert [e["status"] for e in events if e["event"] == "summary"] == ["success" if success else "failed"]
    if not success:
        assert events[-2]["phase"] == "agent_rpc_audit"
        assert events[-2]["state"] == "fail"
        assert events[-2]["message"]
    if case in ("rolling", "audit_budget"):
        assert len((tmp_path / "calls").read_bytes().splitlines()) == 2
    if case in ("terminating", "zero_audit_budget"):
        assert len((tmp_path / "calls").read_bytes().splitlines()) == 1
    if case in ("routing", "unrelated", "bad_budget"):
        assert not (tmp_path / "calls").exists()


@pytest.mark.parametrize("dialect", ["postgresql", "mysql"])
def test_saved_image_audit_is_read_only(monkeypatch, dialect):
    monkeypatch.syspath_prepend(str(ROOT))
    import import_defaults

    raw = (ROOT / "templates/agentserver.template.json").read_text(encoding="utf-8")
    plan = import_defaults.build_deployment_plan(json.loads(re.sub(r"<<[A-Z0-9_]+>>", "example", raw)), "test")
    sql = import_defaults.build_sql(plan, dialect)
    assert "AGENTSERVER_IMAGE_MISMATCH" in sql
    assert "t.main_container_id = c.container_id" in sql
    assert "t.namespace = 'example'" in sql
    assert "UPDATE service_config_container" not in sql

    # Run the portable read-only query against saved rows with non-wire IDs.
    query = next(line for line in sql.splitlines() if "AGENTSERVER_IMAGE_MISMATCH" in line)
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
            CREATE TABLE service_config_container (container_id TEXT, name TEXT, image TEXT);
            CREATE TABLE service_config_template (main_container_id TEXT, namespace TEXT);
            INSERT INTO service_config_container VALUES ('deploy-123', 'jiuwenswarm-agentserver', 'old');
            INSERT INTO service_config_template VALUES ('deploy-123', 'other');
        """)
        assert db.execute(query).fetchone() is None
        db.execute("UPDATE service_config_template SET namespace='example'")
        assert db.execute(query).fetchone() == ("AGENTSERVER_IMAGE_MISMATCH",)
        db.execute("UPDATE service_config_container SET image='example'")
        assert db.execute(query).fetchone() is None
    finally:
        db.close()
