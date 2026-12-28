"""Exercise runtime default imports with an offline Kubernetes service catalog."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

DEPLOY_DIR = Path(__file__).resolve().parents[1]
PROBE = r"""
source ./deploy.sh
set -eu
KCTL_NS=team-a
TARGETS=(runtime)
DEPLOY_VARS[NAMESPACE]=$KCTL_NS
DEPLOY_VARS[CLUSTER_TYPE]=k8s
DEPLOY_VARS[ENABLE_EXTERNAL_DB]=false
DEPLOY_VARS[ENABLE_EXTERNAL_OBS]=true
DEPLOY_VARS[DB_TYPE]=$1
DEPLOY_VARS[DB_ROOT_PASSWORD]=""
DEPLOY_VARS[DB_HOST]="$1-headless.default"
DEPLOY_VARS[DB_PORT]=3306
if [[ "$1" == postgresql ]]; then DEPLOY_VARS[DB_PORT]=5432; fi
scenario=$2

kctl_http() {
    if [[ "$scenario" == shared && "$2" == */namespaces/team-a/* ]]; then
        echo 404
    else
        echo 200
    fi
}
kubectl() {
    case "$2" in
        svc)
            [[ "$3" == "${DEPLOY_VARS[DB_TYPE]}-nodeport" ]] || return 1
            local port
            case "$5" in
                default) port=31500 ;;
                team-a) [[ "$scenario" != pod ]] || return 1; port=31400 ;;
                *) return 1 ;;
            esac
            printf '{"spec":{"ports":[{"nodePort":%s}]}}' "$port" ;;
        nodes) echo 192.0.2.1 ;;
        pods) [[ "$4" == team-a ]] && echo mariadb-0 ;;
        *) return 1 ;;
    esac
}
_defaults_tcp_ok() { [[ "$1" == 192.0.2.1 ]]; }
_defaults_local_sql_client() { return 0; }

resolve_base_svc_ns
prepare_manager_defaults_db_vars
resolve_builtin_svc_locations
resolve_defaults_endpoint
echo "${DEPLOY_VARS[DB_HOST]} $DEFAULTS_MODE ${DEFAULTS_PORT:-$DEFAULTS_POD_NS/$DEFAULTS_POD}"
"""


@pytest.mark.parametrize(
    "db, scenario, expected",
    [
        ("mariadb", "both", "mariadb-headless.team-a direct 31400"),
        ("mysql", "both", "mysql-headless.team-a direct 31400"),
        ("postgresql", "both", "postgresql-headless.team-a direct 31400"),
        ("mariadb", "shared", "mariadb-headless.default direct 31500"),
        ("mariadb", "pod", "mariadb-headless.team-a exec team-a/mariadb-0"),
    ],
)
def test_defaults_endpoint_uses_selected_database(tmp_path, db, scenario, expected):
    bash = shutil.which("bash")
    if not bash or not shutil.which("yq"):
        pytest.skip("requires bash and yq v4")
    result = subprocess.run(
        [bash, "-s", "--", db, scenario],
        input=PROBE,
        cwd=DEPLOY_DIR,
        env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]},
        text=True,
        capture_output=True,
        timeout=15,
        check=True,
    )
    assert result.stdout.strip().splitlines()[-1] == expected
