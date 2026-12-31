# coding: utf-8
"""_build_pod_body 统一容器渲染测试(单容器黄金断言 + sidecar 全量渲染)。

mock 手法:_V1 记录型替身注入 client._client——_build_pod_body 只做 kwargs
透传,断言直接读 .kwargs 链,零环境依赖(不依赖 kubernetes_asyncio 安装)。
pod_spec 为统一容器规范形(containers.py canonical):main_container + sidecars。
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from agent_runtime.errors import DeployFailed
from agent_runtime.link_mtls import MTLSDeploymentIdentity, LinkMTLSConfig, LinkMTLSMode
from agent_runtime.resource_manager.k8s import (
    RealK8sPodClient,
    _host_path_volume_name,
)

# canonical jiuwenbox 全量样例(渲染断言基准)
JIUWENBOX = {
    "name": "jiuwenbox",
    "image": "jiuwenbox-amd64:0.0.1",
    "ports": [{"name": None, "container_port": 8321}],
    "env": {
        "JIUWENBOX_LISTEN": "tcp://0.0.0.0:8321",
        "JIUWENBOX_POLICY_PATH": "/app/configs/enterprise-policy.yaml",
    },
    "resources": {
        "cpu_request": "100m",
        "memory_request": None,
        "cpu_limit": None,
        "memory_limit": "1Gi",
    },
    "security_context": {
        "run_as_user": None,
        "run_as_group": None,
        "privileged": True,
        "capabilities_add": ["NET_ADMIN", "SYS_ADMIN"],
        "capabilities_drop": [],
        "seccomp_unconfined": True,
        "apparmor_unconfined": True,
    },
    "host_path_mounts": [
        {"host_path": "/sys/fs/cgroup", "mount_path": "/sys/fs/cgroup"}
    ],
    "readiness_probe": {
        "probe_type": "tcp",
        "path": "/health",
        "initial_delay": 10,
        "period": 5,
        "timeout": 3,
    },
}


class _V1:
    """记录型替身:构造参数全存 .kwargs 供断言。"""

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

    @property
    def kwargs(self):
        return self.__dict__


def _fake_client_module() -> SimpleNamespace:
    names = (
        "V1Container",
        "V1Pod",
        "V1ObjectMeta",
        "V1PodSpec",
        "V1Volume",
        "V1NFSVolumeSource",
        "V1VolumeMount",
        "V1ResourceRequirements",
        "V1ContainerPort",
        "V1Probe",
        "V1HTTPGetAction",
        "V1TCPSocketAction",
        "V1EnvVar",
        "V1SecurityContext",
        "V1Capabilities",
        "V1SeccompProfile",
        "V1SELinuxOptions",
        "V1HostPathVolumeSource",
        "V1ConfigMapVolumeSource",
        "V1KeyToPath",
        "V1PersistentVolumeClaimVolumeSource",
        "V1SecretVolumeSource",
        "V1EmptyDirVolumeSource",
        "V1CSIVolumeSource",
        "V1EnvFromSource",
        "V1SecretEnvSource",
        "V1ConfigMapEnvSource",
        "V1PodSecurityContext",
    )
    return SimpleNamespace(**{name: _V1 for name in names})


class _TestPodClient:
    """Supply a recording SDK and use the public, cluster-free rendering API."""

    def __init__(self, **kwargs):
        self.renderer = RealK8sPodClient(**kwargs)

    def build(self, pod_id, spec):
        with patch.object(self.renderer, "_client", _fake_client_module()):
            return self.renderer.build_pod_body(pod_id, spec)


@pytest.fixture(name="client")
def pod_client() -> _TestPodClient:
    return _TestPodClient()


def _main(**overrides) -> dict:
    main = {
        "name": "agent",
        "image": "agentserver:1.0",
        "ports": [{"name": "sse", "container_port": 8086}],
        "env": {"AGENT_HTTP_ENABLED": "true"},
        "nfs_mounts": [
            {
                "server": "nfs.example",
                "path": "/export",
                "mount_path": "/data",
                "read_only": False,
            }
        ],
        "readiness_probe": {
            "probe_type": "http",
            "path": "/health",
            "initial_delay": 5,
            "period": 5,
            "timeout": None,
        },
    }
    main.update(overrides)
    return main


def _base_spec(**overrides) -> dict:
    spec = {"main_container": _main(), "namespace": "default"}
    spec.update(overrides)
    return spec


# -------------------------------------------------------------- 单容器黄金断言


def test_build_pod_body_without_sidecars_unchanged(client):
    """无 sidecars:恰 1 容器、annotations=None、volumes 只含 nfs——与历史一致。"""
    pod = client.build("pod-1", _base_spec())
    meta, spec = pod.kwargs["metadata"].kwargs, pod.kwargs["spec"].kwargs
    assert meta["annotations"] is None
    containers = spec["containers"]
    assert len(containers) == 1
    assert containers[0].kwargs["name"] == "agent"
    volume_names = [v.kwargs["name"] for v in spec["volumes"]]
    assert volume_names == ["nfs-agent-0-0"]  # NFS 第四挂载族卷名(同 hp/cm/pvc 规则)
    assert spec["restart_policy"] == "Always"
    assert spec["hostname"] is None
    assert spec["subdomain"] is None
    # 主容器探针/端口/env 不受 sidecar 改动影响
    main = containers[0].kwargs
    assert main["readiness_probe"].kwargs["http_get"].kwargs == {
        "path": "/health",
        "port": 8086,
    }
    assert [p.kwargs["container_port"] for p in main["ports"]] == [8086]


def test_build_pod_body_rejects_legacy_flat_spec(client):
    """缺 main_container 的旧扁平缓存 → DeployFailed(防渲染空镜像 Pod)。"""
    with pytest.raises(DeployFailed, match="no main_container"):
        client.build("pod-1", {"agent_image": "x:1", "namespace": "default"})


def test_build_pod_body_empty_namespace_falls_back_to_default(client):
    """模板 namespace=""(继承语义)→ Pod 落 default_namespace;显式 ns 仍优先。

    集群内 default_namespace 由 POD_NAMESPACE(downward API)解析为
    runtime 自身 ns,即"配置下发 ns 为空时 AgentServer 跟随 runtime"。
    """
    own = _TestPodClient(default_namespace="runtime-own-ns")
    meta = own.build("pod-1", _base_spec(namespace="")).kwargs["metadata"].kwargs
    assert meta["namespace"] == "runtime-own-ns"
    meta = own.build("pod-2",
                     _base_spec(namespace="pinned-ns")).kwargs["metadata"].kwargs
    assert meta["namespace"] == "pinned-ns"


# -------------------------------------------------------------- sidecar 渲染


def test_build_pod_body_renders_full_sidecar(client):
    """jiuwenbox 全量:双容器 + 特权安全上下文 + hostPath 卷 + apparmor annotation。"""
    spec = _base_spec(sidecars=[JIUWENBOX])
    pod = client.build("pod-1", spec)
    meta, pod_spec = pod.kwargs["metadata"].kwargs, pod.kwargs["spec"].kwargs

    containers = pod_spec["containers"]
    assert [c.kwargs["name"] for c in containers] == ["agent", "jiuwenbox"]
    box = containers[1].kwargs
    assert box["image"] == "jiuwenbox-amd64:0.0.1"
    assert box["image_pull_policy"] == "IfNotPresent"
    # 端口声明性无名
    assert [p.kwargs for p in box["ports"]] == [{"container_port": 8321}]
    # env 逐项
    assert {(e.kwargs["name"], e.kwargs["value"]) for e in box["env"]} == {
        ("JIUWENBOX_LISTEN", "tcp://0.0.0.0:8321"),
        ("JIUWENBOX_POLICY_PATH", "/app/configs/enterprise-policy.yaml"),
    }
    # 安全上下文:特权 + caps + seccomp unconfined
    sec = box["security_context"].kwargs
    assert sec["privileged"] is True
    assert sec["capabilities"].kwargs["add"] == [
        "NET_ADMIN",
        "SYS_ADMIN",
    ]  # canonical 排序
    assert sec["seccomp_profile"].kwargs == {"type": "Unconfined"}
    # apparmor → Pod annotation(不是 security_context)
    assert meta["annotations"] == {
        "container.apparmor.security.beta.kubernetes.io/jiuwenbox": "unconfined"
    }
    # tcp readiness 探针参数
    probe = box["readiness_probe"].kwargs
    assert probe["tcp_socket"].kwargs == {"port": 8321}
    assert probe["initial_delay_seconds"] == 10
    assert probe["period_seconds"] == 5
    assert probe["timeout_seconds"] == 3
    # 独立资源配额
    assert box["resources"].kwargs == {
        "requests": {"cpu": "100m"},
        "limits": {"memory": "1Gi"},
    }
    # hostPath 卷:Pod 级卷 + 容器挂载,卷名 hp- 前缀双索引
    vol_names = [v.kwargs["name"] for v in pod_spec["volumes"]]
    assert "hp-jiuwenbox-0-0" in vol_names and "nfs-agent-0-0" in vol_names
    hp = [v for v in pod_spec["volumes"] if v.kwargs["name"] == "hp-jiuwenbox-0-0"][0]
    assert hp.kwargs["host_path"].kwargs == {"path": "/sys/fs/cgroup", "type": None}
    assert box["volume_mounts"][0].kwargs == {
        "name": "hp-jiuwenbox-0-0",
        "mount_path": "/sys/fs/cgroup",
        "read_only": False,
    }
    assert pod_spec["restart_policy"] == "Always"


def test_build_pod_body_init_sidecar_defaults_restart_policy(client):
    """init 形态 sidecar 缺省 restart_policy → 渲染 Always(存量行键缺省场景)。

    k8s 要求 init 容器带 readinessProbe 必须带 restartPolicy=Always,
    渲染层不兜底会被 apiserver 422 拒绝(实测故障:存量模板行 reserve1
    为 NULL,勾 init 后 Pod 创建全部失败)。
    """
    sc = dict(JIUWENBOX, restart_policy=None)
    pod = client.build("pod-1", _base_spec(init_sidecars=[sc]))
    pod_spec = pod.kwargs["spec"].kwargs
    # init 容器在 initContainers,普通 containers 不重复渲染
    assert [c.kwargs["name"] for c in pod_spec["init_containers"]] == ["jiuwenbox"]
    assert [c.kwargs["name"] for c in pod_spec["containers"]] == ["agent"]
    init = pod_spec["init_containers"][0].kwargs
    assert init["restart_policy"] == "Always"
    # 探针照常渲染(本次 422 的触发条件就是「探针 + 无 restartPolicy」)
    assert init["readiness_probe"].kwargs["tcp_socket"].kwargs == {"port": 8321}


def test_build_pod_body_init_sidecar_explicit_restart_policy_passthrough(client):
    """init 形态显式 Always → 透传(显式值不被缺省覆盖)。"""
    sc = dict(JIUWENBOX, restart_policy="Always")
    pod = client.build("pod-1", _base_spec(init_sidecars=[sc]))
    init = pod.kwargs["spec"].kwargs["init_containers"][0].kwargs
    assert init["restart_policy"] == "Always"


def test_build_pod_body_sidecar_readiness_http(client):
    sc = dict(
        JIUWENBOX,
        readiness_probe={
            "probe_type": "http",
            "path": "/box/health",
            "initial_delay": 5,
            "period": 10,
            "timeout": 3,
        },
    )
    spec = _base_spec(sidecars=[sc])
    pod = client.build("pod-1", spec)
    probe = pod.kwargs["spec"].kwargs["containers"][1].kwargs["readiness_probe"]
    assert probe.kwargs["http_get"].kwargs == {"path": "/box/health", "port": 8321}


def test_build_pod_body_sidecar_without_port(client):
    """无 port sidecar:ports=None、无探针(纯后台容器)。"""
    sc = {"name": "logtail", "image": "logtail:1"}
    spec = _base_spec(sidecars=[sc])
    pod = client.build("pod-1", spec)
    box = pod.kwargs["spec"].kwargs["containers"][1].kwargs
    assert box["ports"] is None
    assert box["readiness_probe"] is None
    assert box["security_context"] is None  # 无任何安全字段 → 不生成


def test_build_pod_body_rejects_port_conflict(client):
    """脏缓存(绕过 SM 校验的 pod_spec):sidecar port 撞主容器端口 → DeployFailed。"""
    spec = _base_spec(
        sidecars=[dict(JIUWENBOX, ports=[{"name": None, "container_port": 8086}])]
    )
    with pytest.raises(DeployFailed, match="containers invalid"):
        client.build("pod-1", spec)


def test_build_pod_body_skips_corrupt_cached_sidecars(client):
    """脏缓存坏项:normalize 兜底丢弃,只渲染合法项。"""
    spec = _base_spec(sidecars=[{"garbage": 1}, dict(JIUWENBOX)])
    pod = client.build("pod-1", spec)
    names = [c.kwargs["name"] for c in pod.kwargs["spec"].kwargs["containers"]]
    assert names == ["agent", "jiuwenbox"]


# -------------------------------------------------------------- 卷名规则


def test_build_pod_body_renders_main_container_mounts(client):
    """主容器三种挂载:ConfigMap(sub_path+items)/hostPath/PVC 卷与挂载点。"""
    main = _main(
        nfs_mounts=[
            {
                "server": "nfs.example",
                "path": "/export",
                "mount_path": "/nfs",
                "read_only": False,
            }
        ],
        host_path_mounts=[{"host_path": "/host/cfg", "mount_path": "/etc/host"}],
        configmap_mounts=[
            {
                "config_map_name": "agent-cm",
                "mount_path": "/etc/agent/config.yaml",
                "sub_path": "config.yaml",
                "items": [{"key": "k1", "path": "config.yaml"}],
            }
        ],
        pvc_mounts=[{"claim_name": "agent-data", "mount_path": "/data"}],
    )
    spec = _base_spec(main_container=main)
    pod = client.build("pod-1", spec)
    pod_spec = pod.kwargs["spec"].kwargs
    vols = {v.kwargs["name"]: v.kwargs for v in pod_spec["volumes"]}
    # NFS(既有)+ 三种新卷共存;主容器卷名 {hp,cm,pvc}-agent-0-{mount_idx}
    assert set(vols) == {
        "nfs-agent-0-0",
        "cm-agent-0-0",
        "hp-agent-0-0",
        "pvc-agent-0-0",
    }
    cm_vol = vols["cm-agent-0-0"]["config_map"].kwargs
    assert cm_vol["name"] == "agent-cm"
    assert [e.kwargs for e in cm_vol["items"]] == [{"key": "k1", "path": "config.yaml"}]
    assert vols["hp-agent-0-0"]["host_path"].kwargs == {
        "path": "/host/cfg",
        "type": None,
    }
    assert vols["pvc-agent-0-0"]["persistent_volume_claim"].kwargs == {
        "claim_name": "agent-data",
        "read_only": False,
    }
    # 主容器 volumeMounts:NFS + cm(sub_path+只读默认 True)+ hp + pvc
    main_kwargs = pod_spec["containers"][0].kwargs
    mounts = {m.kwargs["mount_path"]: m.kwargs for m in main_kwargs["volume_mounts"]}
    assert set(mounts) == {"/nfs", "/etc/host", "/etc/agent/config.yaml", "/data"}
    assert mounts["/etc/agent/config.yaml"] == {
        "name": "cm-agent-0-0",
        "mount_path": "/etc/agent/config.yaml",
        "sub_path": "config.yaml",
        "read_only": True,
    }
    assert mounts["/etc/host"]["read_only"] is False


def test_build_pod_body_renders_sidecar_configmap_and_pvc(client):
    sc = dict(
        JIUWENBOX,
        configmap_mounts=[
            {
                "config_map_name": "box-policy",
                "mount_path": "/etc/jiuwenbox/policy.yaml",
                "sub_path": "policy.yaml",
            }
        ],
        pvc_mounts=[{"claim_name": "box-data", "mount_path": "/var/lib/box"}],
    )
    spec = _base_spec(sidecars=[sc])
    pod = client.build("pod-1", spec)
    pod_spec = pod.kwargs["spec"].kwargs
    vols = {v.kwargs["name"]: v.kwargs for v in pod_spec["volumes"]}
    assert "cm-jiuwenbox-0-0" in vols and "hp-jiuwenbox-0-0" in vols
    assert vols["cm-jiuwenbox-0-0"]["config_map"].kwargs == {
        "name": "box-policy",
        "items": None,
    }
    box = pod_spec["containers"][1].kwargs
    mounts = {m.kwargs["mount_path"]: m.kwargs for m in box["volume_mounts"]}
    assert mounts["/etc/jiuwenbox/policy.yaml"]["sub_path"] == "policy.yaml"
    assert mounts["/var/lib/box"]["name"] == "pvc-jiuwenbox-0-0"


@pytest.mark.parametrize(
    "name,idx,mount_idx,expected",
    [
        ("jiuwenbox", 0, 0, "hp-jiuwenbox-0-0"),
        ("JiuwenBox", 1, 2, "hp-jiuwenbox-1-2"),  # 大写净化
        ("a" * 80, 0, 0, "hp-" + "a" * 56 + "-0-0"),  # 截断后整体 =63
        ("", 3, 0, "hp-c3-3-0"),  # 空名回退 c{idx},仍带双索引
    ],
)
def test_host_path_volume_name_rules(name, idx, mount_idx, expected):
    out = _host_path_volume_name(name, idx, mount_idx)
    assert out == expected
    assert len(out) <= 63
    assert out == out.lower()


# ---------------------------------------------- 主容器 securityContext / node_name


def test_build_pod_body_main_security_context(client):
    """决策 B:主容器 securityContext 与 sidecar 全量一致渲染。"""
    spec = _base_spec(
        main_container=_main(
            security_context={"run_as_user": 1000, "run_as_group": 1000}
        )
    )
    main = client.build("pod-1", spec).kwargs["spec"].kwargs["containers"][0].kwargs
    effective = {
        k: v for k, v in main["security_context"].kwargs.items() if v is not None
    }
    assert effective == {"run_as_user": 1000, "run_as_group": 1000}
    # 只给 user 不给 group:半渲染(其余键 None=未设,K8s 渲染等价)
    main = (
        client.build(
            "pod-1",
            _base_spec(main_container=_main(security_context={"run_as_user": 1000})),
        )
        .kwargs["spec"]
        .kwargs["containers"][0]
        .kwargs
    )
    effective = {
        k: v for k, v in main["security_context"].kwargs.items() if v is not None
    }
    assert effective == {"run_as_user": 1000}
    # 特权/caps/seccomp:主容器同 sidecar 渲染
    main = (
        client.build(
            "pod-1",
            _base_spec(
                main_container=_main(
                    security_context={
                        "privileged": True,
                        "capabilities_add": ["SYS_ADMIN"],
                        "seccomp_unconfined": True,
                    }
                )
            ),
        )
        .kwargs["spec"]
        .kwargs["containers"][0]
        .kwargs
    )
    sec = main["security_context"].kwargs
    assert sec["privileged"] is True
    assert sec["capabilities"].kwargs == {"add": ["SYS_ADMIN"], "drop": None}
    assert sec["seccomp_profile"].kwargs == {"type": "Unconfined"}
    # 默认:security_context=None(走镜像默认;渲染出的 K8s 对象无该段)
    main = (
        client.build("pod-1", _base_spec())
        .kwargs["spec"]
        .kwargs["containers"][0]
        .kwargs
    )
    assert main["security_context"] is None


def test_build_pod_body_node_name(client):
    """node_name → V1PodSpec.node_name(绕调度器点名绑节点);未给/空串归 None。"""
    pod = client.build("pod-1", _base_spec(node_name="ecs-38b3-0001"))
    assert pod.kwargs["spec"].kwargs["node_name"] == "ecs-38b3-0001"
    pod = client.build("pod-1", _base_spec())
    assert pod.kwargs["spec"].kwargs["node_name"] is None
    pod = client.build("pod-1", _base_spec(node_name=""))
    assert pod.kwargs["spec"].kwargs["node_name"] is None


# -------------------------------------------------------------- PVC 同 claim 去重


def _spec_with_pvcs(client, main_pvc, sc_pvc):
    """主容器 + jiuwenbox sidecar 各带 pvc_mounts 的 spec(canonical 形)。"""
    main = _main(
        nfs_mounts=[
            {
                "server": "nfs.example",
                "path": "/export",
                "mount_path": "/nfs",
                "read_only": False,
            }
        ],
        pvc_mounts=main_pvc,
    )
    sc = dict(JIUWENBOX, pvc_mounts=sc_pvc)
    return _base_spec(main_container=main, sidecars=[sc])


def test_build_pod_body_pvc_same_claim_shared_across_containers(client):
    """同 claim PVC 跨主/sidecar:只建一个共享卷,sidecar 复用主容器卷名。"""
    spec = _spec_with_pvcs(
        client,
        [{"claim_name": "shared-data", "mount_path": "/data"}],
        [{"claim_name": "shared-data", "mount_path": "/var/lib/box"}],
    )
    ps = client.build("pod-1", spec).kwargs["spec"].kwargs
    pvc_vols = [v for v in ps["volumes"] if "persistent_volume_claim" in v.kwargs]
    assert len(pvc_vols) == 1  # 去重:同 claim 一卷
    assert pvc_vols[0].kwargs["name"] == "pvc-agent-0-0"  # 首现=主容器(idx 0)
    assert pvc_vols[0].kwargs["persistent_volume_claim"].kwargs == {
        "claim_name": "shared-data",
        "read_only": False,
    }
    # sidecar 不再有自己前缀的 pvc 卷,mount 引用主容器卷名
    assert "pvc-jiuwenbox-0-0" not in [v.kwargs["name"] for v in ps["volumes"]]
    main_mounts = {
        m.kwargs["mount_path"]: m.kwargs
        for m in ps["containers"][0].kwargs["volume_mounts"]
    }
    box_mounts = {
        m.kwargs["mount_path"]: m.kwargs
        for m in ps["containers"][1].kwargs["volume_mounts"]
    }
    assert main_mounts["/data"]["name"] == "pvc-agent-0-0"
    assert box_mounts["/var/lib/box"]["name"] == "pvc-agent-0-0"


def test_build_pod_body_pvc_different_claims_not_deduped(client):
    """异 claim 不误伤:各建各卷、各引用各卷名。"""
    spec = _spec_with_pvcs(
        client,
        [{"claim_name": "agent-data", "mount_path": "/data"}],
        [{"claim_name": "box-data", "mount_path": "/var/lib/box"}],
    )
    ps = client.build("pod-1", spec).kwargs["spec"].kwargs
    vols = {v.kwargs["name"]: v.kwargs for v in ps["volumes"]}
    assert set(vols) >= {"pvc-agent-0-0", "pvc-jiuwenbox-0-0"}
    box_mounts = {
        m.kwargs["mount_path"]: m.kwargs
        for m in ps["containers"][1].kwargs["volume_mounts"]
    }
    assert box_mounts["/var/lib/box"]["name"] == "pvc-jiuwenbox-0-0"


def test_build_pod_body_pvc_shared_claim_read_only_first_wins(client):
    """卷级 read_only 取首现容器(主容器先渲染);mount 级保留各自值。

    kubelet 语义:卷源 readOnly=True 时该 claim 的所有挂载实际只读——
    sidecar 想要 rw 会被静默压成 ro。锁定现状(若日后语义收紧应改 400)。
    """
    spec = _spec_with_pvcs(
        client,
        [{"claim_name": "shared-data", "mount_path": "/data", "read_only": True}],
        [
            {
                "claim_name": "shared-data",
                "mount_path": "/var/lib/box",
                "read_only": False,
            }
        ],
    )
    ps = client.build("pod-1", spec).kwargs["spec"].kwargs
    pvc_vol = [v for v in ps["volumes"] if "persistent_volume_claim" in v.kwargs][0]
    assert pvc_vol.kwargs["persistent_volume_claim"].kwargs["read_only"] is True
    main_mounts = {
        m.kwargs["mount_path"]: m.kwargs
        for m in ps["containers"][0].kwargs["volume_mounts"]
    }
    box_mounts = {
        m.kwargs["mount_path"]: m.kwargs
        for m in ps["containers"][1].kwargs["volume_mounts"]
    }
    assert main_mounts["/data"]["read_only"] is True
    assert box_mounts["/var/lib/box"]["read_only"] is False  # mount 级原样


# -------------------------------------------------------------- CSI 卷渲染


def _spec_with_csi(client, main_csi, sc_csi):
    """主容器 + jiuwenbox sidecar 各带 csi_mounts 的 spec(canonical 形)。"""
    main = _main(csi_mounts=main_csi)
    sc = dict(JIUWENBOX, csi_mounts=sc_csi)
    return _base_spec(main_container=main, sidecars=[sc])


def test_build_pod_body_csi_volume(client):
    """CSI 卷:V1CSIVolumeSource 逐字段透传,卷名 csi 前缀、挂载只读透传。"""
    spec = _spec_with_csi(
        client,
        [{"driver": "csi.spiffe.io", "volume_attributes": None,
          "mount_path": "/run/secrets/workload-api", "read_only": True}],
        [],
    )
    ps = client.build("pod-1", spec).kwargs["spec"].kwargs
    csi_vols = [v for v in ps["volumes"] if "csi" in v.kwargs]
    assert len(csi_vols) == 1
    assert csi_vols[0].kwargs["name"] == "csi-agent-0-0"
    assert csi_vols[0].kwargs["csi"].kwargs == {
        "driver": "csi.spiffe.io",
        "read_only": True,
        "volume_attributes": None,
    }
    main_mounts = {m.kwargs["mount_path"]: m.kwargs
                   for m in ps["containers"][0].kwargs["volume_mounts"]}
    assert main_mounts["/run/secrets/workload-api"]["name"] == "csi-agent-0-0"
    assert main_mounts["/run/secrets/workload-api"]["read_only"] is True


def test_build_pod_body_csi_shared_across_containers(client):
    """同 (driver, volumeAttributes) CSI 卷跨主/sidecar:只建一个共享卷,
    sidecar 复用主容器卷名(SPIRE workload API 套接字卷形态)。
    """
    mount = {"driver": "csi.spiffe.io", "volume_attributes": None,
             "mount_path": "/run/secrets/workload-api", "read_only": True}
    spec = _spec_with_csi(client, [mount], [dict(mount, mount_path="/box/spire")])
    ps = client.build("pod-1", spec).kwargs["spec"].kwargs
    csi_vols = [v for v in ps["volumes"] if "csi" in v.kwargs]
    assert len(csi_vols) == 1  # 去重:同 driver+attributes 一卷
    assert csi_vols[0].kwargs["name"] == "csi-agent-0-0"  # 首现=主容器(idx 0)
    assert "csi-jiuwenbox-0-0" not in [v.kwargs["name"] for v in ps["volumes"]]
    box_mounts = {m.kwargs["mount_path"]: m.kwargs
                  for m in ps["containers"][1].kwargs["volume_mounts"]}
    assert box_mounts["/box/spire"]["name"] == "csi-agent-0-0"


def test_build_pod_body_csi_different_attributes_not_deduped(client):
    """异 driver/attributes 不误伤:各建各卷、各引用各卷名。"""
    mount = {"driver": "csi.spiffe.io", "volume_attributes": None,
             "mount_path": "/run/secrets/workload-api", "read_only": True}
    spec = _spec_with_csi(
        client, [mount],
        [{"driver": "csi.spiffe.io", "volume_attributes": {"audience": "box"},
          "mount_path": "/box/spire", "read_only": True}])
    ps = client.build("pod-1", spec).kwargs["spec"].kwargs
    vols = {v.kwargs["name"]: v.kwargs for v in ps["volumes"]}
    assert set(vols) >= {"csi-agent-0-0", "csi-jiuwenbox-0-0"}
    assert vols["csi-jiuwenbox-0-0"]["csi"].kwargs["volume_attributes"] == {
        "audience": "box"}


# -------------------------------------------------------------- envFrom 渲染


def test_build_pod_body_renders_main_env_from(client):
    """主容器 envFrom:secretRef/configMapRef/prefix/optional 逐字段透传。"""
    spec = _base_spec(
        main_container=_main(
            env_from=[
                {
                    "prefix": "DB_",
                    "secret_ref": {"name": "agent-secret", "optional": True},
                },
                {"config_map_ref": {"name": "agent-cm", "optional": False}},
            ]
        )
    )
    pod = client.build("pod-1", spec)
    main = pod.kwargs["spec"].kwargs["containers"][0].kwargs
    env_from = main["env_from"]
    assert len(env_from) == 2
    assert env_from[0].kwargs["prefix"] == "DB_"
    assert env_from[0].kwargs["secret_ref"].kwargs == {
        "name": "agent-secret",
        "optional": True,
    }
    assert env_from[1].kwargs["prefix"] is None
    assert env_from[1].kwargs["config_map_ref"].kwargs == {
        "name": "agent-cm",
        "optional": False,
    }


def test_build_pod_body_main_env_from_absent_is_none(client):
    """无 envFrom:env_from=None(与历史行为逐字节一致)。"""
    pod = client.build("pod-1", _base_spec())
    main = pod.kwargs["spec"].kwargs["containers"][0].kwargs
    assert main["env_from"] is None


def test_build_pod_body_renders_sidecar_env_from(client):
    box = dict(JIUWENBOX, env_from=[{"secret_ref": {"name": "box-secret"}}])
    spec = _base_spec(sidecars=[box])
    pod = client.build("pod-1", spec)
    box_container = pod.kwargs["spec"].kwargs["containers"][1].kwargs
    assert box_container["env_from"][0].kwargs["prefix"] is None
    assert box_container["env_from"][0].kwargs["secret_ref"].kwargs == {
        "name": "box-secret",
        "optional": False,
    }
    # 主容器不受 sidecar envFrom 影响
    assert pod.kwargs["spec"].kwargs["containers"][0].kwargs["env_from"] is None


def test_render_env_from_tolerates_corrupt_cache(client):
    """脏缓存防御:坏项(非 dict/双 ref/无 name)跳过,全坏 → None。"""
    from agent_runtime.resource_manager.k8s import _render_env_from

    c = _fake_client_module()
    assert _render_env_from(c, None) is None
    assert _render_env_from(c, []) is None
    out = _render_env_from(
        c,
        [
            42,  # 非 dict
            {"secret_ref": {"name": "s"}, "config_map_ref": {"name": "c"}},  # 双 ref
            {"secret_ref": {"name": ""}},  # 空 name
            {"secret_ref": {"name": "ok"}},
        ],
    )  # 唯一合法
    assert out is not None and len(out) == 1
    assert out[0].kwargs["secret_ref"].kwargs == {"name": "ok", "optional": False}
    assert _render_env_from(c, [{"secret_ref": {"name": ""}}]) is None


# ---------------------------------------------- command/args(Pod 级 fsGroup)


def test_build_pod_body_renders_command_args(client):
    """command/args 覆盖,主/sidecar 一致生效(缺省走镜像 ENTRYPOINT/CMD)。"""
    spec = _base_spec(
        main_container=_main(command=["/bin/agent"], args=["--port", "8086"])
    )
    main = client.build("pod-1", spec).kwargs["spec"].kwargs["containers"][0].kwargs
    assert main["command"] == ["/bin/agent"]
    assert main["args"] == ["--port", "8086"]
    # 缺省:不设键(镜像入口生效)
    plain = (
        client.build("pod-1", _base_spec())
        .kwargs["spec"]
        .kwargs["containers"][0]
        .kwargs
    )
    assert "command" not in plain and "args" not in plain
    # sidecar 同样生效(2026-09-11 双角色开放;不再静默吞键)
    sc = dict(JIUWENBOX, command=["/bin/box"], args=["--box-flag"])
    pod = client.build("pod-1", _base_spec(sidecars=[sc]))
    box = pod.kwargs["spec"].kwargs["containers"][1].kwargs
    assert box["command"] == ["/bin/box"]
    assert box["args"] == ["--box-flag"]


def test_build_pod_body_renders_pod_fs_group(client):
    """模板级 fsGroup → Pod securityContext.fsGroup(NFS 卷属主官方修法)。"""
    spec = _base_spec(fs_group=2000)
    pod = client.build("pod-1", spec)
    assert pod.kwargs["spec"].kwargs["security_context"].kwargs == {"fs_group": 2000}
    # 缺省:不设
    pod2 = client.build("pod-1", _base_spec())
    assert pod2.kwargs["spec"].kwargs["security_context"] is None


def test_build_pod_body_merges_pod_labels(client):
    """用户 pod_labels 与系统键合并；系统键后写强制胜出。"""
    from agent_runtime.resource_manager.models import POD_LABEL_KEY, POD_LABEL_VALUE

    spec = _base_spec(pod_labels={
        "team": "platform",
        "app": "should-not-win",
        POD_LABEL_KEY: "should-not-win",
    })
    pod = client.build("pod-xyz", spec)
    labels = pod.kwargs["metadata"].kwargs["labels"]
    assert labels["team"] == "platform"
    assert labels["app"] == "pod-xyz"
    assert labels[POD_LABEL_KEY] == POD_LABEL_VALUE
    # 缺省:仅系统两键
    plain = client.build("pod-abc", _base_spec()).kwargs["metadata"].kwargs["labels"]
    assert plain == {POD_LABEL_KEY: POD_LABEL_VALUE, "app": "pod-abc"}


def test_build_pod_body_nfs_shared_across_containers(client):
    """同 server+path 的 NFS 共享跨主/sidecar 只建一个卷,复用卷名。"""
    sc = dict(
        JIUWENBOX,
        nfs_mounts=[
            {
                "server": "nfs.example",
                "path": "/export",
                "mount_path": "/var/lib/box",
                "read_only": True,
            }
        ],
    )
    pod = client.build("pod-1", _base_spec(sidecars=[sc]))
    ps = pod.kwargs["spec"].kwargs
    nfs_vols = [v for v in ps["volumes"] if "nfs" in v.kwargs]
    assert len(nfs_vols) == 1
    assert nfs_vols[0].kwargs["name"] == "nfs-agent-0-0"  # 首现=主容器(idx 0)
    assert nfs_vols[0].kwargs["nfs"].kwargs == {
        "server": "nfs.example",
        "path": "/export",
    }
    box_mounts = {
        m.kwargs["mount_path"]: m.kwargs
        for m in ps["containers"][1].kwargs["volume_mounts"]
    }
    assert box_mounts["/var/lib/box"]["name"] == "nfs-agent-0-0"
    assert box_mounts["/var/lib/box"]["read_only"] is True  # mount 级原样


# -------------------------------------------------------------- 跨容器同源卷共享

# pylint: disable=protected-access


def _prefix_volumes(pod, prefix: str) -> list:
    """收集 Pod 级指定前缀卷(简单过滤,保持调用方断言聚焦)。"""
    return [
        v
        for v in pod.kwargs["spec"].kwargs["volumes"]
        if v.kwargs["name"].startswith(f"{prefix}-")
    ]


def test_build_pod_body_dedupes_shared_hostpath_across_containers(client):
    """主容器与 sidecar 同 hostPath(同 path+type)→ 一个 Pod 级卷,两侧复用。"""
    shared_hp = [
        {
            "host_path": "/root/chenhui/jiuwenclaw",
            "mount_path": "/app/jiuwenswarm",
            "read_only": False,
            "host_path_type": "Directory",
        }
    ]
    sc = dict(JIUWENBOX, host_path_mounts=shared_hp)  # 与主容器同源
    spec = _base_spec(main_container=_main(host_path_mounts=shared_hp), sidecars=[sc])
    pod = client.build("pod-1", spec)
    pod_spec = pod.kwargs["spec"].kwargs

    hp_vols = _prefix_volumes(pod, "hp")
    assert len(hp_vols) == 1
    vol_name = hp_vols[0].kwargs["name"]
    assert hp_vols[0].kwargs["host_path"].kwargs == {
        "path": "/root/chenhui/jiuwenclaw",
        "type": "Directory",
    }
    mounts_by_container = {
        c.kwargs["name"]: [m.kwargs["name"] for m in c.kwargs["volume_mounts"]]
        for c in pod_spec["containers"]
    }
    assert mounts_by_container["agent"].count(vol_name) == 1
    assert mounts_by_container["jiuwenbox"].count(vol_name) == 1


def test_build_pod_body_hostpath_differs_by_type_not_shared(client):
    """同 path 不同 host_path_type:卷定义不同 → 不共享。"""
    hp_a = [
        {
            "host_path": "/data",
            "mount_path": "/a",
            "read_only": False,
            "host_path_type": "Directory",
        }
    ]
    sc = dict(
        JIUWENBOX,
        host_path_mounts=[
            {
                "host_path": "/data",
                "mount_path": "/b",
                "read_only": False,
                "host_path_type": None,
            }
        ],
    )
    spec = _base_spec(main_container=_main(host_path_mounts=hp_a), sidecars=[sc])
    pod = client.build("pod-1", spec)
    assert len(_prefix_volumes(pod, "hp")) == 2


def test_build_pod_body_dedupes_shared_configmap_across_containers(client):
    """同名同 items 的 ConfigMap 跨容器共享;同名不同 items 不共享。"""
    cm = [
        {
            "config_map_name": "app-config",
            "mount_path": "/etc/app",
            "read_only": True,
            "sub_path": None,
            "items": [{"key": "a", "path": "a"}],
        }
    ]
    sc = dict(JIUWENBOX, configmap_mounts=cm)
    spec = _base_spec(main_container=_main(configmap_mounts=cm), sidecars=[sc])
    pod = client.build("pod-1", spec)
    assert len(_prefix_volumes(pod, "cm")) == 1

    sc_diff = dict(
        JIUWENBOX,
        configmap_mounts=[
            {
                "config_map_name": "app-config",
                "mount_path": "/etc/app2",
                "read_only": True,
                "sub_path": None,
                "items": [{"key": "b", "path": "b"}],
            }
        ],
    )
    spec2 = _base_spec(main_container=_main(configmap_mounts=cm), sidecars=[sc_diff])
    pod2 = client.build("pod-2", spec2)
    assert len(_prefix_volumes(pod2, "cm")) == 2


def test_build_pod_body_mounts_secret_ca_for_main_and_sidecar(client):
    ca = [{"secret_name": "shared-ca-secret", "mount_path": "/etc/jiuwen-ca",
           "items": [{"key": "ca-bundle.pem", "path": "ca-bundle.pem"}]}]
    main = _main(secret_mounts=ca,
                 env={"SSL_CERT_FILE": "/etc/jiuwen-ca/ca-bundle.pem"})
    sidecar = dict(JIUWENBOX, secret_mounts=[dict(ca[0], mount_path="/etc/box-ca")])
    pod = client.build("pod-1", _base_spec(main_container=main, sidecars=[sidecar]))
    spec = pod.kwargs["spec"].kwargs
    volumes = _prefix_volumes(pod, "sec")
    assert len(volumes) == 1
    source = volumes[0].kwargs["secret"].kwargs
    assert source["secret_name"] == "shared-ca-secret"
    assert [item.kwargs for item in source["items"]] == [
        {"key": "ca-bundle.pem", "path": "ca-bundle.pem"}]
    for container, mount_path in zip(spec["containers"],
                                     ("/etc/jiuwen-ca", "/etc/box-ca")):
        mount = next(m.kwargs for m in container.kwargs["volume_mounts"]
                     if m.kwargs["mount_path"] == mount_path)
        assert mount["name"] == volumes[0].kwargs["name"]
        assert mount["read_only"] is True


@pytest.mark.parametrize("extra", [{}, {"items": None}, {"items": []}],
                         ids=["omitted", "null", "empty"])
def test_secret_empty_items_renders_shared_unfiltered_volume(client, extra):
    mount = {"secret_name": "shared-ca", "mount_path": "/etc/ca", **extra}
    spec = _base_spec(
        main_container=_main(secret_mounts=[mount]),
        sidecars=[dict(JIUWENBOX, secret_mounts=[mount])],
    )
    pod = client.build("pod-1", spec)
    volumes = _prefix_volumes(pod, "sec")
    assert len(volumes) == 1
    assert volumes[0].kwargs["secret"].kwargs == {
        "secret_name": "shared-ca", "items": None,
    }
    for container in pod.kwargs["spec"].kwargs["containers"]:
        mounted = next(m.kwargs for m in container.kwargs["volume_mounts"]
                       if m.kwargs["mount_path"] == "/etc/ca")
        assert mounted["name"] == volumes[0].kwargs["name"]
        assert mounted["read_only"] is True


# pylint: enable=protected-access


def test_enforce_refuses_missing_agentserver_secret_before_pod_creation():
    link = LinkMTLSConfig(
        mode=LinkMTLSMode.ENFORCE,
        identity=MTLSDeploymentIdentity("deployment", "binding", 1),
    )
    client = _TestPodClient(link_mtls_config=link)
    with pytest.raises(DeployFailed, match="AgentServer certificate Secret"):
        client.build("pod-1", _base_spec())


def test_build_pod_body_enforce_mounts_secret_only_into_main_container():
    link = LinkMTLSConfig(
        mode=LinkMTLSMode.ENFORCE,
        identity=MTLSDeploymentIdentity("deployment-1", "binding-1", 2),
        agentserver_secret="agentserver-link-tls",
    )
    client = _TestPodClient(link_mtls_config=link)

    pod = client.build(
        "pod-1",
        _base_spec(
            main_container=_main(security_context={"run_as_user": 0}),
            sidecars=[JIUWENBOX],
        ),
    )
    pod_spec = pod.kwargs["spec"].kwargs
    main, sidecar = pod_spec["containers"]

    assert pod_spec["subdomain"] == "jiuwenswarm-agentserver"
    assert pod_spec["hostname"] == "pod-1"
    assert main.kwargs["readiness_probe"].kwargs["tcp_socket"].kwargs == {"port": 8086}
    assert "http_get" not in main.kwargs["readiness_probe"].kwargs
    env = {item.kwargs["name"]: item.kwargs["value"] for item in main.kwargs["env"]}
    assert env["JIUWENSWARM_LINK_MTLS_MODE"] == "enforce"
    assert env["JIUWENSWARM_LINK_MTLS_PROFILE"].endswith("/profile.json")
    assert env["JIUWENSWARM_LINK_MTLS_CERT_FILE"].endswith("/tls.crt")
    assert any(
        volume.kwargs.get("secret")
        and volume.kwargs["secret"].kwargs["secret_name"] == "agentserver-link-tls"
        for volume in pod_spec["volumes"]
    )
    secret = next(
        v.kwargs["secret"] for v in pod_spec["volumes"] if v.kwargs.get("secret")
    )
    assert secret.kwargs["default_mode"] == 0o400
    assert any(
        mount.kwargs["name"] == "jiuwenswarm-link-mtls"
        for mount in main.kwargs["volume_mounts"]
    )
    assert all(
        mount.kwargs["name"] != "jiuwenswarm-link-mtls"
        for mount in sidecar.kwargs["volume_mounts"]
    )
    # Multiple AgentServers in this binding receive the SAME AgentServer role
    # material from Runtime, not Runtime's own private key or a per-Pod identity.
    second = client.build(
        "pod-2",
        _base_spec(
            main_container=_main(security_context={"run_as_user": 0}),
            sidecars=[JIUWENBOX],
        ),
    )
    second_spec = second.kwargs["spec"].kwargs
    second_main = second_spec["containers"][0].kwargs
    second_env = {
        item.kwargs["name"]: item.kwargs["value"] for item in second_main["env"]
    }
    assert (
        second_env["JIUWENSWARM_LINK_MTLS_PROFILE"]
        == env["JIUWENSWARM_LINK_MTLS_PROFILE"]
    )
    assert any(
        volume.kwargs.get("secret")
        and volume.kwargs["secret"].kwargs["secret_name"] == "agentserver-link-tls"
        for volume in second_spec["volumes"]
    )


@pytest.mark.parametrize("uid", [None, 1000])
@pytest.mark.parametrize("sync_sidecar", [False, True])
def test_private_material_helpers_preserve_image_uid_and_unrelated_volumes(
    uid, sync_sidecar, monkeypatch,
):
    monkeypatch.delenv("AGENT_RUNTIME_LINK_MTLS_SYNC_SIDECAR", raising=False)
    if sync_sidecar:
        monkeypatch.setenv("AGENT_RUNTIME_LINK_MTLS_SYNC_SIDECAR", "on")
    link = LinkMTLSConfig(
        mode=LinkMTLSMode.ENFORCE,
        identity=MTLSDeploymentIdentity("deployment", "binding", 1),
        agentserver_secret="agentserver-link-tls",
    )
    client = _TestPodClient(link_mtls_config=link)
    pod = client.build(
        "pod-1",
        _base_spec(
            main_container=_main(security_context={"run_as_user": uid}),
            sidecars=[JIUWENBOX],
        ),
    )
    spec = pod.kwargs["spec"].kwargs
    main, box, *helpers = [c.kwargs for c in spec["containers"]]
    assert [helper["name"] for helper in helpers] == (
        ["link-material-sync"] if sync_sidecar else []
    )
    init = spec["init_containers"][0].kwargs
    assert spec.get("security_context") is None  # do not invent Pod fsGroup/chown
    for trusted in (init, *helpers):
        assert trusted["image"] == main["image"]
        assert trusted["security_context"].kwargs.get("run_as_user") == uid
        assert trusted["security_context"].kwargs["allow_privilege_escalation"] is False
        assert {v.kwargs["mount_path"] for v in trusted["volume_mounts"]} == {
            "/run/link-source",
            "/run/link-owned",
        }
        assert "env" not in trusted  # never copy business credentials
    assert init["command"][-1] == "--once"
    assert all(
        "link-mtls-source" not in m.kwargs["name"] for m in main["volume_mounts"]
    )
    assert all("link-mtls" not in m.kwargs["name"] for m in box["volume_mounts"])
    env = {e.kwargs["name"]: e.kwargs["value"] for e in main["env"]}
    assert env["JIUWENSWARM_LINK_MTLS_PROFILE"].endswith(
        "/private/identity/profile.json"
    )
    assert env["JIUWENSWARM_LINK_MTLS_KEY_FILE"].endswith("/private/identity/tls.key")
    tls_mount = next(
        m.kwargs
        for m in main["volume_mounts"]
        if m.kwargs["name"] == "jiuwenswarm-link-mtls"
    )
    assert tls_mount["read_only"] is True


@pytest.mark.parametrize("name", ["link-material-sync", "link-material-init"])
def test_reject_material_helper_name_collision(name):
    link = LinkMTLSConfig(
        mode=LinkMTLSMode.ENFORCE,
        identity=MTLSDeploymentIdentity("deployment", "binding", 1),
        agentserver_secret="tls",
    )
    client = _TestPodClient(link_mtls_config=link)
    with pytest.raises(DeployFailed, match="reserved"):
        client.build("pod-1", _base_spec(main_container=_main(name=name)))


# -------------------------------------------------------------- Lite/OCP 专用安全字段（A/B）
from agent_runtime.config import LiteSecurityApproval  # noqa: E402

LITE_TYPE = "jiuwenbox_lite_selinux.process"
LITE_PROFILE = "jiuwenbox-lite-seccomp.json"
LITE_IMAGE = "sandbox:0.0.1@sha256:abcd"
LITE_POLICY_PATH = (
    "/app/jiuwenswarm/jiuwenbox/src/jiuwenbox/configs/lite-policy.yaml")


def _lite_sidecar(**overrides) -> dict:
    sc = {
        "privileged": False, "run_as_non_root": True,
        "allow_privilege_escalation": False,
        "capabilities_add": [], "capabilities_drop": ["ALL"],
        "seccomp_unconfined": True,
        "apparmor_unconfined": True, "selinux_type": LITE_TYPE,
        "seccomp_localhost_profile": None,
    }
    side = {
        "name": "jiuwenbox",
        "image": LITE_IMAGE,
        "env": {
            "JIUWENBOX_LISTEN": "http://0.0.0.0:8321",
            "JIUWENSWARM_DATA_DIR": "/home/app/.jiuwenswarm",
            "JIUWENBOX_POLICY_PATH": LITE_POLICY_PATH,
            "TZ": "Asia/Shanghai",
        },
        "security_context": sc,
        "empty_dir_mounts": [
            {"volume_name": "jiuwenswarm-home",
             "mount_path": "/home/app/.jiuwenswarm", "read_only": False},
        ],
    }
    side.update(overrides)
    return side


def _approval(stage: str) -> LiteSecurityApproval:
    return LiteSecurityApproval(
        selinux_type=LITE_TYPE,
        approved_image=LITE_IMAGE,
        seccomp_localhost_profile=LITE_PROFILE if stage == "local" else None,
    )


def _lite_client(stage: str | None) -> _TestPodClient:
    return _TestPodClient(
        default_namespace="zgs",
        lite_security=_approval(stage) if stage else None,
    )


def test_lite_stage_a_renders_selinux_type_and_keeps_unconfined(client):
    spec = _base_spec(namespace="", sidecars=[_lite_sidecar()])
    pod = _lite_client("type").build("pod-1", spec)
    pod_spec = pod.kwargs["spec"].kwargs
    main, box = pod_spec["containers"]
    assert main.kwargs["security_context"] is None
    sec = box.kwargs["security_context"].kwargs
    assert sec["se_linux_options"].kwargs == {"type": LITE_TYPE}
    assert sec["seccomp_profile"].kwargs == {"type": "Unconfined"}
    # Lite sidecar stays rootless.
    assert sec["run_as_non_root"] is True
    assert sec["allow_privilege_escalation"] is False
    assert set(sec["capabilities"].kwargs.get("add") or []) == set()
    assert set(sec["capabilities"].kwargs["drop"]) == {"ALL"}


def test_lite_stage_b_renders_localhost_profile(client):
    side = _lite_sidecar()
    side["security_context"]["seccomp_unconfined"] = False
    side["security_context"]["seccomp_localhost_profile"] = LITE_PROFILE
    spec = _base_spec(namespace="", sidecars=[side])
    pod = _lite_client("local").build("pod-1", spec)
    box = pod.kwargs["spec"].kwargs["containers"][1]
    sec = box.kwargs["security_context"].kwargs
    assert sec["se_linux_options"].kwargs == {"type": LITE_TYPE}
    assert sec["seccomp_profile"].kwargs == {
        "type": "Localhost", "localhost_profile": LITE_PROFILE}


def test_lite_no_approval_template_without_fields_unchanged(client):
    # 批准配置启用，但模板不含 jiuwenbox sidecar：保持原有行为
    pod = _lite_client("type").build("pod-1", _base_spec(namespace="", sidecars=[]))
    assert [c.kwargs["name"] for c in pod.kwargs["spec"].kwargs["containers"]] == ["agent"]


def test_lite_fields_without_runtime_approval_rejected(client):
    spec = _base_spec(namespace="", sidecars=[_lite_sidecar()])
    with pytest.raises(DeployFailed, match="no approved Lite security configuration"):
        client.build("pod-1", spec)


@pytest.mark.parametrize("stage,side_overrides,spec_overrides,match", [
    ("type", {"security_context": {**_lite_sidecar()["security_context"],
                                   "selinux_type": None}}, {},
     "missing approved Lite security fields"),
    ("type", {"security_context": {**_lite_sidecar()["security_context"],
                                   "selinux_type": "other.process"}}, {}, "SELinux type"),
    ("local", {}, {}, "seccomp profile"),  # 缺 Localhost 文件名
    ("type", {"security_context": {**_lite_sidecar()["security_context"],
                                   "seccomp_localhost_profile": LITE_PROFILE}}, {}, "seccomp"),
    ("type", {"image": "evil/image:1"}, {}, "not approved"),
    ("type", {}, {"namespace": "other-ns"}, "approved project"),
    ("type", {}, {"namespace": "default"}, "approved project"),
    ("type", {"command": ["/bin/sh"]}, {}, "command or args"),
    ("type", {"args": ["-c", "id"]}, {}, "command or args"),
    ("type", {"host_path_mounts": [
        {"host_path": "/", "mount_path": "/host", "read_only": False,
         "host_path_type": None}]}, {}, "hostPath"),
    ("type", {"pvc_mounts": [
        {"claim_name": "data", "mount_path": "/data", "read_only": False}]},
     {}, "outside the approved Lite"),
    ("type", {"env": {**_lite_sidecar()["env"], "LD_PRELOAD": "/x.so"}}, {},
     "unapproved keys"),
    ("type", {"env": {**_lite_sidecar()["env"],
                      "JIUWENBOX_POLICY_PATH": "/tmp/evil.yaml"}}, {},
     "managed lite-policy.yaml"),
    ("type", {"security_context": {**_lite_sidecar()["security_context"],
                                   "capabilities_add": ["SYS_ADMIN"]}},
     {}, "unapproved capabilities"),
    ("type", {"security_context": {**_lite_sidecar()["security_context"],
                                   "privileged": True}}, {}, "privileged"),
])
def test_lite_target_contract_rejections(client, stage, side_overrides,
                                          spec_overrides, match):
    side = _lite_sidecar()
    side.update(side_overrides)
    spec = _base_spec(namespace="", sidecars=[side])
    spec.update(spec_overrides)
    with pytest.raises(DeployFailed, match=match):
        _lite_client(stage).build("pod-1", spec)


def test_lite_fields_leaking_to_main_init_or_other_sidecar_rejected(client):
    bad_side = _lite_sidecar()
    # main 带新字段
    main = _main(security_context={
        "selinux_type": LITE_TYPE, "seccomp_unconfined": True})
    with pytest.raises(DeployFailed, match="only allowed on the 'jiuwenbox' sidecar"):
        _lite_client("type").build("pod-1", _base_spec(namespace="", main_container=main,
                                                       sidecars=[_lite_sidecar()]))
    # init 带新字段
    init = dict(deepcopy(bad_side), name="jiuwenbox")
    with pytest.raises(DeployFailed, match="not allowed on init containers"):
        _lite_client("type").build("pod-1", _base_spec(
            namespace="", sidecars=[_lite_sidecar()], init_sidecars=[init]))
    # 其他名字 sidecar 带新字段
    other = deepcopy(bad_side)
    other["name"] = "helper"
    with pytest.raises(DeployFailed, match="only allowed on the 'jiuwenbox' sidecar"):
        _lite_client("type").build("pod-1", _base_spec(
            namespace="", sidecars=[_lite_sidecar(), other]))


def test_lite_conflicting_seccomp_settings_rejected():
    side = _lite_sidecar()
    side["security_context"]["seccomp_unconfined"] = True
    side["security_context"]["seccomp_localhost_profile"] = LITE_PROFILE
    spec = _base_spec(namespace="", sidecars=[side])
    with pytest.raises(DeployFailed, match="does not match the approved Localhost profile"):
        _lite_client("local").build("pod-1", spec)


@pytest.mark.parametrize("stage,managed", [(None, False), ("type", False), ("type", True)])
def test_server_selects_lite_service_account(stage, managed):
    spec = _base_spec(namespace="", sidecars=[_lite_sidecar()] if managed else [])
    spec["service_account_name"] = "untrusted"
    pod_spec = _lite_client(stage).build("pod-1", spec).kwargs["spec"].kwargs
    assert pod_spec.get("service_account_name") == ("jiuwenbox-lite-sa" if managed else None)
    assert pod_spec.get("automount_service_account_token") is (False if managed else None)


@pytest.mark.parametrize("existing", ["", "jiuwenswarm-agent-rpc", "jiuwenswarm-agent-rpc-verifier"])
@pytest.mark.parametrize("configured", ["jiuwenswarm-agent-rpc", "jiuwenswarm-agent-rpc-verifier"])
def test_rpc_secret_upgrades_stock_main_once(client, monkeypatch, existing, configured):
    monkeypatch.setenv("AGENT_RUNTIME_AGENT_RPC_SECRET", configured)
    sources = [{"config_map_ref": {"name": "jiuwenswarm-agentserver-env"}}]
    if existing:
        sources.append({"secret_ref": {"name": existing}})
    spec = _base_spec(
        main_container=_main(name="jiuwenswarm-agentserver", env_from=sources),
        sidecars=[JIUWENBOX],
    )
    pod = client.build("pod-1", spec)
    main, sidecar = pod.kwargs["spec"].kwargs["containers"]
    assert not sidecar.kwargs["env_from"]
    rendered = main.kwargs["env_from"]
    assert len(rendered) == 2
    assert rendered[1].kwargs["secret_ref"].kwargs["name"] == "jiuwenswarm-agent-rpc-verifier"
    assert len(sources) == 1 + int(bool(existing))


def test_rpc_upgrade_changes_only_stock_pod_version(monkeypatch):
    from agent_runtime.spec_fields import deploy_fingerprint

    sources = [{"config_map_ref": {"name": "jiuwenswarm-agentserver-env"}}]
    stock = _base_spec(main_container=_main(name="jiuwenswarm-agentserver", env_from=sources))
    custom = _base_spec(main_container=_main(env_from=sources))
    monkeypatch.delenv("AGENT_RUNTIME_AGENT_RPC_SECRET", raising=False)
    old, other = deploy_fingerprint(stock), deploy_fingerprint(custom)
    monkeypatch.setenv("AGENT_RUNTIME_AGENT_RPC_SECRET", "jiuwenswarm-agent-rpc-verifier")
    assert deploy_fingerprint(stock) != old
    assert deploy_fingerprint(custom) == other
    assert len(sources) == 1
