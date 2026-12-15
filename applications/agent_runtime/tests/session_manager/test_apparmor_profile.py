# coding: utf-8
"""具名 AppArmor profile 端到端回归测试（开发副本，独立文件）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_runtime.containers import canonical_container
from agent_runtime.errors import InvalidParams
from agent_runtime.session_manager.container_spec import (
    SIDECAR_ROLE,
    build_canonical,
    container_row_from_spec,
    container_spec_from_row,
    parse_container_spec,
)

LITE_SC = {
    "runAsUser": 0, "runAsGroup": 0,
    "capabilities": {"add": ["SETUID", "SETGID", "SETFCAP"]},
    "seccompProfile": {"type": "Unconfined"},
    "appArmorProfile": {"type": "Localhost", "localhostProfile": "jiuwenbox-lite"},
}


def _parse(sc):
    return parse_container_spec(
        {"container_id": "c-box", "name": "box", "image": "i:1",
         "securityContext": sc}, "sidecar", role=SIDECAR_ROLE)


def test_t01_localhost_profile_parsed():
    sec = _parse(LITE_SC)["security_context"]
    assert sec["apparmor_profile"] == "jiuwenbox-lite"
    assert sec["seccomp_unconfined"] is True


def test_t01_full_unconfined_still_parsed():
    sec = _parse({"appArmorProfile": {"type": "Unconfined"}})["security_context"]
    assert sec["apparmor_unconfined"] is True
    assert "apparmor_profile" not in sec


@pytest.mark.parametrize("bad,match", [
    ({"appArmorProfile": {"type": "Localhost"}}, r"localhostProfile"),
    ({"appArmorProfile": {"type": "Localhost", "localhostProfile": ""}}, r"non-empty"),
    ({"appArmorProfile": {"type": "Localhost", "localhostProfile": "n", "extra": 1}}, r"exactly key"),
    ({"appArmorProfile": {"type": "Unconfined", "localhostProfile": "n"}}, r"exactly key"),
    ({"appArmorProfile": {"type": "Bogus"}}, r"exactly key"),
    ({"seccompProfile": {"type": "Localhost", "localhostProfile": "n"}}, r"exactly key"),
])
def test_t01_invalid_rejected(bad, match):
    with pytest.raises(InvalidParams, match=match):
        _parse(bad)


def test_t01_canonical_keeps_profile():
    spec = _parse(LITE_SC)
    canonical = canonical_container(
        {"name": "box", "image": "i:1", "security_context": spec["security_context"]},
        "sidecar", role=SIDECAR_ROLE)
    assert canonical["security_context"]["apparmor_profile"] == "jiuwenbox-lite"


def test_t01_roundtrip_through_row():
    spec = _parse(LITE_SC)
    row = container_row_from_spec(spec)
    restored = container_spec_from_row(SimpleNamespace(**row))
    assert restored["security_context"]["apparmor_profile"] == "jiuwenbox-lite"


def test_t02_old_config_golden_unchanged():
    """旧配置规范形仍是 7 键，无 apparmor_profile。"""
    spec = _parse({"appArmorProfile": {"type": "Unconfined"}})
    row = container_row_from_spec(spec)
    restored = container_spec_from_row(SimpleNamespace(**row))
    assert set(restored["security_context"]) == {
        "run_as_user", "run_as_group", "privileged", "capabilities_add",
        "capabilities_drop", "seccomp_unconfined", "apparmor_unconfined"}


def test_t01_conflict_rejected():
    spec = _parse(LITE_SC)
    sc = dict(spec["security_context"])
    sc["apparmor_unconfined"] = True
    with pytest.raises(InvalidParams, match="cannot set both"):
        canonical_container(
            {"name": "box", "image": "i:1", "security_context": sc},
            "sidecar", role=SIDECAR_ROLE)


def test_a1_from_row_rejects_bad_name():
    """读回空串/带前缀/冲突时报错并点名容器，不静默丢弃。"""
    base = {"name": "box", "container_id": "c-box"}
    for bad in ("", "   ", "localhost/jiuwenbox-lite", 123):
        row = dict(base, security_context={"apparmor_profile": bad})
        with pytest.raises(InvalidParams):
            container_spec_from_row(SimpleNamespace(**row))
    conflict = dict(base, security_context={
        "apparmor_unconfined": True, "apparmor_profile": "jiuwenbox-lite"})
    with pytest.raises(InvalidParams, match="cannot set both"):
        container_spec_from_row(SimpleNamespace(**conflict))


@pytest.mark.parametrize("key", ["appArmorProfile", "seccompProfile"])
def test_t01_profile_type_not_string_rejected(key):
    """type=[] 必须在查表前按契约报错，不能泄漏 TypeError。"""
    with pytest.raises(InvalidParams, match="type must be (a string|one of)"):
        _parse({key: {"type": []}})


def test_a1_entry_rejects_prefixed_name():
    with pytest.raises(InvalidParams, match="bare profile name"):
        _parse({"appArmorProfile": {
            "type": "Localhost", "localhostProfile": "localhost/jiuwenbox-lite"}})


def test_a2_normalize_pod_spec_keeps_profile():
    """第二次规范化(normalize_pod_spec)必须保留可选键——A2 丢名回归。"""
    from agent_runtime.containers import normalize_pod_spec
    spec = {"main_container": {
        "name": "agent", "image": "a:1", "security_context": {}},
        "namespace": "default",
        "sidecars": [{
            "name": "jiuwenbox", "image": "j:1",
            "security_context": {
                "apparmor_profile": "jiuwenbox-lite",
                "apparmor_unconfined": False,
            },
        }],
    }
    out = normalize_pod_spec(spec)
    assert out["sidecars"][0]["security_context"]["apparmor_profile"] == "jiuwenbox-lite"
