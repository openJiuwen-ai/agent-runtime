"""Exercise the daily health step with one Kubernetes snapshot per poll."""

import json
import os
import subprocess
from pathlib import Path

import pytest

HEALTH_CHECK = Path(__file__).resolve().parents[1] / "lib/health_check.sh"


def check(tmp_path, *pods, kubectl_rc=0):
    calls = tmp_path / "calls"
    runner = tmp_path / "run.sh"
    runner.write_text(
        "#!/usr/bin/env bash\n"
        'kubectl() { echo "$*" >> "$CALLS"; cat; return "$KUBECTL_RC"; }\n'
        "sleep() { SECONDS=1000; }\n"
        'source "$1"\n',
        encoding="utf-8",
    )
    runner.chmod(0o700)
    result = subprocess.run(
        [str(runner), str(HEALTH_CHECK)],
        input=json.dumps({"items": pods}), text=True, capture_output=True, timeout=5, check=False,
        env={**os.environ, "NAMESPACE": "daily", "CALLS": str(calls), "KUBECTL_RC": str(kubectl_rc)},
    )
    assert calls.read_text().splitlines() == ["get pods -n daily -o json"]
    return result.returncode, result.stdout + result.stderr


@pytest.fixture(name="memory")
def memory_pod():
    return {
        "metadata": {"name": "sample-0", "labels": {"app": "jiuwenswarm-agent-memory"}},
        "spec": {"containers": [{"name": "agent-memory", "env": [
            {"name": "AGENT_RUNTIME_URL", "value": "http://runtime:8091"},
        ]}]},
        "status": {"phase": "Running", "containerStatuses": [
            {"name": "agent-memory", "ready": False, "started": True,
             "state": {"running": {"startedAt": "2026-12-29T00:00:00Z"}}},
        ]},
    }


def test_managed_startup_with_restarts_and_ready_sidecar(tmp_path, memory):
    memory["spec"]["containers"].append({"name": "proxy"})
    statuses = memory["status"]["containerStatuses"]
    statuses[0]["restartCount"] = 1
    statuses.insert(0, {"name": "proxy", "ready": True, "state": {"running": {}}})
    code, log = check(tmp_path, memory)
    assert code == 0
    assert "[WARN]" in log and "restartCount=1" in log
    assert "sample-0" in log and "waiting for configuration" in log
    assert ":8138" in log and "step 6" in log and ":8137" in log


def test_ready_memory_is_reported_as_ready(tmp_path, memory):
    memory["status"]["containerStatuses"][0]["ready"] = True
    code, log = check(tmp_path, memory)
    assert code == 0 and "1/1 pods ready" in log
    assert "waiting for configuration" not in log


@pytest.mark.parametrize("env", [
    [],
    [{"name": "AGENT_RUNTIME_URL", "value": ""}],
    [{"name": "AGENT_RUNTIME_URL", "value": None}],
    [{"name": "OTHER_URL", "value": "http://runtime:8091"}],
])
def test_standalone_memory_requires_ready(tmp_path, memory, env):
    memory["spec"]["containers"][0]["env"] = env
    code, log = check(tmp_path, memory)
    assert code == 1 and "Pods not ready" in log and "sample-0" in log


@pytest.mark.parametrize("section,changes", [
    ("metadata", {"name": "jiuwenswarm-agent-memory-0", "labels": {"app": "other"}}),
    ("metadata", {"deletionTimestamp": "2026-12-29T00:00:00Z"}),
    ("status", {"phase": "Pending"}),
    ("status", {"containerStatuses": []}),
])
def test_pod_must_match_and_be_running(tmp_path, memory, section, changes):
    memory[section].update(changes)
    code, log = check(tmp_path, memory)
    assert code == 1 and memory["metadata"]["name"] in log


@pytest.mark.parametrize("changes", [
    {"started": False},
    {"state": {"running": {}}},
    {"state": {"waiting": {"reason": "CrashLoopBackOff"}}},
    {"state": {"terminated": {"reason": "Error"}}},
])
def test_memory_must_be_running_and_started(tmp_path, memory, changes):
    memory["status"]["containerStatuses"][0].update(changes)
    assert check(tmp_path, memory)[0] == 1


@pytest.mark.parametrize("sidecar", ["regular", "init"])
def test_unready_sidecar_blocks_even_with_runtime_url(tmp_path, memory, sidecar):
    spec = {"name": "proxy", "env": memory["spec"]["containers"][0]["env"]}
    state = {"name": "proxy", "started": True, "ready": False, "state": {"running": {}}}
    if sidecar == "regular":
        memory["spec"]["containers"].append(spec)
        memory["status"]["containerStatuses"].append(state)
    else:
        memory["spec"]["initContainers"] = [dict(spec, restartPolicy="Always")]
        memory["status"]["initContainerStatuses"] = [state]
    code, log = check(tmp_path, memory)
    assert code == 1 and "proxy" in log


@pytest.mark.parametrize("ready", [True, False])
def test_other_pods_still_require_ready(tmp_path, memory, ready):
    runtime = {
        "metadata": {"name": "runtime-0"},
        "spec": {"containers": [{"name": "runtime"}]},
        "status": {"phase": "Running", "containerStatuses": [{"name": "runtime", "ready": ready}]},
    }
    code, log = check(tmp_path, memory, runtime)
    assert code == (0 if ready else 1)
    assert ("1/2 pods ready" if ready else "runtime-0") in log


@pytest.mark.parametrize("field", ["containerStatuses", "initContainerStatuses"])
def test_image_error_fails_immediately(tmp_path, memory, field):
    memory["status"][field] = [{"name": "agent-memory", "state": {"waiting": {"reason": "ErrImagePull"}}}]
    code, log = check(tmp_path, memory)
    assert code == 2 and "ErrImagePull" in log


def test_empty_namespace_does_not_pass(tmp_path):
    assert check(tmp_path)[0] == 1


def test_failed_query_does_not_pass_even_with_valid_output(tmp_path, memory):
    assert check(tmp_path, memory, kubectl_rc=1)[0] == 1
