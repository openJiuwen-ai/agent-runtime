"""Validate the Runtime template and resolve its projected environment before any ADX call."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any

from ...containers import (
    MAIN_PROBE_DEFAULT,
    SECCTX_DEFAULT,
    main_health_path,
    main_sse_port,
    normalize_pod_spec,
)
from ...errors import DeployFailed
from ...spec_fields import (
    agent_rpc_secret_name,
    is_stock_agentserver,
    with_agent_rpc_secret,
)
from .config import has_control

logger = logging.getLogger("agent_runtime.resource_manager.adx")

DEFAULT_READY_TIMEOUT = 300.0
DEFAULT_READY_POLL_INTERVAL = 1.0

_RPC_DIGEST_ENV = "JIUWENSWARM_AGENT_RPC_TOKEN_SHA256"
# envFrom 解析：键须符合 K8s 环境变量名（非法键按 K8s 语义跳过并留痕）
_ENV_KEY_RE = re.compile(r"^[-._a-zA-Z][-._a-zA-Z0-9]*$")
_ENV_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_FROM_KINDS = {"secret_ref": "secret", "config_map_ref": "configmap"}
# Gateway bearer Secret/变量：AgentServer 仅允许 verifier 摘要（上游
# deploy_handler/.env.example 契约），旧 bearer 不得进入 ADX 环境。
_AGENT_RPC_BEARER_SECRET = "jiuwenswarm-agent-rpc"
AGENT_RPC_BEARER_ENV = "JIUWENSWARM_AGENT_RPC_TOKEN"

# main_container canonical 键全集（containers.py 单一规范形）。未知键 / 未来新增键
# 一律显式拒绝，避免静默忽略影响隔离或启动语义的字段。
_MAIN_CONTAINER_KNOWN_KEYS = frozenset({
    "name",
    "image",
    "image_pull_policy",
    "command",
    "args",
    "ports",
    "env",
    "env_from",
    "resources",
    "host_path_mounts",
    "configmap_mounts",
    "secret_mounts",
    "pvc_mounts",
    "nfs_mounts",
    "empty_dir_mounts",
    "csi_mounts",
    "security_context",
    "readiness_probe",
    "restart_policy",
})


@dataclass(frozen=True)
class PvcMount:
    claim_name: str
    mount_path: str
    read_only: bool


@dataclass(frozen=True)
class _EnvFromRef:
    """模板 env_from 的一条引用（值不落模板，部署期从可信本地目录解析）。"""

    kind: str          # "secret" | "configmap"
    name: str
    prefix: str | None
    optional: bool


@dataclass(frozen=True)
class DeployPlan:
    image: str
    env: dict[str, str]
    ports: list[str]
    sse_port: int
    health_path: str
    sse_path: str
    labels: dict[str, str]
    process: dict[str, Any] | None
    inherit_entrypoint: bool
    readiness_probe: dict[str, Any]
    resources: dict[str, int]
    pvc_mounts: tuple[PvcMount, ...]
    ready_timeout: float
    poll_interval: float
    verifier_secret: str = ""
    env_from: tuple[_EnvFromRef, ...] = ()
    ephemeral_cwd: str | None = None


_QUANTITY_RE = re.compile(
    r"^([0-9]+(?:\.[0-9]+)?)([a-zA-Z]*)$"
)
_BINARY_MULTIPLIERS = {
    "Ki": 1024,
    "Mi": 1024 ** 2,
    "Gi": 1024 ** 3,
    "Ti": 1024 ** 4,
    "Pi": 1024 ** 5,
    "Ei": 1024 ** 6,
}
_DECIMAL_MULTIPLIERS = {
    "": 1,
    "k": 10 ** 3,
    "M": 10 ** 6,
    "G": 10 ** 9,
    "T": 10 ** 12,
    "P": 10 ** 15,
    "E": 10 ** 18,
}


def _parse_quantity(value: Any, where: str) -> tuple[Decimal, str] | None:
    """K8s 资源量字符串 → (数值, 单位后缀)。空/0 返回 None；非法抛 DeployFailed。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise DeployFailed(f"adx deploy: {where} invalid quantity {value!r}")
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        raise DeployFailed(f"adx deploy: {where} must be a quantity string, got {value!r}")
    text = value.strip()
    if not text:
        return None
    match = _QUANTITY_RE.fullmatch(text)
    if match is None:
        raise DeployFailed(f"adx deploy: {where} cannot parse quantity {value!r}")
    number = Decimal(match.group(1))
    if number == 0:
        return None
    return number, match.group(2)


def _parse_cpu_millicores(value: Any, where: str) -> int | None:
    """CPU 量（如 '500m' / '2' / '1.5'）→ 整数 millicores；不能精确表示则报错。"""
    parsed = _parse_quantity(value, where)
    if parsed is None:
        return None
    number, suffix = parsed
    if suffix == "m":
        millicores = number
    elif suffix == "":
        millicores = number * 1000
    elif suffix in _DECIMAL_MULTIPLIERS:
        cores = number * Decimal(_DECIMAL_MULTIPLIERS[suffix])
        millicores = cores * 1000
    else:
        raise DeployFailed(f"adx deploy: {where} unsupported CPU quantity {value!r}")
    if millicores != millicores.to_integral_value() or millicores <= 0:
        raise DeployFailed(
            f"adx deploy: {where}={value!r} cannot be represented as exact positive millicores"
        )
    return int(millicores)


def _parse_memory_mib(value: Any, where: str) -> int | None:
    """内存量（如 '512Mi' / '1Gi' / '1024' 字节）→ 整数 MiB；不能精确表示则报错。"""
    parsed = _parse_quantity(value, where)
    if parsed is None:
        return None
    number, suffix = parsed
    if suffix in _BINARY_MULTIPLIERS:
        total_bytes = number * Decimal(_BINARY_MULTIPLIERS[suffix])
    elif suffix in _DECIMAL_MULTIPLIERS:
        total_bytes = number * Decimal(_DECIMAL_MULTIPLIERS[suffix])
    else:
        raise DeployFailed(f"adx deploy: {where} unsupported memory quantity {value!r}")
    mib = total_bytes / Decimal(1024 * 1024)
    if mib != mib.to_integral_value() or mib <= 0:
        raise DeployFailed(
            f"adx deploy: {where}={value!r} cannot be represented as exact positive MiB"
        )
    return int(mib)


def _has_items(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) > 0
    return bool(value)


def _parse_ports(main: dict[str, Any]) -> tuple[list[str], int]:
    ports: list[int] = []
    raw_ports = main.get("ports")
    if raw_ports is not None:
        if not isinstance(raw_ports, list):
            raise DeployFailed("adx deploy: main_container.ports must be a list")
        for idx, item in enumerate(raw_ports):
            if not isinstance(item, dict):
                raise DeployFailed(f"adx deploy: main_container.ports[{idx}] must be an object")
            port = item.get("container_port")
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                raise DeployFailed(
                    f"adx deploy: main_container.ports[{idx}].container_port must be "
                    f"1..65535, got {port!r}"
                )
            if port not in ports:
                ports.append(port)
    sse_port = main_sse_port(main)
    if isinstance(sse_port, bool) or not isinstance(sse_port, int) or not 1 <= sse_port <= 65535:
        raise DeployFailed(f"adx deploy: invalid main sse port {sse_port!r}")
    ordered = [sse_port] + [port for port in ports if port != sse_port]
    return [str(port) for port in ordered], sse_port


def adx_health_path(path: str) -> str:
    """Map the legacy Runtime default to the AgentServer HTTP health endpoint."""
    if not path or path in ("health", "/health"):
        return "/api/v1/health"
    return path if path.startswith("/") else f"/{path}"


def _translate_readiness_probe(main: dict[str, Any], sse_port: int, health_path: str) -> dict[str, Any]:
    probe = main.get("readiness_probe")
    if probe is None:
        probe = {}
    if not isinstance(probe, dict):
        raise DeployFailed("adx deploy: main_container.readiness_probe must be an object")
    probe_type = probe.get("probe_type") or MAIN_PROBE_DEFAULT["probe_type"]
    if probe_type != "http":
        # main 容器规范形恒为 http（gateway SSE 契约）；异常形态显式拒绝
        raise DeployFailed(
            f"adx deploy: unsupported main readiness_probe type {probe_type!r}; only http is supported"
        )
    initial_delay = probe.get("initial_delay")
    if initial_delay is None:
        initial_delay = MAIN_PROBE_DEFAULT["initial_delay"]
    period = probe.get("period")
    if period is None:
        period = MAIN_PROBE_DEFAULT["period"]
    if isinstance(initial_delay, bool) or not isinstance(initial_delay, int) or initial_delay < 0:
        raise DeployFailed(
            f"adx deploy: readiness_probe.initial_delay must be a non-negative integer, got {initial_delay!r}"
        )
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise DeployFailed(
            f"adx deploy: readiness_probe.period must be a positive integer, got {period!r}"
        )
    if probe.get("timeout") is not None:
        # main 容器 canonical 恒不支持 timeout（K8s 语义）；若来源异常显式拒绝
        raise DeployFailed(
            "adx deploy: readiness_probe.timeout is not supported on the main container probe"
        )
    return {
        "httpGet": {"port": int(sse_port), "path": health_path},
        "initialDelaySeconds": int(initial_delay),
        "periodSeconds": int(period),
    }


def _translate_security_context(main: dict[str, Any]) -> None:
    secctx = main.get("security_context")
    if secctx is None:
        return
    if not isinstance(secctx, dict):
        raise DeployFailed("adx deploy: main_container.security_context must be an object")
    # canonical 默认值来自 containers.SECCTX_DEFAULT；任何非默认值显式拒绝，
    # 避免 canonical 新增安全字段被静默忽略。
    for key, default in SECCTX_DEFAULT.items():
        value = secctx.get(key, default)
        if value != default:
            raise DeployFailed(
                f"adx deploy: main_container.security_context.{key}={value!r} cannot be "
                "translated safely; ADX Environment has no equivalent setting"
            )


def _translate_resources(main: dict[str, Any]) -> dict[str, int]:
    res = main.get("resources")
    if res is None:
        res = {}
    if not isinstance(res, dict):
        raise DeployFailed("adx deploy: main_container.resources must be an object")
    cpu_request = _parse_cpu_millicores(res.get("cpu_request"), "resources.cpu_request")
    cpu_limit = _parse_cpu_millicores(res.get("cpu_limit"), "resources.cpu_limit")
    mem_request = _parse_memory_mib(res.get("memory_request"), "resources.memory_request")
    mem_limit = _parse_memory_mib(res.get("memory_limit"), "resources.memory_limit")
    out: dict[str, int] = {}
    if cpu_request is not None or cpu_limit is not None:
        if cpu_limit is not None and cpu_request is not None and cpu_limit < cpu_request:
            raise DeployFailed(
                f"adx deploy: resources.cpu_limit ({cpu_limit}m) is below "
                f"resources.cpu_request ({cpu_request}m)"
            )
        # K8s 语义：仅设 limit 时 request 默认等于 limit；ADX 的 cpu 是预留请求
        out["cpu"] = cpu_request if cpu_request is not None else cpu_limit
        if cpu_limit is not None:
            out["cpu_limit"] = cpu_limit
    if mem_request is not None or mem_limit is not None:
        if mem_limit is not None and mem_request is not None and mem_limit < mem_request:
            raise DeployFailed(
                f"adx deploy: resources.memory_limit ({mem_limit}Mi) is below "
                f"resources.memory_request ({mem_request}Mi)"
            )
        out["memory"] = mem_request if mem_request is not None else mem_limit
        if mem_limit is not None:
            out["mem_limit"] = mem_limit
    return out


def _translate_command(main: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
    command = main.get("command")
    args = main.get("args")
    if command is not None and not isinstance(command, list):
        raise DeployFailed("adx deploy: main_container.command must be a list")
    if args is not None and not isinstance(args, list):
        raise DeployFailed("adx deploy: main_container.args must be a list")
    if command:
        argv = [str(item) for item in command]
        if args:
            argv.extend(str(item) for item in args)
        if not all(argv):
            raise DeployFailed("adx deploy: main_container.command/args contain empty elements")
        return {"commands": [argv]}, False
    if args:
        # K8s 语义:args 覆盖镜像 CMD 而保留 ENTRYPOINT；ADX 无等价表达，显式拒绝
        raise DeployFailed(
            "adx deploy: main_container.args without command cannot be translated to an "
            "ADX workload process; specify a full command or omit args to use the image entrypoint"
        )
    # 未覆盖启动命令：继承镜像 ENTRYPOINT/CMD 作为托管工作负载
    return None, True


def _is_valid_mount_path(value: Any) -> bool:
    """ADX 挂载目标：绝对路径、无控制字符、无 .. 路径段。"""
    if not isinstance(value, str) or not value.startswith("/"):
        return False
    if has_control(value):
        return False
    return ".." not in value.split("/")


def _mount_target(item: Any, where: str) -> tuple[str, bool]:
    if not isinstance(item, dict):
        raise DeployFailed(f"adx deploy: {where} must be an object")
    path = item.get("mount_path")
    if not _is_valid_mount_path(path):
        raise DeployFailed(f"adx deploy: {where}.mount_path must be an absolute path without traversal")
    read_only = item.get("read_only", False)
    if not isinstance(read_only, bool):
        raise DeployFailed(f"adx deploy: {where}.read_only must be a boolean")
    return path, read_only


def _translate_mounts(main: dict[str, Any]) -> tuple[PvcMount, ...]:
    unsupported = {
        "host_path_mounts": "hostPath",
        "configmap_mounts": "ConfigMap",
        "secret_mounts": "Secret",
        "nfs_mounts": "NFS",
        "csi_mounts": "CSI",
    }
    for key, label in unsupported.items():
        if _has_items(main.get(key)):
            raise DeployFailed(
                f"adx deploy: {key} ({label}) is not supported by the ADX provider; "
                "only pvc_mounts mapped through AGENT_RUNTIME_ADX_VOLUME_MAP are allowed"
            )
    pvc_mounts = main.get("pvc_mounts")
    if pvc_mounts is None:
        return ()
    if not isinstance(pvc_mounts, list):
        raise DeployFailed("adx deploy: main_container.pvc_mounts must be a list")
    mounts: list[PvcMount] = []
    targets: set[PurePosixPath] = set()
    for idx, item in enumerate(pvc_mounts):
        mount_path, read_only = _mount_target(item, f"pvc_mounts[{idx}]")
        claim_name = item.get("claim_name")
        if not isinstance(claim_name, str) or not claim_name.strip():
            raise DeployFailed(f"adx deploy: pvc_mounts[{idx}].claim_name is required")
        target = PurePosixPath(mount_path)
        if target in targets:
            raise DeployFailed(f"adx deploy: duplicate pvc mount target {mount_path!r} is not representable")
        targets.add(target)
        mounts.append(PvcMount(claim_name=claim_name, mount_path=mount_path, read_only=read_only))
    return tuple(mounts)


def _is_valid_env_ref_name(name: Any) -> bool:
    """envFrom 引用的 ConfigMap/Secret 名：单段、非空、≤253 字符、无控制字符。"""
    if not isinstance(name, str) or not name:
        return False
    if len(name) > 253 or "/" in name:
        return False
    if "\\" in name or has_control(name):
        return False
    return name not in (".", "..")


def _parse_env_from(main: dict[str, Any]) -> tuple[_EnvFromRef, ...]:
    """解析 canonical env_from 引用列表；非法形态显式拒绝（值不在模板内）。"""
    raw = main.get("env_from")
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise DeployFailed("adx deploy: main_container.env_from must be a list")
    if not raw:
        return ()
    refs: list[_EnvFromRef] = []
    for idx, item in enumerate(raw):
        where = f"env_from[{idx}]"
        if not isinstance(item, dict):
            raise DeployFailed(f"adx deploy: {where} must be an object")
        present = [
            key
            for key in ("secret_ref", "config_map_ref")
            if item.get(key) is not None
        ]
        if len(present) != 1:
            raise DeployFailed(
                f"adx deploy: {where} requires exactly one of secret_ref/config_map_ref"
            )
        ref_key = present[0]
        ref = item[ref_key]
        if not isinstance(ref, dict):
            raise DeployFailed(f"adx deploy: {where}.{ref_key} must be an object")
        name = ref.get("name")
        if not _is_valid_env_ref_name(name):
            raise DeployFailed(
                f"adx deploy: {where}.{ref_key}.name is invalid: {name!r}"
            )
        optional = ref.get("optional", False)
        if not isinstance(optional, bool):
            raise DeployFailed(
                f"adx deploy: {where}.{ref_key}.optional must be a boolean"
            )
        prefix = item.get("prefix")
        if prefix is not None and (
            not isinstance(prefix, str)
            or not _ENV_PREFIX_RE.fullmatch(prefix)
        ):
            raise DeployFailed(
                f"adx deploy: {where}.prefix must be an env-var-name prefix, got {prefix!r}"
            )
        refs.append(
            _EnvFromRef(
                kind=_ENV_FROM_KINDS[ref_key],
                name=name,
                prefix=prefix,
                optional=optional,
            )
        )
    if any(
        ref.kind == "secret" and ref.name == _AGENT_RPC_BEARER_SECRET
        for ref in refs
    ):
        raise DeployFailed(
            "adx deploy: env_from secret_ref "
            f"{_AGENT_RPC_BEARER_SECRET!r} is the Gateway bearer token and "
            "must not be passed to AgentServer; configure the verifier via "
            "AGENT_RUNTIME_AGENT_RPC_SECRET instead"
        )
    return tuple(refs)


def _translate_empty_dir(
    main: dict[str, Any], pvc_mounts: tuple[PvcMount, ...]
) -> str | None:
    """emptyDir → ADX Environment 可写层里的临时目录（经 create ``cwd`` 创建）。

    ADX Mount 必须带卷源（无 emptyDir 源类型），而 Environment 可写层天然是
    随实例生命周期的临时目录；用 ``cwd`` 让 Execd 在 Ready 前创建该目录及缺失
    父目录（企业版 ``/home/app/.jiuwenswarm`` + 嵌套 PVC profile 场景）。
    仅支持单个可写 emptyDir 目标；多个/只读/嵌套在持久卷内均显式拒绝。
    """
    raw = main.get("empty_dir_mounts")
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise DeployFailed("adx deploy: main_container.empty_dir_mounts must be a list")
    if not raw:
        return None
    if len(raw) > 1:
        raise DeployFailed("adx deploy: multiple empty_dir_mounts cannot share a single cwd")
    item = raw[0]
    target, read_only = _mount_target(item, "empty_dir_mounts[0]")
    unknown = set(item) - {"volume_name", "mount_path", "read_only"}
    if unknown:
        raise DeployFailed(f"adx deploy: empty_dir_mounts[0] has unsupported keys {sorted(unknown)}")
    if read_only:
        raise DeployFailed("adx deploy: empty_dir_mounts[0] cannot be read_only")
    # A profile volume may sit below cwd. The reverse would persist temporary data.
    cwd = PurePosixPath(target)
    for pvc in pvc_mounts:
        path = PurePosixPath(pvc.mount_path)
        if cwd == path:
            raise DeployFailed(f"adx deploy: empty_dir mount {target!r} collides with pvc mount target")
        if path in cwd.parents:
            raise DeployFailed(f"adx deploy: empty_dir mount {target!r} is nested under pvc mount {path}")
    return target


def _parse_ready_timeout(raw: Any) -> float:
    try:
        value = float(raw or DEFAULT_READY_TIMEOUT)
    except (TypeError, ValueError) as exc:
        raise DeployFailed(f"adx deploy: invalid ready_timeout {raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        return DEFAULT_READY_TIMEOUT
    return value


def _parse_poll_interval(raw: Any) -> float:
    try:
        value = float(raw or DEFAULT_READY_POLL_INTERVAL)
    except (TypeError, ValueError):
        return DEFAULT_READY_POLL_INTERVAL
    if not math.isfinite(value) or value <= 0:
        return DEFAULT_READY_POLL_INTERVAL
    return min(max(value, 0.1), 5.0)


def translate_pod_spec(pod_spec: Any) -> DeployPlan:
    """pod_spec（canonical 容器规范形）→ ADX 创建计划；不可安全转换即显式抛错。"""
    if not isinstance(pod_spec, dict):
        raise DeployFailed("adx deploy: pod_spec must be a dict")
    if _has_items(pod_spec.get("sidecars")):
        raise DeployFailed(
            "adx deploy: sidecars are not supported by the ADX provider "
            "(ADX Environment has a single workload process)"
        )
    if _has_items(pod_spec.get("init_sidecars")):
        raise DeployFailed(
            "adx deploy: init_sidecars are not supported by the ADX provider "
            "(ADX Environment has no init container semantics)"
        )
    raw_main = pod_spec.get("main_container")
    spec = normalize_pod_spec(dict(pod_spec))
    main = spec.get("main_container")
    if not isinstance(main, dict) or not isinstance(raw_main, dict):
        raise DeployFailed("adx deploy: pod spec has no main_container")
    unknown_main = set(main) - _MAIN_CONTAINER_KNOWN_KEYS
    if unknown_main:
        raise DeployFailed(
            "adx deploy: main_container has fields ADX provider cannot translate "
            f"safely: {sorted(unknown_main)}"
        )
    # 与 K8s 渲染（k8s.py `_build_pod_body`）同源：stock 模板统一调用上游
    # with_agent_rpc_secret。配置 AGENT_RUNTIME_AGENT_RPC_SECRET 时移除旧
    # jiuwenswarm-agent-rpc bearer 引用并追加 verifier secret_ref；route 与
    # autoscale（缓存 pod_spec_json）的渲染结果因此一致。
    main = with_agent_rpc_secret(main)

    image = main.get("image")
    if not isinstance(image, str) or not image.strip():
        raise DeployFailed(
            "adx deploy: main_container.image is required for an ADX Environment"
        )
    image = image.strip()

    env_from = _parse_env_from(main)

    raw_env = main.get("env") or {}
    if not isinstance(raw_env, dict):
        raise DeployFailed("adx deploy: main_container.env must be an object")
    env: dict[str, str] = {}
    for key, value in raw_env.items():
        if not isinstance(key, str) or not key or not isinstance(value, str):
            raise DeployFailed(
                "adx deploy: main_container.env must map non-empty strings to strings"
            )
        env[key] = value

    port_list, sse_port = _parse_ports(main)
    health_path = adx_health_path(main_health_path(main))
    readiness_probe = _translate_readiness_probe(main, sse_port, health_path)

    process, inherit_entrypoint = _translate_command(main)
    _translate_security_context(main)
    pvc_mounts = _translate_mounts(main)
    ephemeral_cwd = _translate_empty_dir(main, pvc_mounts)
    resources = _translate_resources(main)

    raw_labels = pod_spec.get("pod_labels") or {}
    if not isinstance(raw_labels, dict):
        raise DeployFailed("adx deploy: pod_labels must be an object")
    labels: dict[str, str] = {}
    for key, value in raw_labels.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise DeployFailed("adx deploy: pod_labels must map strings to strings")
        labels[key] = value

    if pod_spec.get("node_name"):
        raise DeployFailed(
            "adx deploy: pod_spec.node_name cannot be translated; ADX placement uses "
            "ADX scheduling configuration, not Kubernetes node binding"
        )
    if pod_spec.get("fs_group") is not None:
        raise DeployFailed(
            "adx deploy: pod_spec.fs_group (Pod securityContext.fsGroup) has no "
            "equivalent in ADX Environment"
        )

    sse_path = "/api/v1/events/stream"
    if pod_spec.get("sse_path") not in (None, "", "/sse", sse_path):
        raise DeployFailed("adx deploy: unsupported Gateway sse_path")

    ready_timeout = _parse_ready_timeout(pod_spec.get("ready_timeout"))
    poll_interval = _parse_poll_interval(pod_spec.get("ready_poll_interval"))

    return DeployPlan(
        image=image,
        env=env,
        ports=port_list,
        sse_port=sse_port,
        health_path=health_path,
        sse_path=sse_path,
        labels=labels,
        process=process,
        inherit_entrypoint=inherit_entrypoint,
        readiness_probe=readiness_probe,
        resources=resources,
        pvc_mounts=pvc_mounts,
        ready_timeout=ready_timeout,
        poll_interval=poll_interval,
        verifier_secret=agent_rpc_secret_name() if is_stock_agentserver(main) else "",
        env_from=env_from,
        ephemeral_cwd=ephemeral_cwd,
    )


def _resolve_env_from(root: str | None, refs: tuple[_EnvFromRef, ...]) -> dict[str, str]:
    """把模板 env_from 引用从可信本地目录解析为明文 env（值不落日志/模板）。

    目录布局（由部署侧只读挂载现有 ConfigMap/Secret 投影，密钥不进模板）::

        {AGENT_RUNTIME_ADX_ENV_SOURCES_DIR}/configmap/{name}/{key}
        {AGENT_RUNTIME_ADX_ENV_SOURCES_DIR}/secret/{name}/{key}

    语义对齐 K8s envFrom：按列表顺序合并（后者覆盖前者）、应用 ``prefix``、
    跳过 ``.`` 开头的投影元数据与不是合法环境变量名的键；``optional=true`` 的
    缺失来源跳过，必填来源缺失报错。未配置解析目录而模板声明 env_from 时显式拒绝。
    """
    resolved: dict[str, str] = {}
    if not refs:
        return resolved
    if not root:
        raise DeployFailed(
            "adx deploy: main_container.env_from requires "
            "AGENT_RUNTIME_ADX_ENV_SOURCES_DIR pointing to a trusted local "
            "directory with configmap/<name>/<key> and secret/<name>/<key> files"
        )
    for ref in refs:
        base = Path(root).resolve() / ref.kind / ref.name
        if base.parent.is_symlink() or base.is_symlink():
            raise DeployFailed("adx env_from source directory cannot be a symlink")
        if not base.is_dir():
            if ref.optional:
                logger.info(
                    "adx env_from optional source absent: kind=%s name=%s",
                    ref.kind, ref.name,
                )
                continue
            raise DeployFailed(
                f"adx deploy: env_from source {ref.kind}/{ref.name} is missing "
                "under AGENT_RUNTIME_ADX_ENV_SOURCES_DIR"
            )
        try:
            entries = sorted(base.iterdir(), key=lambda item: item.name)
        except OSError as exc:
            raise DeployFailed(
                f"adx deploy: cannot list env_from source {ref.kind}/{ref.name}: "
                f"{type(exc).__name__}"
            ) from exc
        count = 0
        for entry in entries:
            key = entry.name
            if key.startswith("."):
                continue  # K8s 卷投影元数据（..data / ..2026_...）
            try:
                target = entry.resolve(strict=True)
            except (OSError, RuntimeError):
                raise DeployFailed("adx env_from invalid projection link") from None
            if not target.is_relative_to(base):
                raise DeployFailed("adx env_from link escapes source directory")
            if not target.is_file():
                continue
            combined = f"{ref.prefix or ''}{key}"
            if not _ENV_KEY_RE.fullmatch(combined):
                logger.warning(
                    "adx env_from skips invalid env key: source=%s/%s key=%r",
                    ref.kind, ref.name, key,
                )
                continue
            try:
                value = target.read_bytes().decode("utf-8")
                if "\x00" in value:
                    raise DeployFailed("adx env_from value contains NUL")
            except (OSError, UnicodeDecodeError) as exc:
                raise DeployFailed(
                    f"adx deploy: cannot read env_from source {ref.kind}/{ref.name} "
                    f"key {key!r}: {type(exc).__name__}"
                ) from None
            resolved[combined] = value
            count += 1
        logger.info(
            "adx env_from resolved: kind=%s name=%s keys=%d prefix=%s",
            ref.kind, ref.name, count, bool(ref.prefix),
        )
    return resolved


def resolve_deploy_env(root: str | None, plan: DeployPlan) -> dict[str, str]:
    """Only the final, explicitly configured Secret may supply the RPC verifier."""
    if not plan.verifier_secret:
        return {**_resolve_env_from(root, plan.env_from), **plan.env}
    # with_agent_rpc_secret appends the dedicated, unprefixed Secret last.
    expected = _EnvFromRef("secret", plan.verifier_secret, None, False)
    if not plan.env_from or plan.env_from[-1] != expected:
        raise DeployFailed("adx deploy: required RPC verifier source missing")
    other = _resolve_env_from(root, plan.env_from[:-1])
    verifier = _resolve_env_from(root, plan.env_from[-1:])
    digest = verifier.get(_RPC_DIGEST_ENV, "")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise DeployFailed("adx deploy: invalid or missing RPC verifier digest")
    if _RPC_DIGEST_ENV in plan.env or _RPC_DIGEST_ENV in other:
        raise DeployFailed("adx deploy: conflicting RPC verifier source")
    return {**other, **verifier, **plan.env}
