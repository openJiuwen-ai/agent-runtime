# coding: utf-8
"""template 字段分类（SM 与 RM 共享的静态定义，非跨模块数据交换）。

- DEPLOY_FIELDS   deploy 子集（A 类字段）：值被烘焙进运行中的 Pod，变更需日落。
- POLICY_FIELDS   策略字段（B 类）：控制面读时使用，变更不日落老 Pod。

2026-09 统一规范形起，容器级配置以**整体**进指纹：
``main_container`` / ``sidecars``（containers.py canonical，缺省键全填满）。
**加/改容器字段不再动本文件**——canonical 整体序列化进 deploy_ver,
只需改 containers.py（canonical 定义）+ RM 渲染分支。RM 侧对旧缓存
（缺新键的 pod_spec_json）以 containers.normalize_pod_spec 补缺省后
得到一致的新结构；跨版本保留已存 hash 还需 deploy_fingerprint 的空字段投影。

deploy_ver = DEPLOY_VER_FIELDS 的 hash 指纹（不含 kubeconfig——虽在 deploy
子集但例外：只影响新 deploy 操作，不日落）。SM（Template.deploy_ver）与 RM
（pod_spec 指纹）必须用同一字段集与算法（util.fingerprint）。
"""

from __future__ import annotations

import os
from typing import Any

from .containers import normalize_pod_spec
from .util import fingerprint

DEPLOY_FIELDS: tuple[str, ...] = (
    # Pod 级字段（模板表模板级行列）
    "namespace",
    "node_name",
    "fs_group",            # Pod 级 securityContext.fsGroup(变更需重部署 Pod)
    "pod_name",
    "sse_path",             # gateway 直连 URL 路径段（RM 拼 pod_sse_url）
    "pod_labels",           # 自定义 Pod labels（系统键渲染期强制覆盖）
    # 容器级（canonical 整体；主容器含 nfs/sse 端口/探针等,sidecars 为
    # name 升序 canonical 列表,None = 无 sidecar）
    "main_container",
    "sidecars",
    # init 形态 sidecar（2026-12 initContainer 模式;**保序**列表——下发顺序
    # 即 k8s initContainers 启动顺序,重排 = 行为变化,必须进指纹）
    "init_sidecars",
)

# deploy 指纹涵盖字段（deploy 子集 + ready 超时参数——影响 deploy 行为与版本）
DEPLOY_VER_FIELDS: tuple[str, ...] = DEPLOY_FIELDS + ("ready_timeout", "ready_poll_interval")

# 策略字段（B 类）
POLICY_FIELDS: tuple[str, ...] = (
    "scope_concurrency",
    "pod_concurrency",
    "session_ttl",
    "pod_ttl",
    "min_idle_pods",
    "periodic_refresh_enabled",
    "periodic_refresh_times",
    "periodic_refresh_timezone",
)


def agent_rpc_secret_name() -> str:
    secret = os.getenv("AGENT_RUNTIME_AGENT_RPC_SECRET", "").strip()
    return "jiuwenswarm-agent-rpc-verifier" if secret == "jiuwenswarm-agent-rpc" else secret


def is_stock_agentserver(main: dict[str, Any]) -> bool:
    return main.get("name") == "jiuwenswarm-agentserver" and any(
        (item.get("config_map_ref") or {}).get("name") == "jiuwenswarm-agentserver-env"
        for item in main.get("env_from") or []
    )


def with_agent_rpc_secret(main: dict[str, Any]) -> dict[str, Any]:
    """Project the same stock-template upgrade into rendering, storage and Pod versioning."""
    secret = agent_rpc_secret_name()
    if not secret or not is_stock_agentserver(main):
        return main
    sources = main["env_from"]
    # Manager may still hold an old envFrom. Never append a verifier alongside the bearer.
    retained = [item for item in sources
                if (item.get("secret_ref") or {}).get("name") not in {"jiuwenswarm-agent-rpc", secret}]
    return dict(main, env_from=[*retained, {"secret_ref": {"name": secret}}])


def deploy_fingerprint(spec: dict[str, Any]) -> str:
    """SM/RM 共用部署指纹；无 Secret 时兼容新增该字段之前的版本。

    缺省补齐只解决旧配置重新计算的一致性。已注册 Pod 的 hash 不会重算，
    因此空 secret_mounts 只在指纹投影中省略；非空挂载完整参与计算。
    空 ``pod_labels``（``{}`` / 缺省）投影为 None 后被 fingerprint 过滤，
    与本字段上线前的指纹对齐，避免存量误日落。
    同理（2026-12 initContainer 模式）：容器 ``restart_policy`` 与探针
    ``command`` 为 None（未配置）时投影省略——fingerprint 只滤顶层 None，
    嵌套 None 会进入序列化，必须显式弹出才能与新增字段前的存量 hash 相等；
    实际配置了值（init 形态重启策略 / exec 探针命令）则指纹变化并触发日落。
    同理（2026-12 CSI 挂载族）：空 ``csi_mounts`` 投影省略——该挂载族晚于
    存量 Pod 上线，normalize_pod_spec 补的 ``[]`` 缺省不得改变旧配置 hash。
    原始配置和渲染规范形保留字段，调用方的字典不会被修改。
    """
    normalized = normalize_pod_spec(spec)
    # On startup or config sync, retire old Pods through the normal session drain.
    if isinstance(normalized.get("main_container"), dict):
        normalized["main_container"] = with_agent_rpc_secret(normalized["main_container"])
    containers = [normalized.get("main_container"),
                  *(normalized.get("sidecars") or []),
                  *(normalized.get("init_sidecars") or [])]
    for container in containers:
        if not isinstance(container, dict):
            continue
        if container.get("secret_mounts") == []:
            container.pop("secret_mounts")
        if container.get("csi_mounts") == []:
            container.pop("csi_mounts")
        if container.get("restart_policy") is None:
            container.pop("restart_policy", None)
        probe = container.get("readiness_probe")
        if isinstance(probe, dict) and probe.get("command") is None:
            probe.pop("command")
        secctx = container.get("security_context")
        if isinstance(secctx, dict):
            projected_secctx = dict(secctx)
            for key in ("selinux_type", "seccomp_localhost_profile",
                        "run_as_non_root", "allow_privilege_escalation"):
                if projected_secctx.get(key) is None:
                    projected_secctx.pop(key, None)
            container["security_context"] = projected_secctx
    projected = {name: normalized.get(name) for name in DEPLOY_VER_FIELDS}
    if projected.get("pod_labels") == {}:
        projected["pod_labels"] = None
    return fingerprint(projected)
