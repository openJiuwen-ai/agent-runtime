# coding: utf-8
"""真实 kubernetes_asyncio SDK 序列化测试（无网络请求）。

确保 V1SELinuxOptions / V1SeccompProfile(Localhost) 的 JSON 字段名与位置
（seLinuxOptions.type / seccompProfile.localhostProfile）由真实模型生成。
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from kubernetes_asyncio import client as k

from agent_runtime.config import LiteSecurityApproval
from agent_runtime.resource_manager.k8s import RealK8sPodClient

TYPE = "jiuwenbox_lite_selinux.process"
PROFILE = "jiuwenbox-lite-seccomp.json"
IMAGE = "sandbox:0.0.1@sha256:abcd"
POLICY_PATH = (
    "/app/jiuwenswarm/jiuwenbox/src/jiuwenbox/configs/lite-policy.yaml")


def _security_context(local: bool) -> dict:
    return {
        "privileged": False,
        "run_as_non_root": True,
        "allow_privilege_escalation": False,
        "capabilities_add": [],
        "capabilities_drop": ["ALL"],
        "seccomp_unconfined": not local,
        "apparmor_unconfined": True,
        "selinux_type": TYPE,
        "seccomp_localhost_profile": PROFILE if local else None,
    }


def _pod_spec(local: bool) -> dict:
    return {
        "namespace": "",
        "pod_labels": {},
        "ready_timeout": 300,
        "ready_poll_interval": 2,
        "main_container": {"name": "agent", "image": "agentserver:1"},
        "sidecars": [{
            "name": "jiuwenbox",
            "image": IMAGE,
            "env": {
                "JIUWENBOX_LISTEN": "http://0.0.0.0:8321",
                "JIUWENSWARM_DATA_DIR": "/home/app/.jiuwenswarm",
                "JIUWENBOX_POLICY_PATH": POLICY_PATH,
                "TZ": "Asia/Shanghai",
            },
            "empty_dir_mounts": [{
                "volume_name": "jiuwenswarm-home",
                "mount_path": "/home/app/.jiuwenswarm",
                "read_only": False,
            }],
            "security_context": _security_context(local),
        }],
    }


def test_real_sdk_model_attribute_maps():
    assert k.V1SecurityContext.attribute_map["se_linux_options"] == "seLinuxOptions"
    assert k.V1SeccompProfile.attribute_map["localhost_profile"] == "localhostProfile"
    assert k.V1SELinuxOptions.attribute_map["type"] == "type"
    ctx = k.V1SecurityContext(
        se_linux_options=k.V1SELinuxOptions(type=TYPE),
        seccomp_profile=k.V1SeccompProfile(
            type="Localhost", localhost_profile=PROFILE),
    )
    assert ctx.se_linux_options.type == TYPE
    assert ctx.seccomp_profile.type == "Localhost"
    assert ctx.seccomp_profile.localhost_profile == PROFILE


@pytest.mark.asyncio
@pytest.mark.parametrize("local", [False, True])
async def test_build_pod_body_real_sdk_serializes_lite_security(local):
    approval = LiteSecurityApproval(
        selinux_type=TYPE,
        approved_image=IMAGE,
        seccomp_localhost_profile=PROFILE if local else None,
    )
    renderer = RealK8sPodClient(
        default_namespace="zgs", lite_security=approval)
    with patch.object(renderer, "_client", k):
        pod = renderer.build_pod_body("pod-sdk-1", _pod_spec(local))
    async with k.ApiClient() as api:
        wire = api.sanitize_for_serialization(pod)

    by_name = {c["name"]: c for c in wire["spec"]["containers"]}
    assert set(by_name) == {"agent", "jiuwenbox"}
    main_sc = by_name["agent"].get("securityContext") or {}
    box_sc = by_name["jiuwenbox"]["securityContext"]
    assert box_sc["seLinuxOptions"] == {"type": TYPE}
    if local:
        assert box_sc["seccompProfile"] == {
            "type": "Localhost", "localhostProfile": PROFILE}
    else:
        assert box_sc["seccompProfile"] == {"type": "Unconfined"}
    assert "seLinuxOptions" not in main_sc
    assert "localhostProfile" not in (main_sc.get("seccompProfile") or {})
    # Pod 级 securityContext 不带任何新字段
    pod_sc = wire["spec"].get("securityContext") or {}
    assert "seLinuxOptions" not in pod_sc
    assert "seccompProfile" not in pod_sc
    # Lite sidecar stays rootless.
    assert box_sc["runAsNonRoot"] is True
    assert box_sc["allowPrivilegeEscalation"] is False
    assert set(box_sc["capabilities"].get("add") or []) == set()
    assert set(box_sc["capabilities"]["drop"]) == {"ALL"}
    assert box_sc.get("privileged") is not True


@pytest.mark.asyncio
async def test_build_pod_body_real_sdk_without_approval_has_no_new_fields():
    renderer = RealK8sPodClient(default_namespace="zgs")
    spec = _pod_spec(False)
    side = spec["sidecars"][0]
    side["security_context"] = {
        "privileged": False, "run_as_non_root": True,
        "allow_privilege_escalation": False,
        "capabilities_add": [], "capabilities_drop": ["ALL"],
        "seccomp_unconfined": True, "apparmor_unconfined": True,
    }
    with patch.object(renderer, "_client", k):
        pod = renderer.build_pod_body("pod-sdk-2", spec)
    async with k.ApiClient() as api:
        wire = api.sanitize_for_serialization(pod)
    box_sc = {c["name"]: c for c in wire["spec"]["containers"]}["jiuwenbox"]["securityContext"]
    assert "seLinuxOptions" not in box_sc
    assert box_sc["seccompProfile"] == {"type": "Unconfined"}
