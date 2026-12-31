# coding: utf-8
"""foundation 配置契约校验（Manager / Runtime 共用，issue #203）。"""

from __future__ import annotations

import pytest

from openjiuwen_runtime.foundation.config_contract.container_spec import (
    parse_container_spec,
)
from openjiuwen_runtime.foundation.config_contract.errors import (
    ConfigContractError,
    set_error_factory,
)
from openjiuwen_runtime.foundation.config_contract.validate import (
    format_validation_errors,
    validate_service_config_payload,
)


def _main_container(**overrides) -> dict:
    container = {
        "container_id": "c-main",
        "name": "agent",
        "image": "agentserver:1.0",
    }
    container.update(overrides)
    return container


def _payload(container: dict, template: dict | None = None) -> dict:
    return {
        "containers": [container],
        "templates": [template or {
            "template_id": "tpl-1",
            "main_container_id": "c-main",
        }],
        "scopes": [],
    }


def test_valid_payload_passes():
    payload = _payload(
        _main_container(volumeMounts=[{"name": "data", "mountPath": "/data"}]),
        {
            "template_id": "tpl-1",
            "main_container_id": "c-main",
            "volumes": [{"name": "data", "hostPath": {"path": "/tmp/data"}}],
        },
    )
    assert validate_service_config_payload(payload) == []


def test_undefined_volume_mount_is_reported_with_template_path():
    """容器 volumeMounts 引用了模板未定义的卷 → 校验失败（issue #203 回归）。"""
    errors = validate_service_config_payload(
        _payload(_main_container(
            volumeMounts=[{"name": "data", "mountPath": "/data"}]))
    )
    text = format_validation_errors(errors)
    assert "not defined in the template volumes" in text
    assert any(item["path"].startswith("templates[") for item in errors)


def test_aggregates_multiple_errors():
    payload = _payload(
        _main_container(env=[{"name": "A", "value": "1"},
                             {"name": "A", "value": "2"}]),
        {"template_id": "tpl-1", "main_container_id": "c-main",
         "scope_concurrency": 0},
    )
    errors = validate_service_config_payload(payload)
    text = format_validation_errors(errors)
    assert "duplicates an earlier env entry" in text
    assert "policy fields invalid" in text
    assert len(errors) >= 2


def test_legacy_inline_template_keys_are_rejected():
    errors = validate_service_config_payload(
        _payload(_main_container(), {
            "template_id": "tpl-1",
            "main_container_id": "c-main",
            "agent_image": "legacy:1",
        })
    )
    assert any("mixes container references" in item["message"] for item in errors)


def test_error_factory_injection_switches_exception_type():
    class _Boom(Exception):
        pass

    set_error_factory(_Boom)
    try:
        with pytest.raises(_Boom):
            parse_container_spec({}, "containers[0]", role="main")
    finally:
        set_error_factory(ConfigContractError)


# ---- Lite/OCP 专用安全字段（seLinuxOptions.type / Localhost seccomp） ----

TYPE = "jiuwenbox_lite_selinux.process"
PROFILE = "jiuwenbox-lite-seccomp.json"
POLICY_PATH = (
    "/app/jiuwenswarm/jiuwenbox/src/jiuwenbox/configs/lite-policy.yaml")


def _lite_container(**overrides) -> dict:
    container = {
        "container_id": "c-jiuwenbox",
        "name": "jiuwenbox",
        "image": "sandbox:0.0.1@sha256:aaaa",
        "env": [{"name": "JIUWENBOX_POLICY_PATH", "value": POLICY_PATH}],
        "securityContext": {
            "runAsUser": 0,
            "runAsGroup": 0,
            "capabilities": {"add": ["SETUID", "SETGID", "SETFCAP"]},
            "seccompProfile": {"type": "Unconfined"},
            "seLinuxOptions": {"type": TYPE},
        },
    }
    container.update(overrides)
    return container


def _lite_payload(container: dict | None = None, *, template=None) -> dict:
    return {
        "containers": [
            {"container_id": "c-main", "name": "agent", "image": "agent:1"},
            container if container is not None else _lite_container(),
        ],
        "templates": [template or {
            "template_id": "tpl-1",
            "main_container_id": "c-main",
            "sidecar_container_ids": ["c-jiuwenbox"],
        }],
        "scopes": [],
    }


def test_lite_selinux_type_and_localhost_seccomp_valid():
    assert validate_service_config_payload(_lite_payload()) == []
    local = _lite_container(securityContext={
        "runAsUser": 0,
        "seccompProfile": {"type": "Localhost", "localhostProfile": PROFILE},
        "seLinuxOptions": {"type": TYPE},
    })
    assert validate_service_config_payload(_lite_payload(local)) == []


def _errors(container: dict | None = None, template: dict | None = None) -> str:
    return format_validation_errors(
        validate_service_config_payload(_lite_payload(container, template=template)))


@pytest.mark.parametrize("container,match", [
    (_lite_container(name="other"), r"name must be 'jiuwenbox'"),
    (_lite_container(env=[]), r"JIUWENBOX_POLICY_PATH must be"),
    (_lite_container(env=[{"name": "JIUWENBOX_POLICY_PATH",
                           "value": "/tmp/lite-policy.yaml"}]),
     r"JIUWENBOX_POLICY_PATH must be"),
])
def test_lite_security_target_rules(container, match):
    assert match in _errors(container)


def test_lite_security_rejected_on_main_and_init_binding():
    # 把带新字段的容器当主容器引用 → 非普通 sidecar
    payload = {
        "containers": [
            {"container_id": "c-main", "name": "agent", "image": "agent:1"},
            _lite_container(),
        ],
        "templates": [{
            "template_id": "tpl-1",
            "main_container_id": "c-jiuwenbox",
        }],
        "scopes": [],
    }
    assert "only allowed on a normal sidecar" in format_validation_errors(
        validate_service_config_payload(payload))
    # init 形态标记拒绝
    errs = _errors(template={
        "template_id": "tpl-1",
        "main_container_id": "c-main",
        "sidecar_container_ids": ["c-jiuwenbox"],
        "init_sidecar_container_ids": ["c-jiuwenbox"],
    })
    assert "cannot carry Lite security fields" in errs


@pytest.mark.parametrize("selinux,match", [
    ({"type": TYPE, "level": "s0"}, r"exactly key 'type'"),
    ({"type": TYPE, "user": "user_u"}, r"exactly key 'type'"),
    ({"type": TYPE, "role": "system_r"}, r"exactly key 'type'"),
    ({"type": ""}, r"non-empty string"),
    ({"type": "bad type"}, r"dot-separated identifier"),
    ({"type": "1bad"}, r"dot-separated identifier"),
    ({"type": 123}, r"non-empty string"),
    ({"type": "container_t"}, r"reserved type"),
    ({"type": "spc_t"}, r"reserved type"),
    ({"type": "unconfined_t"}, r"reserved type"),
    ({"type": "a." + "b" * 130}, r"max 128"),
])
def test_lite_selinux_options_rejected(selinux, match):
    bad = _lite_container(securityContext={"seLinuxOptions": selinux})
    assert match in _errors(bad)


@pytest.mark.parametrize("security_context,match", [
    ({"seccompProfile": {"type": "Unconfined",
                         "localhostProfile": PROFILE},
      "seLinuxOptions": {"type": TYPE}}, r"exactly key 'type'"),
    ({"seccompProfile": {"type": "Localhost"},
      "seLinuxOptions": {"type": TYPE}}, r"exactly keys"),
    ({"seccompProfile": {"type": "Localhost", "localhostProfile": PROFILE,
                         "extra": 1},
      "seLinuxOptions": {"type": TYPE}}, r"exactly keys"),
    ({"seccompProfile": {"type": "Localhost", "localhostProfile": "a/b.json"},
      "seLinuxOptions": {"type": TYPE}}, r"relative JSON basename"),
    ({"seccompProfile": {"type": "Localhost", "localhostProfile": "a..json"},
      "seLinuxOptions": {"type": TYPE}}, r"relative JSON basename"),
    ({"seccompProfile": {"type": "Localhost", "localhostProfile": "a b.json"},
      "seLinuxOptions": {"type": TYPE}}, r"relative JSON basename"),
    ({"seccompProfile": {"type": "Localhost", "localhostProfile": "a.txt"},
      "seLinuxOptions": {"type": TYPE}}, r"relative JSON basename"),
    ({"seccompProfile": {"type": "localhost"},
      "seLinuxOptions": {"type": TYPE}}, r"must be one of"),
    ({"seccompProfile": {"type": "Unconfined"},
      "seLinuxOptions": {"type": TYPE},
      "appArmorProfile": {"type": "Localhost", "localhostProfile": "a.json"}},
     r"exactly key 'type'"),
    ({"seccompProfile": {"type": "Localhost", "localhostProfile": PROFILE}},
     r"requires selinux_type"),
    ({"seccompProfile": {"type": "Unconfined"},
      "seLinuxOptions": {"type": TYPE}, "privileged": True},
     r"cannot be combined with privileged"),
])
def test_lite_security_profile_and_combination_rejected(security_context, match):
    bad = _lite_container(securityContext=security_context)
    assert match in _errors(bad)


def test_lite_security_parse_roundtrip_fields():
    spec = parse_container_spec(_lite_container(), "containers[1]",
                                role="sidecar")
    sec = spec["security_context"]
    assert sec["selinux_type"] == TYPE
    assert sec["seccomp_unconfined"] is True
    assert sec["seccomp_localhost_profile"] is None

    spec = parse_container_spec(_lite_container(securityContext={
        "seLinuxOptions": {"type": TYPE},
        "seccompProfile": {"type": "Localhost", "localhostProfile": PROFILE},
    }), "containers[1]", role="sidecar")
    sec = spec["security_context"]
    assert sec["selinux_type"] == TYPE
    assert sec["seccomp_unconfined"] is False
    assert sec["seccomp_localhost_profile"] == PROFILE
