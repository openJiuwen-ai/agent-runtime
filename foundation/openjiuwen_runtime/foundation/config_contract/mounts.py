# coding: utf-8
"""容器卷挂载(hostPath / ConfigMap / Secret / PVC / NFS / CSI)——SM 校验/归一 + RM 渲染共享。

校验实现放在 foundation,Manager 保存前预检与 Runtime config_sync 使用同一套
规则(issue #203)。

主 agent 容器与 sidecar 容器的 hostPath、ConfigMap、Secret、PVC、NFS、
emptyDir、CSI 挂载共用同一套规范形与校验;SM、RM 与 Manager 共用本模块,不引入
SM↔RM 相互 import(与 spec_fields/sidecars 同款顶层共享先例)。

指纹不变式(★,同 sidecars.py):规范形填满全部默认键 + 列表按 mount_path 升序;
「显式给默认值」与「省略键」、「下发顺序重排」必须产生同一 deploy_ver。
None 与空列表统一为 None——util.fingerprint 只滤 None。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from .errors import fail, is_contract_error

# K8s 资源名(ConfigMap/PVC):DNS subdomain,取保守子集校验(非空 + 长度)
_K8S_RESOURCE_NAME_RE = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")
_MAX_RESOURCE_NAME_LEN = 253

_HOST_PATH_TYPES = frozenset({
    "Directory", "DirectoryOrCreate", "File", "FileOrCreate",
    "Socket", "CharDevice", "BlockDevice",
})

_MOUNT_KEYS_BY_TYPE = {
    "host_path_mounts": frozenset(
        {"host_path", "mount_path", "read_only", "host_path_type"}),
    "configmap_mounts": frozenset(
        {"config_map_name", "mount_path", "sub_path", "items", "read_only"}),
    "secret_mounts": frozenset(
        {"secret_name", "mount_path", "sub_path", "items", "read_only"}),
    "pvc_mounts": frozenset({"claim_name", "mount_path", "read_only"}),
    "nfs_mounts": frozenset({"server", "path", "mount_path", "read_only"}),
    "empty_dir_mounts": frozenset({"volume_name", "mount_path", "read_only"}),
    "csi_mounts": frozenset(
        {"driver", "volume_attributes", "mount_path", "read_only"}),
}


def _check_mount_path(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.startswith("/"):
        raise fail(
            f"{where} requires an absolute mount_path, got {value!r}")
    return value


def _check_bool(value: Any, where: str, key: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise fail(f"{where}.{key} must be a boolean, got {value!r}")
    return value


def _check_sub_path(value: Any, where: str) -> Optional[str]:
    """sub_path / items[].path:相对路径(不得以 / 开头,K8s subPath 语义)。"""
    if value is None:
        return None
    if not isinstance(value, str) or not value or value.startswith("/"):
        raise fail(
            f"{where} must be a non-empty relative path (no leading '/'), "
            f"got {value!r}")
    return value


def _check_resource_name(value: Any, where: str, key: str) -> str:
    if (not isinstance(value, str)
            or not _K8S_RESOURCE_NAME_RE.match(value)
            or len(value) > _MAX_RESOURCE_NAME_LEN):
        raise fail(
            f"{where}.{key} must be a valid k8s resource name "
            f"(lowercase alphanumeric, '-' or '.'), got {value!r}")
    return value


def check_resource_name(value: Any, where: str) -> str:
    """公开别名:K8s 资源名校验(ConfigMap/Secret/PVC 名共用,envFrom ref 复用)。"""
    return _check_resource_name(value, where, "name")


def _unknown_keys(item: dict, kind: str, where: str) -> None:
    unknown = set(item) - _MOUNT_KEYS_BY_TYPE[kind]
    if unknown:
        raise fail(
            f"{where} unknown keys {sorted(unknown)}; allowed: "
            f"{sorted(_MOUNT_KEYS_BY_TYPE[kind])}"
        )


def _sorted_mounts(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 mount_path 升序(挂载顺序无语义,规范形消除顺序敏感)。"""
    return sorted(items, key=lambda m: m["mount_path"])


# -------------------------------------------------------------- hostPath

def canonical_host_path_mounts(value: Any, where: str) -> list[dict[str, Any]]:
    """hostPath 挂载 → 规范形;非法 raise InvalidParams。"""
    if not isinstance(value, list):
        raise fail(f"{where} must be a list, got {value!r}")
    mounts: list[dict[str, Any]] = []
    for j, item in enumerate(value):
        mount_where = f"{where}[{j}]"
        if not isinstance(item, dict):
            raise fail(f"{mount_where} must be an object, got {item!r}")
        _unknown_keys(item, "host_path_mounts", mount_where)
        host_path = item.get("host_path")
        if not isinstance(host_path, str) or not host_path.startswith("/"):
            raise fail(
                f"{mount_where} requires an absolute host_path, got {host_path!r}")
        host_path_type = item.get("host_path_type")
        if host_path_type is not None and host_path_type not in _HOST_PATH_TYPES:
            raise fail(
                f"{mount_where}.host_path_type must be one of "
                f"{sorted(_HOST_PATH_TYPES)} or null, got {host_path_type!r}")
        mounts.append({
            "host_path": host_path,
            "mount_path": _check_mount_path(item.get("mount_path"), mount_where),
            "read_only": _check_bool(item.get("read_only"), mount_where,
                                     "read_only", False),
            "host_path_type": host_path_type,
        })
    return _sorted_mounts(mounts)


# -------------------------------------------------------------- ConfigMap

def canonical_configmap_mounts(value: Any, where: str) -> list[dict[str, Any]]:
    """ConfigMap 挂载 → 规范形(沿老 SDK ConfigMapMount 语义:
    config_map_name/mount_path/sub_path/items/read_only);非法 raise InvalidParams。
    """
    if not isinstance(value, list):
        raise fail(f"{where} must be a list, got {value!r}")
    mounts: list[dict[str, Any]] = []
    for j, item in enumerate(value):
        mount_where = f"{where}[{j}]"
        if not isinstance(item, dict):
            raise fail(f"{mount_where} must be an object, got {item!r}")
        _unknown_keys(item, "configmap_mounts", mount_where)
        name = _check_resource_name(item.get("config_map_name"),
                                    mount_where, "config_map_name")
        sub_path = _check_sub_path(item.get("sub_path"), f"{mount_where}.sub_path")
        items_raw = item.get("items")
        items: Optional[list[dict[str, str]]] = None
        if items_raw is not None:
            if not isinstance(items_raw, list):
                raise fail(
                    f"{mount_where}.items must be a list of "
                    "{{key, path}} objects, got {items_raw!r}")
            items = []
            for k, entry in enumerate(items_raw):
                entry_where = f"{mount_where}.items[{k}]"
                if not isinstance(entry, dict) or set(entry) != {"key", "path"}:
                    raise fail(
                        f"{entry_where} must be an object with exactly "
                        f"keys 'key' and 'path', got {entry!r}")
                key = entry["key"]
                if not isinstance(key, str) or not key:
                    raise fail(
                        f"{entry_where}.key must be a non-empty string, got {key!r}")
                items.append({"key": key,
                              "path": _check_sub_path(entry["path"], entry_where)})
            items.sort(key=lambda e: e["key"])
        mounts.append({
            "config_map_name": name,
            "mount_path": _check_mount_path(item.get("mount_path"), mount_where),
            "sub_path": sub_path,
            "items": items,
            "read_only": _check_bool(item.get("read_only"), mount_where,
                                     "read_only", True),
        })
    return _sorted_mounts(mounts)


# -------------------------------------------------------------- Secret

def canonical_secret_mounts(value: Any, where: str) -> list[dict[str, Any]]:
    """Secret 挂载规范形；内容不进入模板或日志，只保存名称与键映射。"""
    if not isinstance(value, list):
        raise fail(f"{where} must be a list, got {value!r}")
    mounts: list[dict[str, Any]] = []
    for j, item in enumerate(value):
        mount_where = f"{where}[{j}]"
        if not isinstance(item, dict):
            raise fail(f"{mount_where} must be an object, got {item!r}")
        _unknown_keys(item, "secret_mounts", mount_where)
        items_raw = item.get("items")
        items: Optional[list[dict[str, str]]] = None
        if items_raw is not None:
            if not isinstance(items_raw, list):
                raise fail(f"{mount_where}.items must be a list, got {items_raw!r}")
            items = []
            for k, entry in enumerate(items_raw):
                entry_where = f"{mount_where}.items[{k}]"
                if not isinstance(entry, dict) or set(entry) != {"key", "path"}:
                    raise fail(
                        f"{entry_where} must have exactly 'key' and 'path'")
                key = entry["key"]
                if not isinstance(key, str) or not key:
                    raise fail(f"{entry_where}.key must be non-empty")
                path = _check_sub_path(entry["path"], f"{entry_where}.path")
                if path is None or path.startswith("..") or ".." in path.split("/"):
                    raise fail(
                        f"{entry_where}.path must be a non-empty relative path "
                        "without '..' components or prefix")
                items.append({"key": key, "path": path})
            items.sort(key=lambda e: e["key"])
            # 空列表与省略 items 均投射全部 key，规范形一致才能保持同指纹。
            items = items or None
        read_only = _check_bool(item.get("read_only"), mount_where,
                                "read_only", True)
        if not read_only:
            raise fail(f"{mount_where}.read_only must be true for Secret")
        mounts.append({
            "secret_name": _check_resource_name(
                item.get("secret_name"), mount_where, "secret_name"),
            "mount_path": _check_mount_path(item.get("mount_path"), mount_where),
            "sub_path": _check_sub_path(item.get("sub_path"),
                                        f"{mount_where}.sub_path"),
            "items": items,
            "read_only": True,
        })
    return _sorted_mounts(mounts)


# -------------------------------------------------------------- PVC

def canonical_pvc_mounts(value: Any, where: str) -> list[dict[str, Any]]:
    """PVC 挂载 → 规范形;非法 raise InvalidParams。"""
    if not isinstance(value, list):
        raise fail(f"{where} must be a list, got {value!r}")
    mounts: list[dict[str, Any]] = []
    for j, item in enumerate(value):
        mount_where = f"{where}[{j}]"
        if not isinstance(item, dict):
            raise fail(f"{mount_where} must be an object, got {item!r}")
        _unknown_keys(item, "pvc_mounts", mount_where)
        mounts.append({
            "claim_name": _check_resource_name(item.get("claim_name"),
                                               mount_where, "claim_name"),
            "mount_path": _check_mount_path(item.get("mount_path"), mount_where),
            "read_only": _check_bool(item.get("read_only"), mount_where,
                                     "read_only", False),
        })
    return _sorted_mounts(mounts)


# -------------------------------------------------------------- NFS

def canonical_nfs_mounts(value: Any, where: str) -> list[dict[str, Any]]:
    """NFS 挂载 → 规范形(与 PVC 同构:卷源随模板级卷定义,挂载按名引用)。

    非法 raise InvalidParams;path 缺省 None = NFS 导出根。
    """
    if not isinstance(value, list):
        raise fail(f"{where} must be a list, got {value!r}")
    mounts: list[dict[str, Any]] = []
    for j, item in enumerate(value):
        mount_where = f"{where}[{j}]"
        if not isinstance(item, dict):
            raise fail(f"{mount_where} must be an object, got {item!r}")
        _unknown_keys(item, "nfs_mounts", mount_where)
        server = item.get("server")
        if not isinstance(server, str) or not server or len(server) > 256:
            raise fail(
                f"{mount_where}.server must be a non-empty string of at most "
                f"256 chars, got {server!r}")
        path = item.get("path")
        if path is not None:
            if (not isinstance(path, str) or not path
                    or len(path) > 256):
                raise fail(
                    f"{mount_where}.path must be a non-empty string of at most "
                    f"256 chars or null, got {path!r}")
        mounts.append({
            "server": server,
            "path": path,
            "mount_path": _check_mount_path(item.get("mount_path"), mount_where),
            "read_only": _check_bool(item.get("read_only"), mount_where,
                                     "read_only", False),
        })
    return _sorted_mounts(mounts)


# -------------------------------------------------------------- 归一/校验入口

def canonical_empty_dir_mounts(value: Any, where: str) -> list[dict[str, Any]]:
    """emptyDir 挂载 → 规范形(卷源无参数,挂载按模板卷名引用)。

    volume_name = 模板级卷名(Pod 级去重键:同名 emptyDir 跨容器共享同一
    空目录);非法 raise InvalidParams。
    """
    if not isinstance(value, list):
        raise fail(f"{where} must be a list, got {value!r}")
    mounts: list[dict[str, Any]] = []
    for j, item in enumerate(value):
        mount_where = f"{where}[{j}]"
        if not isinstance(item, dict):
            raise fail(f"{mount_where} must be an object, got {item!r}")
        _unknown_keys(item, "empty_dir_mounts", mount_where)
        mounts.append({
            "volume_name": _check_resource_name(
                item.get("volume_name"), mount_where, "volume_name"),
            "mount_path": _check_mount_path(item.get("mount_path"), mount_where),
            "read_only": _check_bool(item.get("read_only"), mount_where,
                                     "read_only", False),
        })
    return _sorted_mounts(mounts)


# -------------------------------------------------------------- CSI

def canonical_csi_mounts(value: Any, where: str) -> list[dict[str, Any]]:
    """CSI 挂载 → 规范形(driver 必填;volumeAttributes 键值均为字符串)。

    卷源级 csi.readOnly 已在 fuse_mounts 落定为 mount 级 read_only 缺省,
    规范形只承载布尔(非法 raise InvalidParams)。volumeAttributes 键排序
    存储,JSON 列形态确定。
    """
    if not isinstance(value, list):
        raise fail(f"{where} must be a list, got {value!r}")
    mounts: list[dict[str, Any]] = []
    for j, item in enumerate(value):
        mount_where = f"{where}[{j}]"
        if not isinstance(item, dict):
            raise fail(f"{mount_where} must be an object, got {item!r}")
        _unknown_keys(item, "csi_mounts", mount_where)
        driver = item.get("driver")
        if not isinstance(driver, str) or not driver or len(driver) > 256:
            raise fail(
                f"{mount_where}.driver must be a non-empty string of at most "
                f"256 chars, got {driver!r}")
        attributes = item.get("volume_attributes")
        if attributes is not None:
            if (not isinstance(attributes, dict) or any(
                    not isinstance(k, str) or not k
                    or not isinstance(v, str)
                    for k, v in attributes.items())):
                raise fail(
                    f"{mount_where}.volume_attributes must be an object with "
                    f"string keys and values, got {attributes!r}")
            attributes = dict(sorted(attributes.items()))
        mounts.append({
            "driver": driver,
            "volume_attributes": attributes,
            "mount_path": _check_mount_path(item.get("mount_path"), mount_where),
            "read_only": _check_bool(item.get("read_only"), mount_where,
                                     "read_only", False),
        })
    return _sorted_mounts(mounts)


def normalize_mounts(
        value: Any, kind: str,
) -> Optional[list[dict[str, Any]]]:
    """宽容归一(读路径防御,不抛):None/[]/非 list → None;坏项静默丢弃;
    产物 = 规范形 + 按 mount_path 排序;空 → None。
    """
    canonical = {
        "host_path_mounts": canonical_host_path_mounts,
        "configmap_mounts": canonical_configmap_mounts,
        "secret_mounts": canonical_secret_mounts,
        "pvc_mounts": canonical_pvc_mounts,
        "nfs_mounts": canonical_nfs_mounts,
        "empty_dir_mounts": canonical_empty_dir_mounts,
        "csi_mounts": canonical_csi_mounts,
    }[kind]
    if not isinstance(value, list):
        return None
    items = []
    for item in value:
        if not isinstance(item, dict):
            continue
        try:
            items.extend(canonical([item], "mounts[n]"))
        except Exception as exc:
            if not is_contract_error(exc):
                raise
            continue
    return _sorted_mounts(items) or None


def find_mount_path_conflicts(
        mount_lists: list[tuple[str, list[dict[str, Any]] | None]],
) -> Optional[str]:
    """同一容器内 mount_path 重复检测(K8s 会拒,这里 fail-fast 到 400)。

    mount_lists: [(来源标签, 挂载规范形列表)]；所有挂载类型一起查重。
    """
    seen: dict[str, str] = {}
    for source, mounts in mount_lists:
        for m in mounts or []:
            path = m["mount_path"]
            if path in seen:
                return (f"mount_path {path!r} duplicated in {seen[path]} and "
                        f"{source}; a container can mount a path only once")
            seen[path] = source
    return None


def validate_agent_mounts(
        host_path: Any, config_map: Any, pvc: Any, nfs: Any,
) -> tuple[Optional[list], Optional[list], Optional[list], Optional[list]]:
    """主容器四列表 config_sync 下发校验(fail-fast 400);各返回规范形或 None。"""
    out = []
    for kind, value, where in (
            ("host_path_mounts", host_path, "agent_host_path_mounts"),
            ("configmap_mounts", config_map, "agent_configmap_mounts"),
            ("pvc_mounts", pvc, "agent_pvc_mounts"),
            ("nfs_mounts", nfs, "agent_nfs_mounts"),
    ):
        if value is None:
            out.append(None)
            continue
        if not isinstance(value, list):
            raise fail(f"{where} must be a list, got {value!r}")
        out.append({
            "host_path_mounts": canonical_host_path_mounts,
            "configmap_mounts": canonical_configmap_mounts,
            "pvc_mounts": canonical_pvc_mounts,
            "nfs_mounts": canonical_nfs_mounts,
        }[kind](value, where) or None)
    conflict = find_mount_path_conflicts(
        [("agent_host_path_mounts", out[0]),
         ("agent_configmap_mounts", out[1]),
         ("agent_pvc_mounts", out[2]),
         ("agent_nfs_mounts", out[3])])
    if conflict:
        raise fail(conflict)
    return out[0] or None, out[1] or None, out[2] or None, out[3] or None
