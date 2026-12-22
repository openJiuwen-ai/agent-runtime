# coding: utf-8
"""容器规范形层 —— K8s 原生 wire ↔ 内部 Template/sidecar 规范形翻译(Runtime 共用)。

校验实现放在 foundation,Manager 保存前预检与 Runtime config_sync 使用同一套
规则(issue #203)。

- 表 ``service_config_container``:容器规格系统记录(一容器一行,主/sidecar 同表,
  角色由模板引用位置决定——main_container_id / sidecar_container_ids)。
- config_sync 三段式契约的 ``containers`` 段解析:wire 用 K8s API 拼写
  (camelCase:imagePullPolicy/containerPort/mountPath/periodSeconds…),业务键
  ``container_id`` 保持本仓 snake_case;解析产物 = 内部规范形(snake 键,
  即 DB JSON 列的存储形态)。
- 卷采用 K8s Pod 规范同构:**模板级 volumes 定义 + 容器级 volumeMounts 按名引用**;
  水合时 join 重建内部 fused 挂载形态(mounts.py 规范形,指纹承重)。
- 指纹红线:sidecar 投影复用 ``sidecars.py`` 既有规范形输出(24 键 + env_from
  条件键),主容器投影逐项对齐 ``Template`` 默认——同值必同 deploy_ver。

与 ``sidecars.py``/``mounts.py`` 的分工:那两个是 SM/RM 共享的**内部形态**校验层
(输出冻结);本模块是 SM 私有的 wire 翻译层,产物再交给它们规范化。RM 不感知
容器表(deploy_subset 仍是扁平 Template 字段)。
"""

from __future__ import annotations

from typing import Any, Optional

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    TableDefinition,
    with_reserve_columns,
)

from .containers import (
    CONTAINER_NAME_RE,
    DEFAULT_IMAGE_PULL_POLICY,
    canonical_env_from,
    check_lite_secctx_combination,
    DEFAULT_MAIN_NAME,
    DEFAULT_SSE_PORT,
    MAIN_PROBE_DEFAULT,
    RESOURCES_DEFAULT,
    SECCTX_DEFAULT,
    SIDECAR_PROBE_DEFAULT,
    MAIN_ROLE,
    SIDECAR_ROLE,
    canonical_container,
    strip_empty_lite_secctx_fields,
    validate_lite_seccomp_localhost_profile,
    validate_lite_selinux_type,
)
from .errors import fail


# reserve 列语义认领（表结构演进冻结：存量表不新增具名列，扩展走预留列；
# 语义登记见企业版数据库表结构.md 版本记录）：
# service_config_container.reserve1 -> restart_policy
# （k8s 容器级重启策略 Always/OnFailure/Never|null，仅 init 形态装配生效）
RESTART_POLICY_COLUMN = "reserve1"
CONTAINER_TABLE = "service_config_container"

CONTAINER_ID_MAX = 100

# 容器表:标量列 + 段落 JSON 列(内容为本模块产出的内部规范形,snake 键)。
# 新表由框架 init_table 自动建(create_all),无需手工 DDL。
SERVICE_CONFIG_CONTAINER_TABLE_DEF = TableDefinition(
    table_name=CONTAINER_TABLE,
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False,
                         default=""),
        ColumnDefinition("container_id", "string", length=100, nullable=False,
                         unique=True),
        ColumnDefinition("name", "string", length=128, nullable=False),
        ColumnDefinition("image", "string", length=512, nullable=False),
        ColumnDefinition("image_pull_policy", "string", length=64,
                         nullable=False, default="IfNotPresent"),
        ColumnDefinition("ports", "json", nullable=True),
        ColumnDefinition("env", "json", nullable=True),
        ColumnDefinition("env_from", "json", nullable=True),
        ColumnDefinition("resources", "json", nullable=True),
        ColumnDefinition("volume_mounts", "json", nullable=True),
        ColumnDefinition("security_context", "json", nullable=True),
        ColumnDefinition("command", "json", nullable=True),
        ColumnDefinition("args", "json", nullable=True),
        ColumnDefinition("readiness_probe", "json", nullable=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
)

# wire 合法键(K8s V1Container 子集 + 业务键 container_id;不在白名单的
# 键出现即 400,绝不静默丢弃)
_CONTAINER_WIRE_KEYS = frozenset({
    "container_id", "name", "image", "imagePullPolicy", "ports", "env",
    "envFrom", "resources", "volumeMounts", "securityContext",
    "readinessProbe", "command", "args", "restartPolicy",
})

_PORT_ENTRY_KEYS = frozenset({"name", "containerPort"})
_ENV_ENTRY_KEYS = frozenset({"name", "value"})
_MOUNT_ENTRY_KEYS = frozenset({"name", "mountPath", "subPath", "readOnly"})
_RESOURCE_KEYS = frozenset({"requests", "limits"})
_RESOURCE_ITEM_KEYS = frozenset({"cpu", "memory"})
_PROBE_KEYS = frozenset(
    {"httpGet", "tcpSocket", "exec", "initialDelaySeconds", "periodSeconds",
     "timeoutSeconds"})
_HTTP_GET_KEYS = frozenset({"path", "port"})
_TCP_SOCKET_KEYS = frozenset({"port"})
_EXEC_KEYS = frozenset({"command"})
# k8s per-container restartPolicy 只有 init 容器支持(与 containers.py 单源)
_RESTART_POLICIES = frozenset({"Always", "OnFailure", "Never"})
_SECCTX_PROFILE_TYPES = {"Unconfined": True, "RuntimeDefault": False}
_SECCTX_WIRE_KEYS = frozenset({
    "runAsUser", "runAsGroup", "runAsNonRoot", "allowPrivilegeEscalation",
    "privileged", "capabilities",
    "seccompProfile", "appArmorProfile", "seLinuxOptions"})
# 受管 Lite 普通 sidecar 的目标容器名与策略路径（部署工具默认生成）
LITE_SIDECAR_NAME = "jiuwenbox"
LITE_POLICY_PATH = (
    "/app/jiuwenswarm/jiuwenbox/src/jiuwenbox/configs/lite-policy.yaml")

# 模板级 volumes:K8s 卷源键 → 内部 kind
_VOLUME_WIRE_SOURCES = ("hostPath", "configMap", "secret",
                       "persistentVolumeClaim", "nfs", "emptyDir", "csi")


def _int(value: Any, where: str, key: str, *, minimum: int,
         maximum: Optional[int] = None) -> int:
    """int 校验(不接受 bool;同 sidecars._canonical_int 语义)。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise fail(f"{where}.{key} must be an integer, got {value!r}")
    if value < minimum or (maximum is not None and value > maximum):
        bound = f"({minimum}, {maximum}]" if maximum is not None else f">= {minimum}"
        raise fail(
            f"{where}.{key} must be an integer in {bound}, got {value!r}")
    return value


def _nonempty_str(value: Any, where: str, key: str, *, max_len: int) -> str:
    if (not isinstance(value, str) or not value.strip()
            or len(value) > max_len):
        raise fail(
            f"{where}.{key} must be a non-empty string of at most "
            f"{max_len} chars, got {value!r}")
    return value


# -------------------------------------------------------------- 段落解析

def _parse_ports(value: Any, where: str, role: str) -> Optional[list[dict]]:
    """ports → 内部规范形 [{name: str|None, container_port: int}]。

    主容器:必须有 name="sse" 端口(gateway 直连契约),可另有一个 name="http";
    缺省整体 = [{sse, 8080}](Template.sse_port/container_port 默认)。
    sidecar:至多 1 个无名端口(有名端口内部表达不了 → 400)。
    """
    if value is None:
        if role == MAIN_ROLE:
            return [{"name": "sse", "container_port": DEFAULT_SSE_PORT}]
        return None
    if not isinstance(value, list):
        raise fail(
            f"{where}.ports must be a list of port objects, got {value!r}")
    entries: list[dict] = []
    for i, entry in enumerate(value):
        entry_where = f"{where}.ports[{i}]"
        if not isinstance(entry, dict):
            raise fail(
                f"{entry_where} must be an object, got {entry!r}")
        unknown = set(entry) - _PORT_ENTRY_KEYS
        if unknown:
            raise fail(
                f"{entry_where} unknown keys {sorted(unknown)}; allowed: "
                f"{sorted(_PORT_ENTRY_KEYS)}")
        name = entry.get("name")
        if name is not None and not isinstance(name, str):
            raise fail(
                f"{entry_where}.name must be a string or null, got {name!r}")
        port = _int(entry.get("containerPort"), entry_where, "containerPort",
                    minimum=1, maximum=65535)
        entries.append({"name": name, "container_port": port})
    if role == MAIN_ROLE:
        others = [e for e in entries if e["name"] not in ("sse", "http")]
        http = [e for e in entries if e["name"] == "http"]
        sse = [e for e in entries if e["name"] == "sse"]
        if others:
            raise fail(
                f"{where}.ports supports only names 'sse' and 'http', "
                f"got {[e['name'] for e in entries]!r}")
        if len(http) > 1:
            raise fail(
                f"{where}.ports allows at most one 'http' port, got {value!r}")
        if len(sse) != 1:
            raise fail(
                f"{where}.ports must contain exactly one port named 'sse' "
                f"(the gateway SSE contract), got {value!r}")
        return [sse[0]] + http
    if len(entries) > 1:
        raise fail(
            f"{where}.ports supports at most one port for a sidecar "
            f"container, got {value!r}")
    if entries and entries[0]["name"] is not None:
        raise fail(
            f"{where}.ports[0].name must be null for a sidecar container "
            f"(unnamed declarative port), got {entries[0]['name']!r}")
    return entries or None


def _parse_env(value: Any, where: str) -> dict[str, str]:
    """env(K8s 列表 [{name, value}])→ 内部 dict(与 agent_env/侧 env 同形)。"""
    if value is None:
        return {}
    if not isinstance(value, list):
        raise fail(
            f"{where}.env must be a list of {{name, value}} objects, "
            f"got {value!r}")
    out: dict[str, str] = {}
    for i, entry in enumerate(value):
        entry_where = f"{where}.env[{i}]"
        if not isinstance(entry, dict):
            raise fail(
                f"{entry_where} must be an object, got {entry!r}")
        unknown = set(entry) - _ENV_ENTRY_KEYS
        if unknown:
            raise fail(
                f"{entry_where} unknown keys {sorted(unknown)}; allowed: "
                f"{sorted(_ENV_ENTRY_KEYS)}")
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            raise fail(
                f"{entry_where}.name must be a non-empty string, got {name!r}")
        entry_value = entry.get("value")
        if not isinstance(entry_value, str):
            raise fail(
                f"{entry_where}.value must be a string, got {entry_value!r}")
        if name in out:
            raise fail(
                f"{entry_where}.name {name!r} duplicates an earlier env entry")
        out[name] = entry_value
    return out


def _parse_env_from(value: Any, where: str) -> Optional[list[dict]]:
    """wire envFrom(camel)→ 内部规范形(canonical_env_from 校验)。"""
    if value is None:
        return None
    if not isinstance(value, list):
        raise fail(
            f"{where}.envFrom must be a list of envFrom sources, got {value!r}")
    translated: list[dict] = []
    for i, entry in enumerate(value):
        entry_where = f"{where}.envFrom[{i}]"
        if not isinstance(entry, dict):
            raise fail(
                f"{entry_where} must be an object, got {entry!r}")
        unknown = set(entry) - {"prefix", "secretRef", "configMapRef"}
        if unknown:
            raise fail(
                f"{entry_where} unknown keys {sorted(unknown)}; allowed: "
                "['configMapRef', 'prefix', 'secretRef']")
        item: dict[str, Any] = {}
        if "prefix" in entry:
            item["prefix"] = entry["prefix"]
        for wire_key, internal_key in (("secretRef", "secret_ref"),
                                       ("configMapRef", "config_map_ref")):
            if wire_key in entry:
                ref = entry[wire_key]
                if not isinstance(ref, dict):
                    raise fail(
                        f"{entry_where}.{wire_key} must be an object, "
                        f"got {ref!r}")
                ref_unknown = set(ref) - {"name", "optional"}
                if ref_unknown:
                    raise fail(
                        f"{entry_where}.{wire_key} unknown keys "
                        f"{sorted(ref_unknown)}; allowed: ['name', 'optional']")
                item[internal_key] = ref
        translated.append(item)
    return canonical_env_from(translated, f"{where}.envFrom")


def _parse_resources(value: Any, where: str) -> dict[str, Optional[str]]:
    """resources(K8s 嵌套)→ 内部扁平四字段(与 Template/sidecar 同名)。"""
    out: dict[str, Optional[str]] = dict(RESOURCES_DEFAULT)
    if value is None:
        return out
    if not isinstance(value, dict):
        raise fail(
            f"{where}.resources must be an object, got {value!r}")
    unknown = set(value) - _RESOURCE_KEYS
    if unknown:
        raise fail(
            f"{where}.resources unknown keys {sorted(unknown)}; allowed: "
            f"{sorted(_RESOURCE_KEYS)}")
    for section, suffix in (("requests", "request"), ("limits", "limit")):
        entries = value.get(section)
        if entries is None:
            continue
        if not isinstance(entries, dict):
            raise fail(
                f"{where}.resources.{section} must be an object, "
                f"got {entries!r}")
        section_unknown = set(entries) - _RESOURCE_ITEM_KEYS
        if section_unknown:
            raise fail(
                f"{where}.resources.{section} unknown keys "
                f"{sorted(section_unknown)}; allowed: ['cpu', 'memory']")
        for resource, quantity in entries.items():
            out[f"{resource}_{suffix}"] = _nonempty_str(
                quantity, f"{where}.resources.{section}", resource, max_len=32)
    return out


def _parse_volume_mounts(value: Any, where: str) -> list[dict]:
    """volumeMounts → 内部 [{name, mount_path, sub_path, read_only}]。

    read_only 为 None 表示 wire 未给——fuse 时按卷源类型落定内部规范默认
    (configMap→true、hostPath/PVC→false,mounts.py 指纹承重默认)。
    绝对/相对路径与资源名的完整校验由 fuse 侧 canonical 函数兜(幂等)。
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise fail(
            f"{where}.volumeMounts must be a list, got {value!r}")
    out: list[dict] = []
    for i, entry in enumerate(value):
        entry_where = f"{where}.volumeMounts[{i}]"
        if not isinstance(entry, dict):
            raise fail(
                f"{entry_where} must be an object, got {entry!r}")
        unknown = set(entry) - _MOUNT_ENTRY_KEYS
        if unknown:
            raise fail(
                f"{entry_where} unknown keys {sorted(unknown)}; allowed: "
                f"{sorted(_MOUNT_ENTRY_KEYS)}")
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            raise fail(
                f"{entry_where}.name must be a non-empty string, got {name!r}")
        mount_path = entry.get("mountPath")
        if not isinstance(mount_path, str) or not mount_path:
            raise fail(
                f"{entry_where}.mountPath must be a non-empty string, "
                f"got {mount_path!r}")
        sub_path = entry.get("subPath")
        if sub_path is not None and not isinstance(sub_path, str):
            raise fail(
                f"{entry_where}.subPath must be a string or null, "
                f"got {sub_path!r}")
        read_only = entry.get("readOnly")
        if read_only is not None and not isinstance(read_only, bool):
            raise fail(
                f"{entry_where}.readOnly must be a boolean or null, "
                f"got {read_only!r}")
        out.append({"name": name, "mount_path": mount_path,
                    "sub_path": sub_path, "read_only": read_only})
    return out


def _parse_str_list(value: Any, where: str, key: str) -> list[str] | None:
    """wire 字符串列表(command/args)→ list[str] | None。

    None/缺省 → None(走镜像 ENTRYPOINT/CMD);空列表归一 None(防手滑
    显式清空启动命令);非列表或含非字符串项 → 400。
    """
    if value is None:
        return None
    if not isinstance(value, list):
        raise fail(f"{where}.{key} must be a list of strings, "
                            f"got {value!r}")
    for i, item in enumerate(value):
        if not isinstance(item, str):
            raise fail(
                f"{where}.{key}[{i}] must be a string, got {item!r}")
    return value or None


def _parse_security_context(value: Any, where: str) -> dict[str, Any]:
    """securityContext → 内部九键规范形(主/sidecar 同一白名单,决策 B)。

    ``seLinuxOptions.type`` 只接收 type（不接收 user/role/level，保留平台 MCS
    分配）；``seccompProfile`` 单独支持 ``{type: Localhost, localhostProfile}``，
    不修改共用 profile 映射，避免 AppArmor 顺带接受 Localhost。
    """
    out: dict[str, Any] = dict(SECCTX_DEFAULT)
    if value is None:
        return out
    if not isinstance(value, dict):
        raise fail(
            f"{where}.securityContext must be an object, got {value!r}")
    unknown = set(value) - _SECCTX_WIRE_KEYS
    if unknown:
        raise fail(
            f"{where}.securityContext unknown keys {sorted(unknown)}; "
            f"allowed: {sorted(_SECCTX_WIRE_KEYS)}")
    for wire_key, out_key in (("runAsUser", "run_as_user"),
                              ("runAsGroup", "run_as_group")):
        if value.get(wire_key) is not None:
            out[out_key] = _int(value[wire_key], where, wire_key, minimum=0)
    for wire_key, out_key in (("runAsNonRoot", "run_as_non_root"),
                              ("allowPrivilegeEscalation",
                               "allow_privilege_escalation")):
        if value.get(wire_key) is not None:
            flag = value[wire_key]
            if not isinstance(flag, bool):
                raise fail(
                    f"{where}.securityContext.{wire_key} must be a boolean, "
                    f"got {flag!r}")
            out[out_key] = flag
    if value.get("privileged") is not None:
        privileged = value["privileged"]
        if not isinstance(privileged, bool):
            raise fail(
                f"{where}.securityContext.privileged must be a boolean, "
                f"got {privileged!r}")
        out["privileged"] = privileged
    capabilities = value.get("capabilities")
    if capabilities is not None:
        if not isinstance(capabilities, dict):
            raise fail(
                f"{where}.securityContext.capabilities must be an object, "
                f"got {capabilities!r}")
        caps_unknown = set(capabilities) - {"add", "drop"}
        if caps_unknown:
            raise fail(
                f"{where}.securityContext.capabilities unknown keys "
                f"{sorted(caps_unknown)}; allowed: ['add', 'drop']")
        for section, out_key in (("add", "capabilities_add"),
                                 ("drop", "capabilities_drop")):
            caps = capabilities.get(section) or []
            if not isinstance(caps, list) or any(
                    not isinstance(c, str) or not c for c in caps):
                raise fail(
                    f"{where}.securityContext.capabilities.{section} must be "
                    f"a list of non-empty strings, got {caps!r}")
            out[out_key] = list(caps)
    if "seLinuxOptions" in value:
        selinux = value["seLinuxOptions"]
        if not isinstance(selinux, dict) or set(selinux) != {"type"}:
            raise fail(
                f"{where}.securityContext.seLinuxOptions must be an object "
                f"with exactly key 'type', got {selinux!r}")
        out["selinux_type"] = validate_lite_selinux_type(
            selinux.get("type"),
            f"{where}.securityContext.seLinuxOptions.type")
    for wire_key, out_key in (("seccompProfile", "seccomp_unconfined"),
                              ("appArmorProfile", "apparmor_unconfined")):
        profile = value.get(wire_key)
        if profile is None:
            continue
        if (wire_key == "seccompProfile"
                and isinstance(profile, dict)
                and profile.get("type") == "Localhost"):
            if set(profile) != {"type", "localhostProfile"}:
                raise fail(
                    f"{where}.securityContext.seccompProfile must have "
                    f"exactly keys 'type' and 'localhostProfile' for "
                    f"Localhost, got {profile!r}")
            out["seccomp_unconfined"] = False
            out["seccomp_localhost_profile"] = (
                validate_lite_seccomp_localhost_profile(
                    profile.get("localhostProfile"),
                    f"{where}.securityContext.seccompProfile."
                    "localhostProfile"))
            continue
        if not isinstance(profile, dict) or set(profile) != {"type"}:
            raise fail(
                f"{where}.securityContext.{wire_key} must be an object with "
                f"exactly key 'type', got {profile!r}")
        profile_type = profile["type"]
        if profile_type not in _SECCTX_PROFILE_TYPES:
            raise fail(
                f"{where}.securityContext.{wire_key}.type must be one of "
                f"{sorted(_SECCTX_PROFILE_TYPES)}, got {profile_type!r}")
        out[out_key] = _SECCTX_PROFILE_TYPES[profile_type]
    check_lite_secctx_combination(out, f"{where}.securityContext")
    return out


def _parse_readiness_probe(value: Any, where: str, role: str,
                           ports: Optional[list[dict]]) -> dict[str, Any]:
    """readinessProbe → 内部 {probe_type, path, initial_delay, period, timeout,
    command}。

    主容器:恒 httpGet(RM 渲染不变式);timeoutSeconds 内部无此项 → 400;
    缺省 {http, /health, 5, 5}(Template 默认)。sidecar:tcp/http/exec 三选一
    可缺省,缺省 {None, /health, 5, 10, 3}(与 _canonical_sidecar 默认逐项相等)。
    exec 只在 sidecar 合法且 command 必填(spire-helper 类常驻 init 容器的
    socket 就绪探测);tcp/http 探针 port 若给必须等于容器端口(主容器 =
    sse 端口),exec 不打端口、无需该检查。
    """
    if role == MAIN_ROLE:
        out = dict(MAIN_PROBE_DEFAULT)
    else:
        out = dict(SIDECAR_PROBE_DEFAULT)
    if value is None:
        return out
    if not isinstance(value, dict):
        raise fail(
            f"{where}.readinessProbe must be an object, got {value!r}")
    unknown = set(value) - _PROBE_KEYS
    if unknown:
        raise fail(
            f"{where}.readinessProbe unknown keys {sorted(unknown)}; "
            f"allowed: {sorted(_PROBE_KEYS)}")
    has_http = "httpGet" in value
    has_tcp = "tcpSocket" in value
    has_exec = "exec" in value
    if has_http + has_tcp + has_exec > 1:
        raise fail(
            f"{where}.readinessProbe: httpGet, tcpSocket and exec are "
            "mutually exclusive")
    if role == MAIN_ROLE and (has_tcp or has_exec):
        raise fail(
            f"{where}.readinessProbe: the main container probe is always "
            f"httpGet ({'tcpSocket' if has_tcp else 'exec'} is not supported)")
    if has_http or has_tcp:
        handler = value["httpGet" if has_http else "tcpSocket"]
        allowed = _HTTP_GET_KEYS if has_http else _TCP_SOCKET_KEYS
        if not isinstance(handler, dict):
            raise fail(
                f"{where}.readinessProbe.{'httpGet' if has_http else 'tcpSocket'} "
                f"must be an object, got {handler!r}")
        handler_unknown = set(handler) - allowed
        if handler_unknown:
            raise fail(
                f"{where}.readinessProbe.{'httpGet' if has_http else 'tcpSocket'} "
                f"unknown keys {sorted(handler_unknown)}; allowed: "
                f"{sorted(allowed)}")
        out["probe_type"] = "http" if has_http else "tcp"
        if has_http and handler.get("path") is not None:
            out["path"] = _nonempty_str(
                handler["path"], f"{where}.readinessProbe.httpGet", "path",
                max_len=128)
        own_port = ports[0]["container_port"] if ports else None
        if handler.get("port") is not None:
            probe_port = _int(handler["port"],
                              f"{where}.readinessProbe."
                              f"{'httpGet' if has_http else 'tcpSocket'}",
                              "port", minimum=1, maximum=65535)
            if probe_port != own_port:
                raise fail(
                    f"{where}.readinessProbe port {probe_port} must equal the "
                    f"container port {own_port} (probe port is derived, not "
                    "stored)")
    elif has_exec:
        out["probe_type"] = "exec"
        out["path"] = None  # exec 探针无路径语义(缺省 /health 仅属 tcp/http)
        if value.get("path") is not None:
            raise fail(
                f"{where}.readinessProbe.path is not supported on an exec "
                "probe (exec runs a command instead of requesting a URL)")
        handler = value["exec"]
        if not isinstance(handler, dict):
            raise fail(
                f"{where}.readinessProbe.exec must be an object, "
                f"got {handler!r}")
        handler_unknown = set(handler) - _EXEC_KEYS
        if handler_unknown:
            raise fail(
                f"{where}.readinessProbe.exec unknown keys "
                f"{sorted(handler_unknown)}; allowed: {sorted(_EXEC_KEYS)}")
        command = handler.get("command")
        if (not isinstance(command, list) or not command
                or any(not isinstance(item, str) or not item
                       for item in command)):
            raise fail(
                f"{where}.readinessProbe.exec.command must be a non-empty "
                f"list of non-empty strings (exec probe requires a command), "
                f"got {command!r}")
        out["command"] = list(command)
    if value.get("initialDelaySeconds") is not None:
        out["initial_delay"] = _int(value["initialDelaySeconds"], where,
                                    "initialDelaySeconds", minimum=0)
    if value.get("periodSeconds") is not None:
        out["period"] = _int(value["periodSeconds"], where, "periodSeconds",
                             minimum=1)
    if value.get("timeoutSeconds") is not None:
        if role == MAIN_ROLE:
            raise fail(
                f"{where}.readinessProbe.timeoutSeconds is not supported on "
                "the main container probe")
        out["timeout"] = _int(value["timeoutSeconds"], where, "timeoutSeconds",
                              minimum=1, maximum=300)
    return out


# -------------------------------------------------------------- 容器 wire → 内部规范形

def parse_container_spec(item: Any, where: str, *, role: str) -> dict[str, Any]:
    """container wire dict(K8s camelCase + container_id)→ 内部规范形。

    role 决定键白名单与默认值(见各 _parse_* docstring);非法 raise
    InvalidParams(fail-fast,防配置静默丢失)。产物 = DB 行的段落形态。
    """
    if role not in (MAIN_ROLE, SIDECAR_ROLE):
        raise ValueError(f"unknown role {role!r}")
    if not isinstance(item, dict):
        raise fail(f"{where} must be an object, got {item!r}")
    unknown = set(item) - _CONTAINER_WIRE_KEYS
    if unknown:
        raise fail(
            f"{where} unknown keys {sorted(unknown)}; allowed: "
            f"{sorted(_CONTAINER_WIRE_KEYS)}")

    container_id = item.get("container_id")
    if (not isinstance(container_id, str) or not container_id.strip()
            or len(container_id) > CONTAINER_ID_MAX):
        raise fail(
            f"{where}.container_id must be a non-empty string of at most "
            f"{CONTAINER_ID_MAX} chars, got {container_id!r}")
    name = item.get("name")
    if role == MAIN_ROLE and name is None:
        name = DEFAULT_MAIN_NAME  # Template.container_name 默认
    if not isinstance(name, str) or not CONTAINER_NAME_RE.match(name):
        raise fail(
            f"{where}.name {name!r} must be a DNS-1123 label (lowercase "
            "alphanumeric or '-'), max 63 chars")
    image = _nonempty_str(item.get("image"), where, "image", max_len=512)
    image_pull_policy = (
        item.get("imagePullPolicy") or DEFAULT_IMAGE_PULL_POLICY)
    if not isinstance(image_pull_policy, str) or not image_pull_policy.strip():
        raise fail(
            f"{where}.imagePullPolicy must be a non-empty string, "
            f"got {image_pull_policy!r}")
    ports = _parse_ports(item.get("ports"), where, role)
    env = _parse_env(item.get("env"), where)
    env_from = _parse_env_from(item.get("envFrom"), where)
    resources = _parse_resources(item.get("resources"), where)
    volume_mounts = _parse_volume_mounts(item.get("volumeMounts"), where)
    security_context = _parse_security_context(
        item.get("securityContext"), where)
    _validate_lite_security_target(
        security_context, container_id=container_id, name=name, role=role,
        env=env, where=where)
    command = _parse_str_list(item.get("command"), where, "command")
    args = _parse_str_list(item.get("args"), where, "args")
    readiness_probe = _parse_readiness_probe(
        item.get("readinessProbe"), where, role, ports)
    restart_policy = item.get("restartPolicy")
    if restart_policy is not None and (
            not isinstance(restart_policy, str)
            or restart_policy not in _RESTART_POLICIES):
        raise fail(
            f"{where}.restartPolicy must be one of "
            f"{sorted(_RESTART_POLICIES)} or null, got {restart_policy!r}")
    return {
        "container_id": container_id,
        "name": name,
        "image": image,
        "image_pull_policy": image_pull_policy,
        "ports": ports,
        "env": env,
        "env_from": env_from,
        "resources": resources,
        "volume_mounts": volume_mounts,
        "security_context": security_context,
        "command": command,
        "args": args,
        "readiness_probe": readiness_probe,
        "restart_policy": restart_policy,
    }


def _validate_lite_security_target(
        security_context: dict[str, Any], *, container_id: str, name: str,
        role: str, env: dict[str, str], where: str) -> None:
    """Lite 新安全字段只能落在受管目标的普通 sidecar 上（wire 层校验）。

    container_id 不强制等于 c-jiuwenbox：Manager 默认导入会把 ID 映射成
    deploy-<uuid>，规范化后的 pod_spec 也不携带 ID；角色/名称/策略文件在
    wire 与模板绑定处校验，运行期由 Runtime 再按批准值核验。
    """
    has_fields = bool(security_context.get("selinux_type")
                      or security_context.get("seccomp_localhost_profile"))
    if not has_fields:
        return
    if role != SIDECAR_ROLE:
        raise fail(
            f"{where}: Lite security fields are only allowed on a normal "
            f"sidecar container (container_id={container_id!r}, role={role!r})")
    if name != LITE_SIDECAR_NAME:
        raise fail(
            f"{where}.name must be {LITE_SIDECAR_NAME!r} when Lite security "
            f"fields are set, got {name!r}")
    policy_path = env.get("JIUWENBOX_POLICY_PATH")
    if policy_path != LITE_POLICY_PATH:
        raise fail(
            f"{where}.env JIUWENBOX_POLICY_PATH must be {LITE_POLICY_PATH!r} "
            f"when Lite security fields are set, got {policy_path!r}")


# -------------------------------------------------------------- 模板级 volumes

def canonical_volumes(value: Any, where: str) -> dict[str, dict[str, Any]]:
    """模板级 volumes wire → {卷名: 内部卷定义}(K8s spec.volumes 同构)。

    内部形态:{name, kind, …源字段};路径/资源名/items 的完整校验由
    fuse 侧 canonical_*_mounts 兜(每个卷必须被挂载才会进 fused,故
    未挂载卷在 config_store 模板级先拒)。
    """
    if value is None:
        return {}
    if not isinstance(value, list):
        raise fail(f"{where} must be a list of volume objects, "
                            f"got {value!r}")
    out: dict[str, dict[str, Any]] = {}
    for i, entry in enumerate(value):
        entry_where = f"{where}[{i}]"
        if not isinstance(entry, dict):
            raise fail(
                f"{entry_where} must be an object, got {entry!r}")
        sources = [k for k in _VOLUME_WIRE_SOURCES if k in entry]
        if len(sources) != 1:
            raise fail(
                f"{entry_where} must have exactly one volume source among "
                f"{list(_VOLUME_WIRE_SOURCES)}, got {sorted(entry)!r}")
        name = entry.get("name")
        if not isinstance(name, str) or not CONTAINER_NAME_RE.match(name):
            raise fail(
                f"{entry_where}.name {name!r} must be a DNS-1123 label, "
                "max 63 chars")
        if name in out:
            raise fail(
                f"{entry_where}.name {name!r} duplicates an earlier volume")
        source_key = sources[0]
        source = entry[source_key]
        if not isinstance(source, dict):
            raise fail(
                f"{entry_where}.{source_key} must be an object, "
                f"got {source!r}")
        if source_key == "hostPath":
            volume = {"kind": "host_path",
                      "host_path": _nonempty_str(
                          source.get("path"), f"{entry_where}.hostPath",
                          "path", max_len=256)}
            host_path_type = source.get("type")
            if host_path_type is not None and not isinstance(host_path_type, str):
                raise fail(
                    f"{entry_where}.hostPath.type must be a string or null, "
                    f"got {host_path_type!r}")
            volume["host_path_type"] = host_path_type
        elif source_key == "configMap":
            volume = {"kind": "configmap",
                      "config_map_name": _nonempty_str(
                          source.get("name"), f"{entry_where}.configMap",
                          "name", max_len=253)}
            items = source.get("items")
            if items is not None:
                if not isinstance(items, list):
                    raise fail(
                        f"{entry_where}.configMap.items must be a list of "
                        f"{{key, path}} objects, got {items!r}")
                volume["items"] = list(items)  # 键集校验由 fuse canonical 兜
            else:
                volume["items"] = None
        elif source_key == "secret":
            unknown = set(source) - {"secretName", "items"}
            if unknown:
                raise fail(
                    f"{entry_where}.secret unknown keys {sorted(unknown)}")
            volume = {"kind": "secret",
                      "secret_name": _nonempty_str(
                          source.get("secretName"), f"{entry_where}.secret",
                          "secretName", max_len=253)}
            items = source.get("items")
            if items is not None and not isinstance(items, list):
                raise fail(
                    f"{entry_where}.secret.items must be a list, got {items!r}")
            volume["items"] = list(items) if items is not None else None
        elif source_key == "persistentVolumeClaim":
            volume = {"kind": "pvc",
                      "claim_name": _nonempty_str(
                          source.get("claimName"),
                          f"{entry_where}.persistentVolumeClaim", "claimName",
                          max_len=253)}
        elif source_key == "csi":
            unknown = set(source) - {"driver", "readOnly", "volumeAttributes"}
            if unknown:
                raise fail(
                    f"{entry_where}.csi unknown keys {sorted(unknown)}")
            volume = {"kind": "csi",
                      "csi_driver": _nonempty_str(
                          source.get("driver"), f"{entry_where}.csi",
                          "driver", max_len=256)}
            csi_read_only = source.get("readOnly")
            if csi_read_only is not None and not isinstance(csi_read_only, bool):
                raise fail(
                    f"{entry_where}.csi.readOnly must be a boolean or null, "
                    f"got {csi_read_only!r}")
            # 卷源 readOnly = 该卷挂载的 read_only 缺省(fuse 落定,k8s 实际
            # 生效面是 volumeMount.readOnly);显式 false 与省略同形,规范形幂等
            volume["csi_read_only"] = bool(csi_read_only)
            attributes = source.get("volumeAttributes")
            if attributes is None:
                volume["csi_attributes"] = None
            else:
                if (not isinstance(attributes, dict) or any(
                        not isinstance(k, str) or not k
                        or not isinstance(v, str)
                        for k, v in attributes.items())):
                    raise fail(
                        f"{entry_where}.csi.volumeAttributes must be an "
                        "object with string keys and values, "
                        f"got {attributes!r}")
                # 键排序:JSON 列存储形态确定(同值必同形态)
                volume["csi_attributes"] = dict(sorted(attributes.items()))
        elif source_key == "emptyDir":
            # 卷源无参数(固定 {}):Pod 生命周期内的临时空目录,按模板卷名引用
            if source:
                raise fail(
                    f"{entry_where}.emptyDir must be an empty object, "
                    f"got {source!r}")
            volume = {"kind": "empty_dir"}
        else:  # nfs
            volume = {"kind": "nfs",
                      "nfs_server": _nonempty_str(
                          source.get("server"), f"{entry_where}.nfs",
                          "server", max_len=256)}
            nfs_path = source.get("path")
            if nfs_path is not None and (
                    not isinstance(nfs_path, str) or not nfs_path):
                raise fail(
                    f"{entry_where}.nfs.path must be a non-empty string or "
                    f"null, got {nfs_path!r}")
            volume["nfs_path"] = nfs_path
        volume["name"] = name
        out[name] = volume
    return out


# -------------------------------------------------------------- join:fused 挂载重建

def mounted_volume_names(spec: dict[str, Any]) -> set[str]:
    """容器 volumeMounts 引用的卷名集合(模板级未挂载卷检查用)。"""
    return {m["name"] for m in spec.get("volume_mounts") or []}


def fuse_mounts(spec: dict[str, Any], volumes: dict[str, dict[str, Any]],
                where: str, role: str) -> dict[str, Any]:
    """volumeMounts × volumes join → 原始 fused 挂载。

    返回 {host_path_mounts, configmap_mounts, secret_mounts, pvc_mounts,
    nfs_mounts, empty_dir_mounts, csi_mounts};
    七者是 mounts.py 规范形函数的**输入**(raw 条目,调用方决定过
    canonical_* 还是直接交 validate_*)。源类型相关规则在此落定:subPath
    支持 configMap/Secret/emptyDir；readOnly 缺省按源类型
    (cm/secret→true、hp/pvc/nfs/ed→false、csi→卷源 readOnly 布尔)。
    NFS 与 PVC 同构:卷源(server/path)属模板级 volumes(pod 级),主/
    sidecar 容器一律按名引用挂载,条数/挂载点不限(K8s 语义,不加限制)。
    """
    host: list[dict] = []
    cm: list[dict] = []
    secret: list[dict] = []
    ed: list[dict] = []
    pvc: list[dict] = []
    nfs: list[dict] = []
    csi: list[dict] = []
    for i, mount in enumerate(spec.get("volume_mounts") or []):
        mount_where = f"{where}.volumeMounts[{i}]"
        volume = volumes.get(mount["name"])
        if volume is None:
            raise fail(
                f"{mount_where}.name {mount['name']!r} is not defined in "
                "the template volumes")
        kind = volume["kind"]
        read_only = mount["read_only"]
        if mount["sub_path"] is not None and kind not in (
                "configmap", "secret", "empty_dir"):
            raise fail(
                f"{mount_where}.subPath is only supported on configMap, secret "
                "or emptyDir "
                f"volume mounts, not {kind}")
        if kind == "host_path":
            host.append({"host_path": volume["host_path"],
                         "mount_path": mount["mount_path"],
                         "read_only": False if read_only is None else read_only,
                         "host_path_type": volume["host_path_type"]})
        elif kind == "configmap":
            cm.append({"config_map_name": volume["config_map_name"],
                       "mount_path": mount["mount_path"],
                       "sub_path": mount["sub_path"],
                       "items": volume["items"],
                       "read_only": True if read_only is None else read_only})
        elif kind == "secret":
            secret.append({"secret_name": volume["secret_name"],
                           "mount_path": mount["mount_path"],
                           "sub_path": mount["sub_path"],
                           "items": volume["items"],
                           "read_only": True if read_only is None else read_only})
        elif kind == "pvc":
            pvc.append({"claim_name": volume["claim_name"],
                        "mount_path": mount["mount_path"],
                        "read_only": False if read_only is None else read_only})
        elif kind == "empty_dir":
            # 同模板卷名的 emptyDir 跨容器共享同一空目录(Pod 级去重键)
            ed.append({"volume_name": mount["name"],
                       "mount_path": mount["mount_path"],
                       "read_only": False if read_only is None else read_only})
        elif kind == "csi":
            # 卷源 csi.readOnly = 该卷挂载的 read_only 缺省,mount 级显式
            # readOnly 覆盖(k8s 实际生效面是 volumeMount.readOnly)
            csi.append({"driver": volume["csi_driver"],
                        "volume_attributes": volume["csi_attributes"],
                        "mount_path": mount["mount_path"],
                        "read_only": (volume["csi_read_only"]
                                      if read_only is None else read_only)})
        else:  # nfs
            nfs.append({"server": volume["nfs_server"],
                        "path": volume["nfs_path"],
                        "mount_path": mount["mount_path"],
                        "read_only": False if read_only is None else read_only})
    return {"host_path_mounts": host, "configmap_mounts": cm,
            "secret_mounts": secret,
            "pvc_mounts": pvc, "nfs_mounts": nfs,
            "empty_dir_mounts": ed, "csi_mounts": csi}


# -------------------------------------------------------------- 投影:内部规范形 → canonical/旧形

def build_canonical(spec: dict[str, Any],
                    volumes: dict[str, dict[str, Any]],
                    where: str, *, role: str) -> dict[str, Any]:
    """容器内部规范形(unfused)+ 模板 volumes → canonical。

    fuse_mounts(join 卷,七挂载族)组装 canonical 输入,交
    containers.canonical_container 幂等收口(默认填满/挂载排序/校验)。
    产物 = Template.main_container / sidecars 元素 / pod_spec 容器段
    (同一直径,指纹/传输/渲染三处同形)。
    """
    fused = fuse_mounts(spec, volumes, where, role)
    return canonical_container({
        "name": spec["name"],
        "image": spec["image"],
        "image_pull_policy": spec["image_pull_policy"],
        "command": spec["command"],
        "args": spec["args"],
        "ports": spec["ports"],
        "env": spec["env"],
        "env_from": spec["env_from"],
        "resources": spec["resources"],
        "host_path_mounts": fused["host_path_mounts"],
        "configmap_mounts": fused["configmap_mounts"],
        "secret_mounts": fused["secret_mounts"],
        "pvc_mounts": fused["pvc_mounts"],
        "nfs_mounts": fused["nfs_mounts"],
        "empty_dir_mounts": fused["empty_dir_mounts"],
        "csi_mounts": fused["csi_mounts"],
        "security_context": spec["security_context"],
        "readiness_probe": spec["readiness_probe"],
        "restart_policy": spec.get("restart_policy"),
    }, where, role=role)


# -------------------------------------------------------------- volumes 列存取

def volumes_to_column(volumes: dict[str, dict[str, Any]]) -> Optional[list[dict]]:
    """内部卷映射 → 模板行 volumes JSON 列(按名排序,形态确定)。None 语义 = 无卷。"""
    if not volumes:
        return None
    return [volumes[name] for name in sorted(volumes)]


def volumes_from_column(value: Any) -> dict[str, dict[str, Any]]:
    """模板行 volumes JSON 列 → 内部卷映射(坏值防御:非列表/坏项跳过告警)。"""
    if not isinstance(value, list):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for entry in value:
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) \
                and isinstance(entry.get("kind"), str):
            out[entry["name"]] = entry
    return out


# -------------------------------------------------------------- DB 行转换

_CONTAINER_SECTION_COLUMNS = (
    "ports", "env", "env_from", "resources", "volume_mounts",
    "security_context", "command", "args", "readiness_probe",
)


def container_row_from_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """内部规范形 → DB 行列 dict（cluster_id/时间戳由调用方补）。"""
    row = {
        "container_id": spec["container_id"],
        "name": spec["name"],
        "image": spec["image"],
        "image_pull_policy": spec["image_pull_policy"],
    }
    for column in _CONTAINER_SECTION_COLUMNS:
        value = spec.get(column)
        if column == "security_context":
            # 写入边界兼容：未启用的新字段（None）不落库，旧读端不因未知键报错；
            # 有值的新字段完整保留。
            value = strip_empty_lite_secctx_fields(value)
        row[column] = value
    # restart_policy 存预留列 reserve1（schema/canonical 键仍为 restart_policy）
    row[RESTART_POLICY_COLUMN] = spec.get("restart_policy")
    data = spec.get("data")
    row["data"] = data if isinstance(data, dict) else None
    return row


def container_spec_from_row(row: Any) -> Optional[dict[str, Any]]:
    """DB 行 → 内部规范形(行 None → None;段落列坏值防御回默认形态)。

    产物形态与 parse_container_spec 一致(同一直径),供水合投影复用。
    """
    if row is None:
        return None
    ports = getattr(row, "ports", None)
    if not isinstance(ports, list):
        ports = None
    else:
        ports = [
            {"name": p.get("name"), "container_port": p.get("container_port")}
            for p in ports if isinstance(p, dict)] or None
    env = getattr(row, "env", None)
    if not isinstance(env, dict):
        env = {}
    env_from = getattr(row, "env_from", None)
    if not isinstance(env_from, list):
        env_from = None
    resources = getattr(row, "resources", None)
    if not isinstance(resources, dict):
        resources = {}
    resources = {key: resources.get(key) for key in (
        "cpu_request", "memory_request", "cpu_limit", "memory_limit")}
    volume_mounts = getattr(row, "volume_mounts", None)
    if not isinstance(volume_mounts, list):
        volume_mounts = []
    secctx = getattr(row, "security_context", None)
    if not isinstance(secctx, dict):
        secctx = {}
    secctx = {key: secctx.get(key, default) for key, default in (
        ("run_as_user", None), ("run_as_group", None), ("privileged", False),
        ("capabilities_add", []), ("capabilities_drop", []),
        ("run_as_non_root", None), ("allow_privilege_escalation", None),
        ("seccomp_unconfined", False), ("apparmor_unconfined", False),
        ("selinux_type", None), ("seccomp_localhost_profile", None))}
    probe = getattr(row, "readiness_probe", None)
    if not isinstance(probe, dict):
        probe = {}
    probe = {key: probe.get(key, default) for key, default in (
        ("probe_type", None), ("path", "/health"), ("initial_delay", 5),
        ("period", 10), ("timeout", 3), ("command", None))}
    command = getattr(row, "command", None)
    if not isinstance(command, list):
        command = None
    args = getattr(row, "args", None)
    if not isinstance(args, list):
        args = None
    restart_policy = getattr(row, RESTART_POLICY_COLUMN, None)
    if not isinstance(restart_policy, str):
        restart_policy = None
    return {
        "container_id": getattr(row, "container_id", None),
        "name": getattr(row, "name", None) or "",
        "image": getattr(row, "image", None) or "",
        "image_pull_policy": getattr(row, "image_pull_policy", None)
                             or "IfNotPresent",
        "ports": ports,
        "env": env,
        "env_from": env_from,
        "resources": resources,
        "volume_mounts": volume_mounts,
        "security_context": secctx,
        "command": command,
        "args": args,
        "readiness_probe": probe,
        "restart_policy": restart_policy,
    }
