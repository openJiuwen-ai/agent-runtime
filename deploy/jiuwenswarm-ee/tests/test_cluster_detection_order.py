"""Exercise cluster-dependent checks with offline API discovery responses."""

import shutil
import subprocess
from pathlib import Path

import pytest

_DEPLOY_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("entry", "configured", "discovered", "requirements", "targets"),
    [
        ("deploy", "openshift", "pods v1", ["yq kubectl"], "nfs nfs-sc"),
        ("deploy", "k8s", "apis config.openshift.io", ["curl yq jq", "oc"], "nfs-sc"),
        ("deploy", "k8s", "", ["yq kubectl"], "nfs nfs-sc"),
        ("render", "k8s", "apis config.openshift.io", [], "nfs"),
        ("kubectl", "openshift", "pods v1", ["yq kubectl"], ""),
        ("library", "openshift", "pods v1", [], ""),
    ],
)
def test_cluster_decisions(entry, configured, discovered, requirements, targets):
    result = subprocess.run(
        [
            shutil.which("bash") or "bash",
            "-c",
            r"""
            set -uo pipefail
            source ./deploy.sh
            unset TOKEN
            read_env_from_file() { :; }
            DEPLOY_VARS[CLUSTER_TYPE]=$2
            response=$3
            timeout() {
                echo PROBE >&3
                echo "$response"
            }
            require_cmds() { echo "deps=$*"; }
            fetch_current_node_name() { DEPLOY_VARS[CURRENT_NODE_NAME]=node; }
            kubectl() { echo amd64; }
            # Stop before any real deployment or manifest handling.
            check_namespace_var() { echo "targets=${TARGETS[*]}"; exit 0; }
            exec 3>&1
            case "$1" in
                deploy) main up nfs ;;
                render) main up nfs --render-only ;;
                kubectl) kctl_main apply -f ./deploy.sh -n default ;;
                library) kctl_check_vars ;;
            esac
            """,
            "bash",
            entry,
            configured,
            discovered,
        ],
        cwd=_DEPLOY_DIR,
        capture_output=True,
        check=False,
        timeout=10,
    )
    lines = result.stdout.decode().splitlines()
    assert result.returncode == 0, result.stderr
    assert [line[5:] for line in lines if line.startswith("deps=")] == requirements
    assert f"targets={targets}" in lines
    assert lines.count("PROBE") == (0 if entry == "render" else 1)
