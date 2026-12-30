"""Check the database defaults that operators copy from the deployment example."""

import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_BASH = shutil.which("bash")
_MODULES = ("gateway", "web", "runtime", "identity", "manager")


@pytest.mark.skipif(not _BASH, reason="requires Bash")
@pytest.mark.parametrize("db_type", ["mysql", "mariadb", "postgresql"])
@pytest.mark.parametrize("namespace", ["team-blue", "team-green"])
def test_module_db_defaults_from_example(db_type, namespace):
    script = r"""
set -eu
if (( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] < 403 )); then exit 77; fi
source ./envfile_handler.sh
source ./var_handler.sh
declare -A DEPLOY_VARS=()
read_env_from_file .env.example DEPLOY_VARS
for module in "${@:3}"; do
    # Resolving a missing key would hide its removal from the example.
    : "${DEPLOY_VARS[${module^^}_DB_NAME]?}" "${DEPLOY_VARS[${module^^}_PG_SCHEMA]?}"
done
DEPLOY_VARS[DB_TYPE]=$1
DEPLOY_VARS[NAMESPACE]=$2
DEPLOY_VARS[DB_USER]=demo
DEPLOY_VARS[DB_ROOT_PASSWORD]=demo
resolve_module_db_vars
for module in "${@:3}"; do
    printf '%s|%s\n' "${DEPLOY_VARS[${module^^}_DB_NAME]}" "${DEPLOY_VARS[${module^^}_PG_SCHEMA]}"
done
"""
    result = subprocess.run(
        [_BASH, "-c", script, "bash", db_type, namespace, *_MODULES],
        cwd=_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    if result.returncode == 77:
        pytest.skip("requires Bash 4.3 or later")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"{name}|{namespace}" if db_type == "postgresql" else f"{name}_{namespace}|"
        for name in _MODULES
    ]
