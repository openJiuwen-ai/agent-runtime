# coding: utf-8
"""Runtime 侧 Lite/OCP 专用安全字段的信任边界校验。

批准值（SELinux type / Localhost seccomp 文件名 / 目标镜像）来自管理员控制
的 Runtime Deployment 环境变量；这里只核验实际待建 Pod 的规格是否严格符合
批准值，防止同名 sidecar / 普通模板 / 其他 namespace 滥用专用安全配置。
"""

from __future__ import annotations

from typing import Any

from ..config import LiteSecurityApproval
from ..errors import DeployFailed

LITE_SIDECAR_NAME = "jiuwenbox"
LITE_POLICY_PATH = (
    "/app/jiuwenswarm/jiuwenbox/src/jiuwenbox/configs/lite-policy.yaml")
LITE_ALLOWED_ENV_KEYS = frozenset({
    "JIUWENBOX_LISTEN", "JIUWENBOX_POLICY_PATH", "JIUWENSWARM_DATA_DIR",
    "TZ", "POD_NAME",
})
LITE_ALLOWED_CAPABILITIES = frozenset()
LITE_MOUNT_ROOT = "/home/app/.jiuwenswarm"
_MOUNT_KEYS = (
    "host_path_mounts", "configmap_mounts", "secret_mounts", "pvc_mounts",
    "nfs_mounts", "empty_dir_mounts", "csi_mounts",
)
_LITE_KEYS = ("selinux_type", "seccomp_localhost_profile")


def _has_lite_fields(container: Any) -> bool:
    if not isinstance(container, dict):
        return False
    secctx = container.get("security_context")
    if not isinstance(secctx, dict):
        return False
    return any(secctx.get(key) is not None for key in _LITE_KEYS)


def _containers(spec: dict[str, Any]) -> tuple[Any, list[Any], list[Any]]:
    main = spec.get("main_container")
    sidecars = spec.get("sidecars")
    sidecars = sidecars if isinstance(sidecars, list) else []
    init = spec.get("init_sidecars")
    init = init if isinstance(init, list) else []
    return main, sidecars, init


def precheck_lite_security(
        spec: Any, approval: LiteSecurityApproval | None) -> None:
    """在 normalize 之前检查原始 spec，避免损坏目标被宽容归一静默丢弃。"""
    if not isinstance(spec, dict):
        raise DeployFailed("pod spec must be an object")
    main, sidecars, init = _containers(spec)
    containers = [main, *sidecars, *init]
    for container in containers:
        if _has_lite_fields(container):
            if approval is None:
                raise DeployFailed(
                    "pod requests Lite security fields but runtime has no "
                    "approved Lite security configuration")
            if not isinstance(container, dict):
                raise DeployFailed("Lite security fields on malformed container")
            if container is main:
                raise DeployFailed(
                    "Lite security fields are only allowed on the "
                    f"{LITE_SIDECAR_NAME!r} sidecar, not the main container")
            if container in init:
                raise DeployFailed(
                    "Lite security fields are not allowed on init containers")
            if container.get("name") != LITE_SIDECAR_NAME:
                raise DeployFailed(
                    f"Lite security fields are only allowed on the "
                    f"{LITE_SIDECAR_NAME!r} sidecar, got "
                    f"{container.get('name')!r}")
    # normalize 会丢弃缺 name/image 的坏 sidecar：明确拒绝损坏的目标，不静默跳过
    if approval is not None:
        for container in [main, *sidecars, *init]:
            if isinstance(container, dict) and container.get("name") == LITE_SIDECAR_NAME:
                if not isinstance(container.get("image"), str) or not container.get("image"):
                    raise DeployFailed(
                        "malformed Lite sidecar: image is required")
        if isinstance(main, dict) and main.get("name") == LITE_SIDECAR_NAME:
            raise DeployFailed(
                f"{LITE_SIDECAR_NAME!r} must be a normal sidecar container, "
                "not the main container")
        for container in init:
            if isinstance(container, dict) and container.get("name") == LITE_SIDECAR_NAME:
                raise DeployFailed(
                    f"{LITE_SIDECAR_NAME!r} must be a normal sidecar container, "
                    "not an init container")


def _mount_paths(container: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in _MOUNT_KEYS:
        for mount in container.get(key) or []:
            if isinstance(mount, dict) and isinstance(mount.get("mount_path"), str):
                paths.append(mount["mount_path"])
    return paths


def _verify_target(target: dict[str, Any], approval: LiteSecurityApproval) -> None:
    if target.get("image") != approval.approved_image:
        raise DeployFailed(
            "jiuwenbox sidecar image is not approved for Lite security "
            f"settings: got {target.get('image')!r}")
    env = target.get("env")
    if not isinstance(env, dict):
        raise DeployFailed("jiuwenbox sidecar env is malformed")
    if env.get("JIUWENBOX_POLICY_PATH") != LITE_POLICY_PATH:
        raise DeployFailed(
            "jiuwenbox sidecar JIUWENBOX_POLICY_PATH must be the managed "
            f"lite-policy.yaml path {LITE_POLICY_PATH!r}")
    if set(env) - LITE_ALLOWED_ENV_KEYS:
        raise DeployFailed(
            "jiuwenbox sidecar env contains unapproved keys: "
            f"{sorted(set(env) - LITE_ALLOWED_ENV_KEYS)}")
    if target.get("command") is not None or target.get("args") is not None:
        raise DeployFailed(
            "jiuwenbox sidecar must not override command or args for approved "
            "Lite security settings")
    if target.get("host_path_mounts"):
        raise DeployFailed(
            "jiuwenbox sidecar must not use hostPath mounts for approved "
            "Lite security settings")
    for path in _mount_paths(target):
        if path != LITE_MOUNT_ROOT and not path.startswith(LITE_MOUNT_ROOT + "/"):
            raise DeployFailed(
                "jiuwenbox sidecar mount path is outside the approved Lite "
                f"workspace root: {path!r}")
    secctx = target.get("security_context")
    if not isinstance(secctx, dict):
        raise DeployFailed("jiuwenbox sidecar is missing security_context")
    if secctx.get("privileged"):
        raise DeployFailed("Lite sidecar must not be privileged")
    if secctx.get("run_as_non_root") is not True:
        raise DeployFailed("Lite sidecar must set run_as_non_root=true")
    if secctx.get("allow_privilege_escalation") is not False:
        raise DeployFailed(
            "Lite sidecar must set allow_privilege_escalation=false")
    if "ALL" not in set(secctx.get("capabilities_drop") or []):
        raise DeployFailed("Lite sidecar must drop ALL capabilities")
    caps = set(secctx.get("capabilities_add") or [])
    if not caps <= LITE_ALLOWED_CAPABILITIES:
        raise DeployFailed(
            f"Lite sidecar requests unapproved capabilities: {sorted(caps - LITE_ALLOWED_CAPABILITIES)}")
    selinux_type = secctx.get("selinux_type")
    if selinux_type != approval.selinux_type:
        raise DeployFailed(
            "Lite sidecar SELinux type does not match the approved runtime "
            f"configuration: got {selinux_type!r}, expected {approval.selinux_type!r}")
    local_profile = secctx.get("seccomp_localhost_profile")
    if approval.seccomp_localhost_profile:
        if (local_profile != approval.seccomp_localhost_profile
                or secctx.get("seccomp_unconfined")):
            raise DeployFailed(
                "Lite sidecar seccomp profile does not match the approved "
                f"Localhost profile {approval.seccomp_localhost_profile!r}")
    else:
        if local_profile is not None or not secctx.get("seccomp_unconfined"):
            raise DeployFailed(
                "Lite sidecar seccomp must remain Unconfined unless a "
                "Localhost profile is approved")


def verify_lite_security(
        spec: dict[str, Any], approval: LiteSecurityApproval | None,
        default_namespace: str) -> str | None:
    """归一化后的最终 Pod spec 核验（授权、角色、镜像、namespace、批准值）。"""
    main, sidecars, init = _containers(spec)
    all_containers = [main, *sidecars, *init]
    any_lite_fields = any(_has_lite_fields(c) for c in all_containers if isinstance(c, dict))
    if approval is None and not any_lite_fields:
        # 未启用新配置且无新字段：完全保持既有行为（含同名 init sidecar 等旧用例）
        return None
    target_sidecars = [
        sc for sc in sidecars
        if isinstance(sc, dict) and sc.get("name") == LITE_SIDECAR_NAME
    ]
    init_targets = [
        sc for sc in init
        if isinstance(sc, dict) and sc.get("name") == LITE_SIDECAR_NAME
    ]
    if approval is not None:
        if isinstance(main, dict) and main.get("name") == LITE_SIDECAR_NAME:
            raise DeployFailed(
                f"{LITE_SIDECAR_NAME!r} must be a normal sidecar container, "
                "not the main container")
        if init_targets:
            raise DeployFailed(
                f"{LITE_SIDECAR_NAME!r} must be a normal sidecar container, "
                "not an init container")
    if len(target_sidecars) > 1:
        raise DeployFailed(
            f"duplicate {LITE_SIDECAR_NAME!r} sidecar containers")
    target = target_sidecars[0] if target_sidecars else None

    others = [main, *[sc for sc in sidecars if sc is not target], *init]
    for container in others:
        if _has_lite_fields(container):
            raise DeployFailed(
                "Lite security fields leaked outside the managed jiuwenbox "
                f"sidecar: {container.get('name') if isinstance(container, dict) else container!r}")

    if target is None:
        if approval is None:
            return None
        # 没有 jiuwenbox sidecar 的普通模板保持原有行为（即使批准配置已开启）
        return None
    if approval is None:
        if _has_lite_fields(target):
            raise DeployFailed(
                "jiuwenbox sidecar requests Lite security fields but runtime "
                "has no approved Lite security configuration")
        return None
    resolved_ns = spec.get("namespace") or default_namespace
    if resolved_ns != default_namespace:
        raise DeployFailed(
            "Lite sidecar template namespace is not the approved project: "
            f"got {resolved_ns!r}, expected {default_namespace!r}")
    if not _has_lite_fields(target):
        raise DeployFailed(
            "managed jiuwenbox sidecar is missing approved Lite security fields")
    _verify_target(target, approval)
    return "jiuwenbox-lite-sa"
