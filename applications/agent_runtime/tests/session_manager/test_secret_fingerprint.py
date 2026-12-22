"""Secret 卷升级：旧 Pod hash、SM/RM 一致性与 DB JSON 往返。"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from agent_runtime.resource_manager.orchestrator import _deploy_ver
from agent_runtime.session_manager.models import Template
from agent_runtime.session_manager.container_spec import (
    build_canonical, canonical_volumes, container_row_from_spec,
    container_spec_from_row, parse_container_spec,
    volumes_from_column, volumes_to_column,
)
from agent_runtime.spec_fields import DEPLOY_VER_FIELDS
from agent_runtime.util import fingerprint


@pytest.mark.parametrize("role", ["main", "sidecar"])
def test_secret_empty_items_matches_omitted_and_null(role):
    """等价的 wire 配置必须得到相同容器规范形和 SM/RM 部署指纹。"""
    containers = []
    versions = []
    for extra in ({}, {"items": None}, {"items": []}):
        volumes = canonical_volumes([{
            "name": "ca", "secret": {"secretName": "shared-ca", **extra},
        }], "volumes")
        spec = parse_container_spec({
            "container_id": "c", "name": "probe", "image": "agent:1",
            "volumeMounts": [{"name": "ca", "mountPath": "/etc/ca"}],
        }, "container", role=role)
        container = build_canonical(spec, volumes, "container", role=role)
        template = Template(
            template_id="t",
            main_container=container if role == "main" else {"image": "agent:1"},
            sidecars=[container] if role == "sidecar" else None,
        )
        containers.append(container)
        versions.append(template.deploy_ver())
        assert template.deploy_ver() == _deploy_ver(template.deploy_subset())
    assert containers[0] == containers[1] == containers[2]
    assert containers[0]["secret_mounts"][0]["items"] is None
    assert versions[0] == versions[1] == versions[2]


@pytest.mark.parametrize("sidecars", [None, [{"name": "box", "image": "box:1"}]])
def test_no_secret_preserves_pre_upgrade_pod_hash(sidecars):
    template = Template(template_id="t", main_container={"image": "agent:1"},
                        sidecars=sidecars)
    current = template.deploy_subset()
    before = deepcopy(current)
    legacy = deepcopy(current)
    for container in [legacy["main_container"], *(legacy["sidecars"] or [])]:
        container.pop("secret_mounts")
        # 2026-12 initContainer 模式新增键(restart_policy/探针 command)同为
        # 升级后补齐的缺省键:旧 pod_spec_json 不携带,legacy 模拟须同步剥除
        # (deploy_fingerprint 投影弹出 None 与之对齐,新增字段零误日落)
        container.pop("restart_policy", None)
        container.get("readiness_probe", {}).pop("command", None)
        # 2026-12 CSI 挂载族同理:上线前存量 pod_spec_json 不携带 csi_mounts
        container.pop("csi_mounts", None)
        # 2026-12 Lite/OCP 专用安全字段(D8):未启用时 None 不出现在旧 pod_spec_json
        secctx = container.get("security_context")
        if isinstance(secctx, dict):
            secctx.pop("selinux_type", None)
            secctx.pop("run_as_non_root", None)
            secctx.pop("allow_privilege_escalation", None)
            secctx.pop("seccomp_localhost_profile", None)
    if legacy.get("pod_labels") == {}:
        legacy["pod_labels"] = None  # pod_labels 上线前存量的投影口径
    persisted_hash = fingerprint({k: legacy[k] for k in DEPLOY_VER_FIELDS})
    assert template.deploy_ver() == persisted_hash
    assert _deploy_ver(legacy) == _deploy_ver(current) == persisted_hash
    assert current == before


def test_init_sidecars_absent_matches_pre_init_container_hash():
    """init_sidecars 缺省/None 被指纹过滤,与新增前口径(无此键)同 hash,配置后变化。"""
    template = Template(template_id="t", main_container={"image": "agent:1"})
    subset = template.deploy_subset()
    # 旧口径 = DEPLOY_VER_FIELDS 尚无 init_sidecars:投影省略该键。
    # fingerprint 滤顶层 None → 「键存在且为 None」≡「键不存在」,故
    # 现版本(None)与旧版本(无键)对同一配置必得同一 hash
    without_key = {k: v for k, v in subset.items() if k != "init_sidecars"}
    assert template.deploy_ver() == _deploy_ver(without_key)
    assert _deploy_ver(subset) == _deploy_ver(without_key)
    # 配置 init sidecar(exec 探针 + restartPolicy)→ 指纹变化(A 类日落)
    with_init = deepcopy(subset)
    with_init["init_sidecars"] = [{
        "name": "spire-helper", "image": "helper:1",
        "image_pull_policy": "IfNotPresent", "command": None, "args": None,
        "ports": None, "env": {}, "env_from": None,
        "resources": {"cpu_request": None, "memory_request": None,
                      "cpu_limit": None, "memory_limit": None},
        "host_path_mounts": [], "configmap_mounts": [], "secret_mounts": [],
        "pvc_mounts": [], "nfs_mounts": [], "empty_dir_mounts": [],
        "security_context": {"run_as_user": None, "run_as_group": None,
                             "privileged": False, "capabilities_add": [],
                             "capabilities_drop": [], "seccomp_unconfined": False,
                             "apparmor_unconfined": False,
                             "selinux_type": None,
                             "seccomp_localhost_profile": None},
        "readiness_probe": {"probe_type": "exec", "path": None,
                            "initial_delay": 5, "period": 10, "timeout": 3,
                            "command": ["test", "-S", "/s"]},
        "restart_policy": "Always",
    }]
    assert template.deploy_ver() != Template(
        template_id="t", main_container={"image": "agent:1"},
        init_sidecars=with_init["init_sidecars"]).deploy_ver()
    assert _deploy_ver(with_init) == Template(
        template_id="t", main_container={"image": "agent:1"},
        init_sidecars=with_init["init_sidecars"]).deploy_ver()
    # init 列表顺序 = k8s initContainers 启动顺序,重排同样必须换指纹
    two = deepcopy(with_init["init_sidecars"])
    two.append(dict(deepcopy(two[0]), name="spire-helper-2"))
    ordered = Template(template_id="t", main_container={"image": "agent:1"},
                       init_sidecars=two)
    reordered = Template(template_id="t", main_container={"image": "agent:1"},
                         init_sidecars=list(reversed(two)))
    assert ordered.deploy_ver() != reordered.deploy_ver()


@pytest.mark.parametrize("target", ["main", "sidecar"])
def test_secret_reference_changes_version_and_order_does_not(target):
    mount = {"secret_name": "shared-ca", "mount_path": "/etc/ca",
             "items": [{"key": "root", "path": "root.pem"},
                       {"key": "issuer", "path": "issuer.pem"}]}

    def template(value):
        main = {"image": "agent:1"}
        side = {"name": "box", "image": "box:1"}
        (main if target == "main" else side)["secret_mounts"] = value
        return Template(template_id="t", main_container=main, sidecars=[side])

    original = template([mount])
    assert original.deploy_ver() == _deploy_ver(original.deploy_subset())
    assert original.deploy_ver() != template([]).deploy_ver()
    reordered = dict(mount, items=list(reversed(mount["items"])))
    assert original.deploy_ver() == template([reordered]).deploy_ver()
    for change in ({"secret_name": "other-ca"}, {"mount_path": "/etc/other"},
                   {"items": [{"key": "new-root", "path": "root.pem"}]},
                   {"sub_path": "root.pem"}):
        assert original.deploy_ver() != template([dict(mount, **change)]).deploy_ver()


def test_secret_survives_database_column_roundtrip():
    volumes = canonical_volumes([{"name": "ca", "secret": {
        "secretName": "shared-ca", "items": [{"key": "ca.crt", "path": "ca.pem"}]}
    }], "volumes")
    spec = parse_container_spec({"container_id": "c", "image": "agent:1",
        "volumeMounts": [{"name": "ca", "mountPath": "/etc/ca"}],
        "env": [{"name": "SSL_CERT_FILE", "value": "/etc/ca/ca.pem"}]},
        "container", role="main")
    expected = build_canonical(spec, volumes, "container", role="main")
    row = SimpleNamespace(**container_row_from_spec(spec))
    restored = build_canonical(container_spec_from_row(row),
        volumes_from_column(volumes_to_column(volumes)), "container", role="main")
    assert restored == expected
    assert restored["secret_mounts"][0]["secret_name"] == "shared-ca"
