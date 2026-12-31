"""Exercise the deployment configuration reader with LF and CRLF inputs."""

import shutil
import subprocess
from pathlib import Path

import pytest

_DEPLOY_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
@pytest.mark.parametrize("final_newline", [True, False])
def test_env_line_endings(tmp_path, newline, final_newline):
    env_file = tmp_path / ".env.custom"
    lines = [
        b"# deployment",
        b"NAMESPACE=office-ee",
        b"REDIS_MODE=standalone",
        b'LABEL="two',
        b'lines"',
        b"OPTIONAL=",
        b"NOTE=retain spaces  ",
    ]
    env_file.write_bytes(newline.join(lines) + (newline if final_newline else b""))

    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash not available")

    result = subprocess.run(
        [
            bash,
            "-c",
            r"""
            if (( BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 3) )); then exit 77; fi
            set -e
            source ./common.sh
            source ./global_vars.sh
            source ./envfile_handler.sh
            source ./var_handler.sh
            read_env_from_file "$1" DEPLOY_VARS
            check_namespace_var
            for key in NAMESPACE REDIS_MODE LABEL OPTIONAL NOTE; do
                printf '%s\0' "${DEPLOY_VARS[$key]?}"
            done
            """,
            "bash",
            str(env_file),
        ],
        cwd=_DEPLOY_DIR,
        capture_output=True,
        check=False,
        timeout=10,
    )

    if result.returncode == 77:
        pytest.skip("bash < 4.3, nameref not supported")
    assert result.returncode == 0, result.stderr
    assert result.stdout.split(b"\0") == [
        b"office-ee",
        b"standalone",
        b"two\nlines",
        b"",
        b"retain spaces  ",
        b"",
    ]
