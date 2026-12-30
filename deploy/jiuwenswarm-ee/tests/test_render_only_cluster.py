"""Check the deployment helpers without giving them access to a cluster."""

from pathlib import Path
import shutil
import subprocess

import pytest


TOOL = Path(__file__).resolve().parents[1]

_CHECK = r"""
set -eu
if ((BASH_VERSINFO[0] < 4)); then exit 77; fi
source ./common.sh
source ./var_handler.sh
source ./k8s_handler.sh
CMD=up
declare -A DEPLOY_VARS=([CLUSTER_TYPE]=k8s [NAMESPACE]=zgs [RENDER_ONLY]="$1"
                        [NODE_PORT_RANGE_START]=30411 [NODE_PORT_RANGE_END]=30420
                        [WEB_NODE_PORT]="$2")
netstat() { :; }
kubectl() {
    echo "$*" >> calls
    if [[ "$*" == *kube-system* ]]; then
        echo 10.42.0.10
    else
        echo '{"items":[
            {"metadata":{"namespace":"other","name":"demo"},"spec":{"ports":[{"nodePort":30411}]}},
            {"metadata":{"namespace":"zgs","name":"jiuwenswarm-web-nodeport"},"spec":{"ports":[{"nodePort":32123}]}}
        ]}'
    fi
}
resolve_manager_web_resolver
echo "resolver=${DEPLOY_VARS[MANAGER_WEB_RESOLVER]}"
ensure_node_port WEB_NODE_PORT jiuwenswarm-web-nodeport
echo "port=${DEPLOY_VARS[WEB_NODE_PORT]}"
"""


@pytest.mark.parametrize("render_only,configured,expected", [
    ("true", "30411", "30411"),
    ("true", "", "30411"),
    ("false", "", "32123"),
    ("false", "30411", None),
])
def test_cluster_lookups(tmp_path, render_only, configured, expected):
    bash = shutil.which("bash")
    if not bash or (render_only == "false" and not shutil.which("yq")):
        pytest.skip("requires Bash and, for live-mode fixtures, yq v4")
    for name in ("common.sh", "var_handler.sh", "k8s_handler.sh"):
        (tmp_path / name).write_bytes((TOOL / name).read_bytes().replace(b"\r\n", b"\n"))
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-c", _CHECK, "check", render_only, configured],
        cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=20,
    )
    if result.returncode == 77:
        pytest.skip("requires Bash 4 or later")
    calls = tmp_path / "calls"
    if render_only == "true":
        assert not calls.exists(), calls.read_text(encoding="utf-8")
        assert any(line.startswith("resolver=") and line != "resolver=" for line in result.stdout.splitlines())
    else:
        queries = calls.read_text(encoding="utf-8")
        assert "get svc -n kube-system" in queries
        assert "get svc --all-namespaces" in queries
        assert "resolver=10.42.0.10" in result.stdout.splitlines()
    if expected is None:
        assert result.returncode == 1 and "WEB_NODE_PORT=30411" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert f"port={expected}" in result.stdout.splitlines()
