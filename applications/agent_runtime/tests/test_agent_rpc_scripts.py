"""Check the real-image script contract without touching a cluster or Redis."""

import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml


@pytest.fixture
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import agent_rpc_secret
    import e2e_hld_acceptance
    import load_test
    return agent_rpc_secret, e2e_hld_acceptance, load_test


def test_real_image_uses_secret_references(scripts, monkeypatch):
    auth, e2e, load = scripts
    env = {"AGENT_HTTP_ENABLED": "true", "AGENT_HTTP_PORT": "8086", "AGENT_HTTP_HOST": "0.0.0.0"}
    ref = {"secretRef": {"name": auth.NAME}}
    assert "envFrom" not in e2e.main_container("stub")
    assert "envFrom" not in load.main_container("stub", "stub", "/health", None)
    monkeypatch.setattr(e2e, "AGENT_ENV", env)
    other = {"configMapRef": {"name": "other"}}
    assert e2e.main_container("real", envFrom=[other])["envFrom"] == [other, ref]
    assert load.main_container("real", "image", "/health", env)["envFrom"] == [ref]
    _, sts = yaml.safe_load_all(e2e.rt_sts_manifest())
    container = sts["spec"]["template"]["spec"]["containers"][0]
    assert container["envFrom"] == [ref]
    assert container["env"] == e2e.main_container("real")["env"]
    with pytest.raises(ValueError):
        auth.needs_rpc_secret({auth.KEY: "invalid"})


def test_script_secret_create_and_reuse(scripts, monkeypatch):
    auth, _, _ = scripts
    stored = {}
    created = []

    def create(cmd, **kwargs):
        manifest = json.loads(kwargs["input"])
        name = manifest["metadata"]["name"]
        key = auth.TOKEN_KEY if name == auth.TOKEN_NAME else auth.KEY
        assert list(manifest["stringData"]) == [key]
        value = manifest["stringData"][key]
        assert value not in str(cmd)
        created.append(name)
        stored[name] = {key: base64.b64encode(value.encode()).decode()}

    def read(cmd, **kwargs):
        name = cmd[cmd.index("secret") + 1]
        return json.dumps({"data": stored[name]}).encode() if name in stored else b""

    monkeypatch.setattr(auth, "subprocess", SimpleNamespace(run=create, check_output=read))
    auth.ensure_rpc_secret("test")
    assert created == [auth.TOKEN_NAME, auth.NAME]
    token = base64.b64decode(stored[auth.TOKEN_NAME][auth.TOKEN_KEY])
    assert base64.b64decode(stored[auth.NAME][auth.KEY]).decode() == hashlib.sha256(token).hexdigest()
    auth.ensure_rpc_secret("test")
    assert len(created) == 2

    for name, key, value in (
        (auth.TOKEN_NAME, auth.TOKEN_KEY, "invalid"),
        (auth.TOKEN_NAME, auth.TOKEN_KEY, base64.b64encode(b"short").decode()),
        (auth.NAME, auth.KEY, "invalid"),
        (auth.NAME, auth.KEY, base64.b64encode(b"0" * 64).decode()),
    ):
        with monkeypatch.context() as patch:
            patch.setitem(stored[name], key, value)
            with pytest.raises(RuntimeError):
                auth.ensure_rpc_secret("test")
    assert len(created) == 2
