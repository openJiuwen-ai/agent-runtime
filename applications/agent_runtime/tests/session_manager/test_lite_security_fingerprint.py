# coding: utf-8
"""Lite/OCP 专用安全字段：旧指纹兼容、A/B 指纹变化、旧行水合与非法缓存显式失败。"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent_runtime.containers import (
    canonical_container,
    normalize_container,
)
from agent_runtime.config import LiteSecurityApproval
from agent_runtime.errors import InvalidParams
from agent_runtime.resource_manager.lite_security import verify_lite_security
from agent_runtime.session_manager.container_spec import (
    build_canonical,
    canonical_volumes,
    container_row_from_spec,
    container_spec_from_row,
    parse_container_spec,
)
from agent_runtime.session_manager.models import Template

TYPE = "jiuwenbox_lite_selinux.process"
PROFILE = "jiuwenbox-lite-seccomp.json"
POLICY_PATH = (
    "/app/jiuwenswarm/jiuwenbox/src/jiuwenbox/configs/lite-policy.yaml")


def _base_template(**overrides) -> Template:
    kwargs = dict(
        template_id="t",
        main_container={"image": "agentserver:1"},
        sidecars=[{"name": "jiuwenbox", "image": "box:1"}],
    )
    kwargs.update(overrides)
    return Template(**kwargs)


def test_old_fixture_deploy_hash_is_unchanged():
    """固定修改前基线 hash（e90513b0），未启用新字段时不得误日落。"""
    template = _base_template()
    assert template.deploy_ver() == "5d7965bde6e30b1c"


def test_missing_none_and_explicit_none_fields_have_same_hash():
    explicit_none = deepcopy(_base_template().deploy_subset())
    for container in [explicit_none["main_container"],
                      *explicit_none["sidecars"]]:
        container["security_context"]["selinux_type"] = None
        container["security_context"]["seccomp_localhost_profile"] = None
    template = Template(
        template_id="t",
        main_container=explicit_none["main_container"],
        sidecars=explicit_none["sidecars"],
    )
    assert template.deploy_ver() == "5d7965bde6e30b1c"
    assert _base_template().deploy_ver() == template.deploy_ver()


def test_approved_fields_change_hash_and_do_not_mutate_source():
    source = _base_template()
    before = deepcopy(source.deploy_subset())
    a_side = deepcopy(source.sidecars[0])
    a_side["security_context"]["selinux_type"] = TYPE
    a = _base_template(sidecars=[a_side])
    assert a.deploy_ver() != source.deploy_ver()
    assert source.deploy_subset() == before  # 源对象不被投影修改

    b_side = deepcopy(a_side)
    b_side["security_context"]["seccomp_unconfined"] = False
    b_side["security_context"]["seccomp_localhost_profile"] = PROFILE
    b = _base_template(sidecars=[b_side])
    assert b.deploy_ver() != a.deploy_ver()
    assert b.deploy_ver() != source.deploy_ver()


def _row_with_secctx(secctx: dict | None):
    base = {}
    for name in (
        "container_id", "name", "image", "image_pull_policy", "ports", "env",
        "env_from", "resources", "volume_mounts", "security_context",
        "command", "args", "readiness_probe", "reserve1",
    ):
        base[name] = None
    base.update(container_id="c", name="jiuwenbox", image="box:1",
                image_pull_policy="IfNotPresent", env={},
                security_context=secctx)
    return SimpleNamespace(**base)


def test_old_row_missing_new_keys_defaults_none_and_new_values_roundtrip():
    restored = container_spec_from_row(_row_with_secctx({
        "privileged": False, "run_as_non_root": True,
        "allow_privilege_escalation": False,
        "capabilities_add": [], "capabilities_drop": ["ALL"],
        "seccomp_unconfined": True, "apparmor_unconfined": True,
    }))
    sec = restored["security_context"]
    assert sec["selinux_type"] is None
    assert sec["seccomp_localhost_profile"] is None

    wire = {
        "container_id": "c-jiuwenbox", "name": "jiuwenbox", "image": "box:1",
        "env": [{"name": "JIUWENBOX_POLICY_PATH", "value": POLICY_PATH}],
        "securityContext": {
            "runAsNonRoot": True, "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "seLinuxOptions": {"type": TYPE},
            "seccompProfile": {"type": "Localhost",
                               "localhostProfile": PROFILE},
        },
    }
    spec = parse_container_spec(wire, "containers[1]", role="sidecar")
    row = container_row_from_spec(spec)
    restored2 = container_spec_from_row(SimpleNamespace(**row))
    cont = build_canonical(restored2, canonical_volumes([], "volumes"),
                           "c", role="sidecar")
    assert cont["security_context"]["selinux_type"] == TYPE
    assert cont["security_context"]["seccomp_localhost_profile"] == PROFILE
    assert cont["security_context"]["seccomp_unconfined"] is False


def test_full_roundtrip_json_db_restore_normalize_runtime_check():
    """JSON 解析→DB 行→读取恢复→规范化→Runtime 安全校验：新增字段全程不丢。"""
    image = "box:1"
    wire = {
        "container_id": "c-jiuwenbox", "name": "jiuwenbox", "image": image,
        "env": [
            {"name": "JIUWENBOX_POLICY_PATH", "value": POLICY_PATH},
            {"name": "JIUWENBOX_LISTEN", "value": "http://0.0.0.0:8321"},
        ],
        "securityContext": {
            "runAsNonRoot": True, "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "seLinuxOptions": {"type": TYPE},
            "seccompProfile": {"type": "Localhost",
                               "localhostProfile": PROFILE},
        },
    }
    # 1) JSON 解析
    parsed = parse_container_spec(wire, "containers[1]", role="sidecar")
    assert parsed["security_context"]["run_as_non_root"] is True
    assert parsed["security_context"]["allow_privilege_escalation"] is False
    # 2) 写入数据库记录
    row = container_row_from_spec(parsed)
    assert row["security_context"]["run_as_non_root"] is True
    assert row["security_context"]["allow_privilege_escalation"] is False
    # 3) 读取恢复（P0: from_row 曾丢字段，导致 Full 模式安全校验失败）
    restored = container_spec_from_row(SimpleNamespace(**row))
    assert restored["security_context"]["run_as_non_root"] is True
    assert restored["security_context"]["allow_privilege_escalation"] is False
    assert restored == parsed
    # 4) 规范化
    box = build_canonical(restored, canonical_volumes([], "volumes"),
                          "c", role="sidecar")
    box = normalize_container(box, role="sidecar")
    assert box["security_context"]["run_as_non_root"] is True
    assert box["security_context"]["allow_privilege_escalation"] is False
    # 5) Runtime 安全校验
    approval = LiteSecurityApproval(
        selinux_type=TYPE, approved_image=image,
        seccomp_localhost_profile=PROFILE)
    pod_spec = {
        "namespace": "zgs", "pod_labels": {}, "ready_timeout": 300,
        "ready_poll_interval": 2,
        "main_container": {"name": "agent", "image": "agentserver:1"},
        "sidecars": [box],
    }
    verify_lite_security(pod_spec, approval, "zgs")


def test_illegal_cached_lite_sidecar_raises_instead_of_silent_drop():
    bad = {
        "name": "jiuwenbox", "image": "box:1",
        "security_context": {"selinux_type": "container_t"},
    }
    with pytest.raises(InvalidParams):
        normalize_container(bad, role="sidecar")
    both_seccomp = {
        "name": "jiuwenbox", "image": "box:1",
        "security_context": {
            "selinux_type": TYPE, "seccomp_unconfined": True,
            "seccomp_localhost_profile": PROFILE,
        },
    }
    with pytest.raises(InvalidParams, match="conflicts with seccomp_unconfined"):
        normalize_container(both_seccomp, role="sidecar")
    # 普通旧坏数据仍按宽容策略丢弃
    assert normalize_container({"name": "box", "image": "x",
                                "security_context": {"privileged": "yes"}},
                               role="sidecar") is None


def test_row_projection_omits_none_fields_but_keeps_values():
    wire = {
        "container_id": "c-jiuwenbox", "name": "jiuwenbox", "image": "box:1",
        "env": [{"name": "JIUWENBOX_POLICY_PATH", "value": POLICY_PATH}],
        "securityContext": {"seLinuxOptions": {"type": TYPE},
                            "seccompProfile": {"type": "Unconfined"}},
    }
    spec = parse_container_spec(wire, "containers[1]", role="sidecar")
    row = container_row_from_spec(spec)
    assert row["security_context"]["selinux_type"] == TYPE
    assert "seccomp_localhost_profile" not in row["security_context"]

    old = parse_container_spec({
        "container_id": "c-old", "name": "box", "image": "x:1",
        "securityContext": {"seccompProfile": {"type": "Unconfined"}},
    }, "containers[1]", role="sidecar")
    old_row = container_row_from_spec(old)
    assert "selinux_type" not in old_row["security_context"]
    assert "seccomp_localhost_profile" not in old_row["security_context"]
