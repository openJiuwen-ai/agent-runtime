"""Exercise the User Web manifest and the patch applied to existing OpenShift deployments."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_RENDER = Path(__file__).resolve().with_name("render_web_timeout.sh")
_KEY = "WEB_REQUEST_TIMEOUT_SECONDS"
_TOOL_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"


@pytest.mark.skipif(
    not all(shutil.which(cmd, path=_TOOL_PATH) for cmd in ("bash", "yq", "jq")),
    reason="deployment tools required",
)
@pytest.mark.parametrize(("custom", "expected"), [(None, "60"), ("", ""), ("15", "15"), ("90", "90")])
def test_web_timeout_in_manifest_and_upgrade_patch(tmp_path, custom, expected):
    env_file = tmp_path / ".env.custom"
    env_file.write_text(f"{_KEY}={custom}\n" if custom is not None else "", encoding="utf-8")
    result = subprocess.run(
        [str(_RENDER), str(tmp_path)],
        env={"PATH": _TOOL_PATH, "LC_ALL": "C"},
        timeout=30,
    )
    if result.returncode == 77:
        pytest.skip("the deployment tool requires Bash 4.3 or later")
    result.check_returncode()
    for file in ("rendered.json", "patch.json"):
        pod = json.loads((tmp_path / file).read_text(encoding="utf-8"))["spec"]["template"]["spec"]
        web = next(container for container in pod["containers"] if container["name"] == "web")
        settings = [entry for entry in web["env"] if entry["name"] == _KEY]
        assert len(settings) == 1
        # An explicit empty string clears the previous value on strategic merge.
        if file == "patch.json":
            assert settings[0]["value"] == expected
        else:
            assert settings[0].get("value", "") == expected
