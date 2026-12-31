"""Exercise shared dependency selection without a live cluster."""

import shutil
import subprocess
from pathlib import Path

import pytest

_DEPLOY_DIR = Path(__file__).resolve().parents[1]


def _plan(secret_code, redis_code):
    return subprocess.run(
        [
            shutil.which("bash") or "bash",
            "-c",
            r"""
            set -e
            source ./common.sh
            source ./global_vars.sh
            source ./component_handler.sh
            source ./deploy_handler.sh
            TARGETS=(runtime)
            DEPLOY_VARS[AGENT_MEMORY_IMAGE]=""
            DEPLOY_VARS[ENABLE_EXTERNAL_REDIS]=false
            secret_code=$1
            redis_code=$2
            component_probe_code() {
                case "$1" in
                    secret) echo "$secret_code" ;;
                    redis) echo "$redis_code" ;;
                    *) return 1 ;;
                esac
            }
            resolve_targets
            printf 'plan=%s\n' "${TARGETS[*]}"
            """,
            "bash",
            secret_code,
            redis_code,
        ],
        cwd=_DEPLOY_DIR,
        capture_output=True,
        check=False,
        timeout=10,
    )


@pytest.mark.parametrize(
    ("secret", "redis", "plan"),
    [
        ("200", "200", b"runtime"),
        ("200", "404", b"redis runtime"),
        ("404", "200", b"secret runtime"),
        ("404", "404", b"secret redis runtime"),
    ],
)
def test_only_missing_dependencies_are_added(secret, redis, plan):
    result = _plan(secret, redis)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == b"plan=" + plan


@pytest.mark.parametrize(
    ("secret", "redis", "code"),
    [("200", "503", "503"), ("403", "200", "403"), ("404", "000", "000")],
)
def test_probe_error_aborts_deployment(secret, redis, code):
    result = _plan(secret, redis)
    assert result.returncode != 0
    assert code.encode() in result.stderr
    assert b"plan=" not in result.stdout
