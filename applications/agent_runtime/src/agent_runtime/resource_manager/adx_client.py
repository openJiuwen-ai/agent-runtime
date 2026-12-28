# coding: utf-8
"""RM 的 ADX Environment 实现（AGENT_RUNTIME_DEPLOY_MODE=adx）。

对上层（RM orchestrator/sweeper）完整实现 ``K8sPodClient`` 契约的 ADX 版本：
一次 ``deploy(pod_spec)`` 仅接受本次新建的一个 ADX Environment，
``pod_id`` 即 Environment ID，``pod_sse_url`` 是完整可信 Ingress SSE 地址
``https://{ingress}/{environment_id}/{sse_port}{sse_path}``，``pod_ip`` 保存
Ingress 主机名（仅供展示/诊断；实际探测走 Provider 自己的 Ingress 组装）。

环境变量（``AdxPodClient.from_env()``，前缀 ``AGENT_RUNTIME_ADX_``）：

- ``AGENT_RUNTIME_ADX_API_URL``          必填；管理面 HTTPS 基址（无 query/fragment/凭据）
- ``AGENT_RUNTIME_ADX_INGRESS_URL``      必填；数据面可信 HTTPS 入口基址
- ``AGENT_RUNTIME_ADX_API_KEY``          必填；管理面 ``X-Auth`` 凭据（绝不进日志/URL/异常）
- ``AGENT_RUNTIME_ADX_INGRESS_KEY``      必填；入口 ``X-Auth`` 凭据（同上）
- ``AGENT_RUNTIME_ADX_NAMESPACE``        默认 ``default``（环境 ID = ``{namespace}-{name}``）
- ``AGENT_RUNTIME_ADX_NAME_PREFIX``      默认 ``agentserver``（每次逻辑创建生成唯一名）
- ``AGENT_RUNTIME_ADX_REQUEST_TIMEOUT``  单次管理面请求超时秒，默认 30
- ``AGENT_RUNTIME_ADX_HEALTH_PROBE_TIMEOUT`` 单次探活超时秒；缺省回退
  ``AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT``（默认 3）
- ``AGENT_RUNTIME_ADX_VOLUME_MAP``       JSON：claim_name → 平台已分配目录卷的显式映射
  （缺省=无挂载）。条目字段：``storage_domain``、``path`` 必填（相对路径，禁止越界）；
  ``volume_id`` 默认合法 claim_name，``access_mode`` 默认 ``shared``，
  ``create_if_missing`` 默认 false，``create_options`` 可选（要求 create_if_missing=true）。
- ``AGENT_RUNTIME_ADX_ENV_SOURCES_DIR``  可选；可信本地目录，用于解析模板 ``env_from``
  （布局 ``configmap/<name>/<key>``、``secret/<name>/<key>``，由部署侧只读挂载现有
  ConfigMap/Secret 投影；密钥不进模板/日志）。未配置而模板声明 env_from 时显式拒绝。

关键契约见仓库规格 specs/agent_runtime/adx-provider.md。

- **创建身份**：Provider 每次逻辑创建生成唯一 Environment 名与 ``X-Request-Id``
  （``create-<uuid4>``），重试沿用相同身份及相同请求体；结果不明时把请求身份记入
  ``uncertain_creates`` 供对账，禁止换名盲目重建。
- **归属校验**：仅 ``newlyCreated`` 严格为布尔 ``true``、返回 ``environmentId`` 等于
  ``{namespace}-{name}`` 且 ``requestId`` 等于本次创建请求 ID 才交付入池
  （``PodDeployInfo.newly_created=True``）。复用、缺失、类型错误、归属不明一律抛
  ``DeployFailed`` 且**不携带可删 ID**（不设置 ``pod_id``/``namespace`` 属性）。
  仅明确本次新建并确认归属后、后续步骤（Ingress 就绪确认）失败或取消时，才把补偿 ID
  挂在异常上交给上层兜底删除。
- **模板转换**：主容器镜像/env/端口/启动命令/资源/readinessProbe/标签按 ADX
  Environment 契约翻译；``pvc_mounts`` 按 VOLUME_MAP 映射为目录卷引用挂载
  （保留 ``mount_path`` 与 ``read_only``）；``env_from`` 从可信本地目录解析为明文
  env（按列表顺序合并、支持 prefix/optional，显式 ``env`` 覆盖 envFrom）；单个可写
  ``empty_dir_mounts`` 映射为 Environment 可写层的临时目录（经 create ``cwd`` 让
  Execd 就绪前创建目录及父目录），多个/只读/嵌套在持久卷内拒绝；``sidecars``/
  ``init_sidecars``/ConfigMap/Secret/NFS/CSI/hostPath 挂载、非默认
  ``security_context``、``node_name``/``fs_group``、无 command 的 args 等不能安全
  转换的关键字段**显式抛 DeployFailed**，不静默忽略。
- **卷**：部署前 ensure 每个被引用卷（POST /api/environment/v1/volumes），返回定义
  与期望不一致（source/access_mode/create_if_missing/create_options 冲突）即拒绝；
  释放只删 Environment，**绝不删 Volume/平台目录**。
- **状态查询**：``get_pod`` 仅对「管理面结构化确认的 404 NOT_FOUND」返回 ``None``；
  控制面不可达/超时/未确认 404/响应畸形一律抛异常（sweeper 只计 failed、下拍重试，
  不会误 purge 健康实例）。
- **探活**：先查管理面精确实例状态：已暂停/未运行实例直接返回 ``True``（跳过主动
  探活、不唤醒暂停实例，也不累计健康失败）。运行中再带入口凭据经 Ingress 探测：
  HTTP < 400 且 JSON ok 为真才健康；404/400/401/403/409/426/429/502/503/504 及网络异常视为入口级/来源
  不明故障，抛异常交 sweeper 下拍重试（不累计 ``health_fails``）；其余非 200（如
  500/501/505）才判定为应用自身不健康返回 ``False``。
- **批量 cleanup**：``list_pods`` 显式拒绝——ADX 实例视图不暴露 labels，无法按
  label 校验归属，避免误删同租户其他 Environment。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import os
import re
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from ..containers import (
    SECCTX_DEFAULT,
    main_health_path,
    main_sse_port,
    normalize_pod_spec,
)
from ..errors import DeployFailed
from ..spec_fields import agent_rpc_secret_name, is_stock_agentserver, with_agent_rpc_secret
from .models import PodDeployInfo, PodInfo

logger = logging.getLogger("agent_runtime.resource_manager.adx")

# ---- 默认值（与 config.py / k8s.py 的默认保持同源；改默认须同步）----
DEFAULT_NAMESPACE = "default"
DEFAULT_NAME_PREFIX = "agentserver"
DEFAULT_REQUEST_TIMEOUT = 30.0
DEFAULT_HEALTH_PROBE_TIMEOUT = 3.0
DEFAULT_READY_TIMEOUT = 300.0
DEFAULT_READY_POLL_INTERVAL = 1.0

# deploy 总预算 = ready_timeout - 注册预留（给上层 REGISTER 留余量；follower 等待
# 上界是 ready_timeout + 10s，预留 5s 足够覆盖一次 Redis REGISTER）。
REGISTER_RESERVE_SECONDS = 5.0
_RPC_DIGEST_ENV = "JIUWENSWARM_AGENT_RPC_TOKEN_SHA256"
_CREATE_MIN_ATTEMPTS_BUDGET = 0.5

API_BASE_PATH = "/api/environment/v1"

# 入口（Ingress→Relay）自身可能生成的状态码集合：这些状态不能证明请求到达应用，
# 探活时一律按「来源不明/入口故障」上抛重试，不计应用健康失败。
INGRESS_ERROR_STATUSES = frozenset({400, 401, 403, 404, 409, 426, 429, 502, 503, 504})

_VOLUME_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,256}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MODE_RE = re.compile(r"^0[0-7]{3}$")
_UNCERTAIN_CREATES_MAX = 64
# envFrom 解析：键须符合 K8s 环境变量名（非法键按 K8s 语义跳过并留痕）
_ENV_KEY_RE = re.compile(r"^[-._a-zA-Z][-._a-zA-Z0-9]*$")
_ENV_FROM_KINDS = {"secret_ref": "secret", "config_map_ref": "configmap"}
# Gateway bearer Secret/变量：AgentServer 仅允许 verifier 摘要（上游
# deploy_handler/.env.example 契约），旧 bearer 不得进入 ADX 环境。
_AGENT_RPC_BEARER_SECRET = "jiuwenswarm-agent-rpc"
_AGENT_RPC_BEARER_ENV = "JIUWENSWARM_AGENT_RPC_TOKEN"

# 单一来源取 canonical 默认值（含 run_as_non_root/allow_privilege_escalation/
# selinux_type/seccomp_localhost_profile）：任何非默认值均显式拒绝，避免新增字段
# 被静默忽略。
_SECURITY_CONTEXT_DEFAULTS: dict[str, Any] = dict(SECCTX_DEFAULT)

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


# ---------------------------------------------------------------- 配置校验/解析


def _has_control(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _normalize_https_url(name: str, raw: Any) -> str:
    """校验并规整 HTTPS 基址：必须 https、含主机、无凭据/query/fragment。"""
    if not isinstance(raw, str):
        raise ValueError(f"{name} must be a string")
    text = raw.strip()
    if not text or _has_control(text) or any(ch.isspace() for ch in text):
        raise ValueError(f"{name} must be a valid https URL")
    try:
        parts = urlsplit(text)
        _ = parts.port  # 非法端口触发 ValueError
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid https URL: {exc}") from exc
    if parts.scheme.lower() != "https":
        raise ValueError(f"{name} must use https")
    if not parts.hostname:
        raise ValueError(f"{name} must include a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{name} must not contain credentials")
    if parts.query or parts.fragment:
        raise ValueError(f"{name} must not contain query or fragment")
    path = parts.path.rstrip("/")
    if path and not path.startswith("/"):
        raise ValueError(f"{name} has an invalid path")
    return f"https://{parts.netloc}{path}"


def _validate_token(name: str, value: Any) -> str:
    """校验 namespace / name_prefix：ASCII 安全字符集（不含 ``:``、``{``、``}``）。

    Environment ID 会作为 ``pod_id`` 进入 Redis 键名与 ``scope:pods`` 成员
    （``{scope_id}:{pod_id}``），禁止 ``:``/``{``/``}`` 与控制字符。
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    value = value.strip()
    if len(value.encode("utf-8")) > 200 or _has_control(value):
        raise ValueError(f"{name} is too long or contains control characters")
    if not _SAFE_TOKEN_RE.fullmatch(value):
        raise ValueError(
            f"{name} must match [A-Za-z0-9][A-Za-z0-9._-]* "
            "(no ':', '{' or '}')"
        )
    return value


def _positive_float(name: str, raw: Any) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive number, got {raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number, got {raw!r}")
    return value


def _validate_volume_id(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not _VOLUME_ID_RE.fullmatch(value)
        or value in (".", "..")
    ):
        raise ValueError(
            "volume_id must contain 1-256 ASCII letters, digits, dots, "
            "underscores or hyphens; '.' and '..' are invalid"
        )
    return value


def _validate_volume_path(value: Any) -> str:
    """目录卷相对路径：非空、无前导/尾随斜杠、无空段、无 '.'/'..'、无控制字符。"""
    if not isinstance(value, str) or not value:
        raise ValueError("volume map path must be a non-empty relative path")
    if len(value.encode("utf-8")) > 4096 or _has_control(value):
        raise ValueError("volume map path is too long or contains control characters")
    if value.startswith("/") or value.endswith("/") or "\\" in value:
        raise ValueError(
            f"volume map path must be a relative POSIX path without leading/trailing "
            f"slash or backslash, got {value!r}"
        )
    segments = value.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise ValueError(f"volume map path escapes or is not normalized: {value!r}")
    return value


def _validate_env_sources_dir(raw: Any) -> str | None:
    """AGENT_RUNTIME_ADX_ENV_SOURCES_DIR：可信 envFrom 解析根目录（绝对路径，可空）。"""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("AGENT_RUNTIME_ADX_ENV_SOURCES_DIR must be a string path")
    text = raw.strip()
    if not text:
        return None
    if _has_control(text):
        raise ValueError(
            "AGENT_RUNTIME_ADX_ENV_SOURCES_DIR contains control characters"
        )
    if not os.path.isabs(text):
        raise ValueError(
            "AGENT_RUNTIME_ADX_ENV_SOURCES_DIR must be an absolute path"
        )
    return os.path.normpath(text)


def _validate_create_options(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("volume map create_options must be an object")
    unknown = set(value) - {"uid", "gid", "mode"}
    if unknown:
        raise ValueError(
            f"volume map create_options unknown keys {sorted(unknown)}; "
            "allowed: ['gid', 'mode', 'uid']"
        )
    out: dict[str, Any] = {}
    for key in ("uid", "gid"):
        raw = value.get(key)
        if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw < 4294967295:
            raise ValueError(
                f"volume map create_options.{key} must be an integer from 0 to 4294967294"
            )
        out[key] = raw
    mode = value.get("mode")
    if not isinstance(mode, str) or not _MODE_RE.fullmatch(mode):
        raise ValueError(
            "volume map create_options.mode must be four octal digits from 0000 to 0777"
        )
    out["mode"] = mode
    return {"uid": out["uid"], "gid": out["gid"], "mode": out["mode"]}


@dataclass(frozen=True)
class AdxVolumeMapping:
    """一个 claim_name → 平台已分配目录卷的显式映射（AGENT_RUNTIME_ADX_VOLUME_MAP 条目）。"""

    claim_name: str
    volume_id: str
    storage_domain: str
    path: str
    access_mode: str = "shared"
    create_if_missing: bool = False
    create_options: dict[str, Any] | None = None

    def ensure_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "id": self.volume_id,
            "source": {
                "type": "directory",
                "storage_domain": self.storage_domain,
                "path": self.path,
            },
            "access_mode": self.access_mode,
            "create_if_missing": self.create_if_missing,
        }
        if self.create_options is not None:
            body["create_options"] = dict(self.create_options)
        return body


def parse_volume_map(raw: str | None) -> dict[str, AdxVolumeMapping]:
    """解析 AGENT_RUNTIME_ADX_VOLUME_MAP（JSON 对象，键为 claim_name）。

    空值/未配置返回空映射（模板无挂载时合法）。任何字段非法、路径越界、未知键、
    不同 claim 映射到同一 volume_id 但定义不同均抛 ValueError（启动期 fail-fast，
    不通过根前缀推算业务目录）。
    """
    if raw is None or not str(raw).strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise ValueError(
            "AGENT_RUNTIME_ADX_VOLUME_MAP must be a valid JSON object"
        ) from exc
    if not isinstance(parsed, dict):
        raise ValueError("AGENT_RUNTIME_ADX_VOLUME_MAP must be a JSON object keyed by claim_name")
    allowed = {
        "storage_domain",
        "path",
        "volume_id",
        "access_mode",
        "create_if_missing",
        "create_options",
    }
    out: dict[str, AdxVolumeMapping] = {}
    by_volume: dict[str, AdxVolumeMapping] = {}
    for claim_name, entry in parsed.items():
        if not isinstance(claim_name, str) or not claim_name.strip():
            raise ValueError("AGENT_RUNTIME_ADX_VOLUME_MAP keys must be non-empty claim names")
        if not isinstance(entry, dict):
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}] must be an object"
            )
        unknown = set(entry) - allowed
        if unknown:
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}] unknown keys {sorted(unknown)}"
            )
        storage_domain = entry.get("storage_domain")
        if (
            not isinstance(storage_domain, str)
            or not storage_domain.strip()
            or len(storage_domain.encode("utf-8")) > 256
            or _has_control(storage_domain)
        ):
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}].storage_domain is required"
            )
        path = _validate_volume_path(entry.get("path"))
        volume_id = _validate_volume_id(entry.get("volume_id", claim_name))
        access_mode = entry.get("access_mode", "shared")
        if access_mode not in ("shared", "exclusive"):
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}].access_mode must be "
                "'shared' or 'exclusive'"
            )
        create_if_missing = entry.get("create_if_missing", False)
        if not isinstance(create_if_missing, bool):
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}].create_if_missing must be a boolean"
            )
        raw_options = entry.get("create_options")
        create_options = None
        if raw_options is not None:
            if not create_if_missing:
                raise ValueError(
                    f"AGENT_RUNTIME_ADX_VOLUME_MAP[{claim_name!r}].create_options "
                    "requires create_if_missing=true"
                )
            create_options = _validate_create_options(raw_options)
        mapping = AdxVolumeMapping(
            claim_name=claim_name,
            volume_id=volume_id,
            storage_domain=storage_domain,
            path=path,
            access_mode=access_mode,
            create_if_missing=create_if_missing,
            create_options=create_options,
        )
        previous = by_volume.get(volume_id)
        if previous is not None and previous != mapping:
            raise ValueError(
                f"AGENT_RUNTIME_ADX_VOLUME_MAP: claims {previous.claim_name!r} and "
                f"{claim_name!r} map to volume_id {volume_id!r} with conflicting definitions"
            )
        by_volume[volume_id] = mapping
        out[claim_name] = mapping
    return out


# ---------------------------------------------------------------- 模板翻译


@dataclass(frozen=True)
class _PvcMount:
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
class _DeployPlan:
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
    pvc_mounts: tuple[_PvcMount, ...]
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
    number_text, suffix = match.group(1), match.group(2)
    try:
        number = Decimal(number_text)
    except InvalidOperation as exc:  # pragma: no cover - 正则已限定数字
        raise DeployFailed(f"adx deploy: {where} cannot parse quantity {value!r}") from exc
    if number == 0:
        return None
    if number < 0:
        raise DeployFailed(f"adx deploy: {where} must not be negative: {value!r}")
    return number, suffix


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
    probe_type = probe.get("probe_type") or "http"
    if probe_type != "http":
        # main 容器规范形恒为 http（gateway SSE 契约）；异常形态显式拒绝
        raise DeployFailed(
            f"adx deploy: unsupported main readiness_probe type {probe_type!r}; only http is supported"
        )
    initial_delay = probe.get("initial_delay")
    if initial_delay is None:
        initial_delay = 5
    period = probe.get("period")
    if period is None:
        period = 5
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
    for key, default in _SECURITY_CONTEXT_DEFAULTS.items():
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


def _translate_mounts(main: dict[str, Any]) -> tuple[_PvcMount, ...]:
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
    mounts: list[_PvcMount] = []
    targets: set[str] = set()
    for idx, item in enumerate(pvc_mounts):
        if not isinstance(item, dict):
            raise DeployFailed(f"adx deploy: pvc_mounts[{idx}] must be an object")
        claim_name = item.get("claim_name")
        mount_path = item.get("mount_path")
        read_only = item.get("read_only", False)
        if not isinstance(claim_name, str) or not claim_name.strip():
            raise DeployFailed(f"adx deploy: pvc_mounts[{idx}].claim_name is required")
        if (
            not isinstance(mount_path, str)
            or not mount_path.startswith("/")
            or _has_control(mount_path)
            or ".." in mount_path.split("/")
        ):
            raise DeployFailed(
                f"adx deploy: pvc_mounts[{idx}].mount_path must be an absolute path "
                f"without traversal, got {mount_path!r}"
            )
        if not isinstance(read_only, bool):
            raise DeployFailed(f"adx deploy: pvc_mounts[{idx}].read_only must be a boolean")
        if mount_path in targets:
            raise DeployFailed(
                f"adx deploy: duplicate pvc mount target {mount_path!r} is not representable"
            )
        targets.add(mount_path)
        mounts.append(_PvcMount(claim_name=claim_name, mount_path=mount_path, read_only=read_only))
    return tuple(mounts)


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
        if (
            not isinstance(name, str)
            or not name
            or len(name) > 253
            or name in (".", "..")
            or "/" in name
            or "\\" in name
            or _has_control(name)
        ):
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
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", prefix)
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
    for ref in refs:
        if ref.kind == "secret" and ref.name == _AGENT_RPC_BEARER_SECRET:
            raise DeployFailed(
                "adx deploy: env_from secret_ref "
                f"{_AGENT_RPC_BEARER_SECRET!r} is the Gateway bearer token and "
                "must not be passed to AgentServer; configure the verifier via "
                "AGENT_RUNTIME_AGENT_RPC_SECRET instead"
            )
    return tuple(refs)


def _translate_empty_dir(
    main: dict[str, Any], pvc_mounts: tuple[_PvcMount, ...]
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
    targets: list[str] = []
    for idx, item in enumerate(raw):
        where = f"empty_dir_mounts[{idx}]"
        if not isinstance(item, dict):
            raise DeployFailed(f"adx deploy: {where} must be an object")
        unknown = set(item) - {"volume_name", "mount_path", "read_only"}
        if unknown:
            raise DeployFailed(
                f"adx deploy: {where} has unsupported keys {sorted(unknown)}"
            )
        mount_path = item.get("mount_path")
        if (
            not isinstance(mount_path, str)
            or not mount_path.startswith("/")
            or _has_control(mount_path)
            or ".." in mount_path.split("/")
        ):
            raise DeployFailed(
                f"adx deploy: {where}.mount_path must be an absolute path "
                f"without traversal, got {mount_path!r}"
            )
        read_only = item.get("read_only", False)
        if not isinstance(read_only, bool):
            raise DeployFailed(f"adx deploy: {where}.read_only must be a boolean")
        if read_only:
            raise DeployFailed(
                f"adx deploy: {where} sets read_only=true; the ADX ephemeral "
                "directory mapping is writable and cannot be read-only"
            )
        targets.append(mount_path)
    if len(targets) > 1:
        raise DeployFailed(
            "adx deploy: multiple empty_dir_mounts cannot be mapped; ADX creates a "
            f"single ephemeral working directory via cwd (got {len(targets)} targets)"
        )
    target = targets[0]
    target_prefix = target.rstrip("/") + "/"
    for pvc in pvc_mounts:
        if pvc.mount_path == target:
            raise DeployFailed(
                f"adx deploy: empty_dir mount {target!r} collides with pvc mount target"
            )
        if pvc.mount_path.startswith(target_prefix):
            # 企业版形态：PVC 挂在 emptyDir 子路径下（/home/app/.jiuwenswarm/profile），
            # cwd 会在就绪前创建父目录，允许。
            continue
        if target.startswith(pvc.mount_path.rstrip("/") + "/"):
            raise DeployFailed(
                f"adx deploy: empty_dir mount {target!r} is nested under pvc mount "
                f"{pvc.mount_path!r}; refusing to create an ephemeral directory "
                "inside a persistent volume"
            )
    return target


def _translate_pod_spec(pod_spec: Any) -> _DeployPlan:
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
    if not isinstance(main, dict):
        raise DeployFailed("adx deploy: pod spec has no main_container")
    if not isinstance(raw_main, dict):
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

    try:
        ready_timeout = float(pod_spec.get("ready_timeout") or DEFAULT_READY_TIMEOUT)
    except (TypeError, ValueError) as exc:
        raise DeployFailed(
            f"adx deploy: invalid ready_timeout {pod_spec.get('ready_timeout')!r}"
        ) from exc
    if not math.isfinite(ready_timeout) or ready_timeout <= 0:
        ready_timeout = DEFAULT_READY_TIMEOUT

    try:
        poll_interval = float(
            pod_spec.get("ready_poll_interval") or DEFAULT_READY_POLL_INTERVAL
        )
    except (TypeError, ValueError):
        poll_interval = DEFAULT_READY_POLL_INTERVAL
    if not math.isfinite(poll_interval) or poll_interval <= 0:
        poll_interval = DEFAULT_READY_POLL_INTERVAL
    poll_interval = min(max(poll_interval, 0.1), 5.0)

    return _DeployPlan(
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


# ---------------------------------------------------------------- 响应解析


def _decode_envelope(resp: httpx.Response, *, what: str) -> Any:
    """解包管理面成功响应：``{code, message, data}``，``data`` 为 Base64 JSON。"""
    try:
        payload = resp.json()
    except ValueError as exc:
        raise DeployFailed(
            f"adx {what}: non-JSON success response (HTTP {resp.status_code})"
        ) from exc
    if not isinstance(payload, dict):
        raise DeployFailed(f"adx {what}: invalid success response shape")
    code = payload.get("code", resp.status_code)
    if isinstance(code, int) and code >= 400:
        detail = _format_error(_parse_error_detail(resp))
        raise DeployFailed(f"adx {what}: envelope code {code}: {detail}")
    raw = payload.get("data")
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        try:
            decoded = base64.b64decode(raw)
            return json.loads(decoded)
        except (ValueError, TypeError) as exc:
            raise DeployFailed(f"adx {what}: malformed response data: {exc}") from exc
    return raw


def _parse_error_detail(resp: httpx.Response) -> dict[str, Any]:
    """提取 ADX 稳定错误契约字段（永不抛异常；非结构化响应只保留状态）。"""
    out: dict[str, Any] = {
        "status": int(resp.status_code),
        "code": "",
        "retry": "",
        "outcome": "",
        "requestId": "",
        "environmentId": "",
    }
    try:
        payload = resp.json()
    except Exception:  # noqa: BLE001 - 非 JSON 错误体
        return out
    if not isinstance(payload, dict):
        return out
    err = payload.get("error")
    detail = err if isinstance(err, dict) else {}
    out["code"] = str(detail.get("code") or "")
    out["retry"] = str(detail.get("retry") or "")
    out["outcome"] = str(detail.get("outcome") or "")
    out["requestId"] = str(
        detail.get("requestId")
        or resp.headers.get("x-request-id")
        or ""
    )
    out["environmentId"] = str(detail.get("environmentId") or "")
    return out


def _format_error(detail: dict[str, Any]) -> str:
    return (
        f"status={detail.get('status')} code={detail.get('code') or '-'} "
        f"retry={detail.get('retry') or '-'} outcome={detail.get('outcome') or '-'} "
        f"request_id={detail.get('requestId') or '-'} "
        f"environment_id={detail.get('environmentId') or '-'}"
    )


def _confirmed_not_found(detail: dict[str, Any]) -> bool:
    """仅管理面结构化确认的 404 NOT_FOUND 才视为「资源确实不存在」。"""
    return detail.get("status") == 404 and detail.get("code") == "NOT_FOUND"


def _attach_owner(exc: BaseException, pod_id: str, namespace: str) -> None:
    """给异常挂上可补偿的 Environment 身份（仅归属已确认时调用）。"""
    for attr, value in (("pod_id", pod_id), ("namespace", namespace)):
        try:
            setattr(exc, attr, value)
        except Exception:  # noqa: BLE001 - 个别异常类型不可写属性
            pass


def _volume_spec_conflict(mapping: AdxVolumeMapping, spec: Any) -> str:
    """比对 ensure 返回的卷定义与期望映射；一致返回空串，否则返回冲突原因。"""
    if not isinstance(spec, dict):
        return "ensure response is missing the volume spec"
    if spec.get("id") != mapping.volume_id:
        return f"volume id mismatch: expected {mapping.volume_id!r}, got {spec.get('id')!r}"
    source = spec.get("source")
    if not isinstance(source, dict):
        return "volume spec is missing the directory source"
    if source.get("type") != "directory":
        return f"volume source type mismatch: expected 'directory', got {source.get('type')!r}"
    if source.get("storage_domain") != mapping.storage_domain:
        return (
            f"storage_domain mismatch: expected {mapping.storage_domain!r}, "
            f"got {source.get('storage_domain')!r}"
        )
    if source.get("path") != mapping.path:
        return f"path mismatch: expected {mapping.path!r}, got {source.get('path')!r}"
    if spec.get("access_mode") != mapping.access_mode:
        return (
            f"access_mode mismatch: expected {mapping.access_mode!r}, "
            f"got {spec.get('access_mode')!r}"
        )
    if spec.get("create_if_missing") is not mapping.create_if_missing:
        return (
            "create_if_missing mismatch: expected "
            f"{mapping.create_if_missing!r}, got {spec.get('create_if_missing')!r}"
        )
    returned_options = spec.get("create_options")
    if returned_options is None:
        returned_options = None
    expected_options = mapping.create_options
    if expected_options is None and returned_options is None:
        return ""
    if not isinstance(returned_options, dict):
        return (
            f"create_options mismatch: expected {expected_options!r}, "
            f"got {returned_options!r}"
        )
    if expected_options is None or returned_options != expected_options:
        return (
            f"create_options mismatch: expected {expected_options!r}, "
            f"got {returned_options!r}"
        )
    return ""


# ---------------------------------------------------------------- Provider


class AdxPodClient:
    """K8sPodClient 的 ADX Environment 实现（deploy_mode=adx）。"""

    def __init__(
        self,
        *,
        api_url: str,
        ingress_url: str,
        api_key: str,
        ingress_key: str,
        namespace: str = DEFAULT_NAMESPACE,
        name_prefix: str = DEFAULT_NAME_PREFIX,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        health_probe_timeout: float = DEFAULT_HEALTH_PROBE_TIMEOUT,
        volume_map: dict[str, AdxVolumeMapping] | None = None,
        env_sources_dir: str | None = None,
        empty_dir_cwd: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_url = _normalize_https_url("AGENT_RUNTIME_ADX_API_URL", api_url)
        self._ingress_url = _normalize_https_url(
            "AGENT_RUNTIME_ADX_INGRESS_URL", ingress_url
        )
        ingress_parts = urlsplit(self._ingress_url)
        self._ingress_host = ingress_parts.hostname or ""
        if ingress_parts.path:
            raise ValueError("AGENT_RUNTIME_ADX_INGRESS_URL must be an HTTPS origin without a path")
        if not self._ingress_host:
            raise ValueError("AGENT_RUNTIME_ADX_INGRESS_URL must include a host")
        for label, key in (("AGENT_RUNTIME_ADX_API_KEY", api_key),
                           ("AGENT_RUNTIME_ADX_INGRESS_KEY", ingress_key)):
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"{label} must be a non-empty string")
        self._api_key = api_key
        self._ingress_key = ingress_key
        self.namespace = _validate_token("AGENT_RUNTIME_ADX_NAMESPACE", namespace)
        self.default_namespace = self.namespace
        self._name_prefix = _validate_token(
            "AGENT_RUNTIME_ADX_NAME_PREFIX", name_prefix
        )
        self.request_timeout = _positive_float(
            "AGENT_RUNTIME_ADX_REQUEST_TIMEOUT", request_timeout
        )
        self.health_probe_timeout = _positive_float(
            "AGENT_RUNTIME_ADX_HEALTH_PROBE_TIMEOUT", health_probe_timeout
        )
        self._volume_map: dict[str, AdxVolumeMapping] = (
            dict(volume_map) if volume_map else {}
        )
        self.env_sources_dir = _validate_env_sources_dir(env_sources_dir)
        if empty_dir_cwd is not None and (
            not empty_dir_cwd.startswith("/") or _has_control(empty_dir_cwd)
            or any(part in ("", ".", "..") for part in empty_dir_cwd.split("/")[1:])
        ):
            raise ValueError("AGENT_RUNTIME_ADX_EMPTY_DIR_CWD requires a canonical non-root path")
        self.empty_dir_cwd = empty_dir_cwd
        self._transport = transport
        # 结果不明的创建请求身份（供外层/运维对账；绝不暴露可删 ID 给上层入池）
        self._uncertain_creates: dict[str, dict[str, Any]] = {}

    # -------------------------------------------------------------- 工厂

    @classmethod
    def from_env(cls, *, health_probe_timeout: float | None = None) -> "AdxPodClient":
        """从 AGENT_RUNTIME_ADX_* 环境变量装配；缺失/非法配置启动期 ValueError。"""
        def _required(name: str) -> str:
            raw = (os.getenv(name) or "").strip()
            if not raw:
                raise ValueError(f"{name} is required for adx deploy mode")
            return raw

        api_url = _required("AGENT_RUNTIME_ADX_API_URL")
        ingress_url = _required("AGENT_RUNTIME_ADX_INGRESS_URL")
        api_key = _required("AGENT_RUNTIME_ADX_API_KEY")
        ingress_key = _required("AGENT_RUNTIME_ADX_INGRESS_KEY")
        namespace = (
            (os.getenv("AGENT_RUNTIME_ADX_NAMESPACE") or "").strip()
            or DEFAULT_NAMESPACE
        )
        name_prefix = (
            (os.getenv("AGENT_RUNTIME_ADX_NAME_PREFIX") or "").strip()
            or DEFAULT_NAME_PREFIX
        )
        request_timeout = _positive_float(
            "AGENT_RUNTIME_ADX_REQUEST_TIMEOUT",
            (os.getenv("AGENT_RUNTIME_ADX_REQUEST_TIMEOUT") or "").strip()
            or DEFAULT_REQUEST_TIMEOUT,
        )
        if health_probe_timeout is None:
            raw_probe = (
                (os.getenv("AGENT_RUNTIME_ADX_HEALTH_PROBE_TIMEOUT") or "").strip()
                or (os.getenv("AGENT_RUNTIME_HEALTH_PROBE_TIMEOUT") or "").strip()
                or DEFAULT_HEALTH_PROBE_TIMEOUT
            )
            probe_timeout = _positive_float(
                "AGENT_RUNTIME_ADX_HEALTH_PROBE_TIMEOUT", raw_probe
            )
        else:
            probe_timeout = _positive_float(
                "AGENT_RUNTIME_ADX_HEALTH_PROBE_TIMEOUT", health_probe_timeout
            )
        volume_map = parse_volume_map(os.getenv("AGENT_RUNTIME_ADX_VOLUME_MAP"))
        env_sources_dir = (
            (os.getenv("AGENT_RUNTIME_ADX_ENV_SOURCES_DIR") or "").strip() or None
        )
        return cls(
            api_url=api_url,
            ingress_url=ingress_url,
            api_key=api_key,
            ingress_key=ingress_key,
            namespace=namespace,
            name_prefix=name_prefix,
            request_timeout=request_timeout,
            health_probe_timeout=probe_timeout,
            volume_map=volume_map,
            env_sources_dir=env_sources_dir,
            empty_dir_cwd=os.getenv("AGENT_RUNTIME_ADX_EMPTY_DIR_CWD") or None,
        )

    @property
    def uncertain_creates(self) -> dict[str, dict[str, Any]]:
        """结果不明的创建请求身份拷贝（按 request_id 索引，供对账/诊断）。"""
        return {key: dict(value) for key, value in self._uncertain_creates.items()}

    # -------------------------------------------------------------- 生命周期

    async def start(self) -> None:
        # 无后台连接池/守护任务；配置在构造期已完成校验。
        return None

    async def close(self) -> None:
        return None

    # -------------------------------------------------------------- HTTP 基元

    def _http_client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(float(timeout)),
            verify=True,
            trust_env=False,
            follow_redirects=False,
            transport=self._transport,
        )

    def _api_url_for(self, path: str) -> str:
        return f"{self._api_url}{API_BASE_PATH}{path}"

    def _ingress_url_for(self, env_id: str, port: int, path: str) -> str:
        suffix = path if path.startswith("/") else f"/{path}"
        return f"{self._ingress_url}/{quote(env_id, safe='')}/{int(port)}{suffix}"

    async def _ingress_get(
        self, env_id: str, port: int, path: str, *, timeout: float
    ) -> httpx.Response:
        url = self._ingress_url_for(env_id, port, path)
        headers = {"X-Auth": self._ingress_key, "Accept": "*/*"}
        async with self._http_client(timeout) as client:
            return await client.get(url, headers=headers)

    def _record_uncertain(
        self,
        *,
        name: str,
        request_id: str,
        expected_environment_id: str,
        reason: str,
        returned_environment_id: str = "",
    ) -> None:
        record = {
            "name": name,
            "namespace": self.namespace,
            "request_id": request_id,
            "expected_environment_id": expected_environment_id,
            "returned_environment_id": returned_environment_id,
            "reason": reason[:300],
            "recorded_at": time.time(),
        }
        self._uncertain_creates[request_id] = record
        while len(self._uncertain_creates) > _UNCERTAIN_CREATES_MAX:
            oldest = next(iter(self._uncertain_creates))
            self._uncertain_creates.pop(oldest, None)
        logger.warning(
            "adx create result uncertain (recorded for reconciliation): "
            "name=%s namespace=%s request_id=%s expected_env=%s returned_env=%s reason=%s",
            name,
            self.namespace,
            request_id,
            expected_environment_id,
            returned_environment_id or "-",
            reason[:300],
        )

    # -------------------------------------------------------------- deploy

    def _resolve_env_from(self, refs: tuple[_EnvFromRef, ...]) -> dict[str, str]:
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
        root = self.env_sources_dir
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

    def _resolve_deploy_env(self, plan: _DeployPlan) -> dict[str, str]:
        """Only the final, explicitly configured Secret may supply the RPC verifier."""
        if not plan.verifier_secret:
            return {**self._resolve_env_from(plan.env_from), **plan.env}
        # with_agent_rpc_secret appends the dedicated, unprefixed Secret last.
        expected = _EnvFromRef("secret", plan.verifier_secret, None, False)
        if not plan.env_from or plan.env_from[-1] != expected:
            raise DeployFailed("adx deploy: required RPC verifier source missing")
        other = self._resolve_env_from(plan.env_from[:-1])
        verifier = self._resolve_env_from(plan.env_from[-1:])
        digest = verifier.get(_RPC_DIGEST_ENV, "")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise DeployFailed("adx deploy: invalid or missing RPC verifier digest")
        if _RPC_DIGEST_ENV in plan.env or _RPC_DIGEST_ENV in other:
            raise DeployFailed("adx deploy: conflicting RPC verifier source")
        return {**other, **verifier, **plan.env}

    async def deploy(self, pod_spec: dict[str, Any]) -> PodDeployInfo:
        plan = _translate_pod_spec(pod_spec)
        # cwd creates directories but does not hide existing image contents.
        if plan.ephemeral_cwd and plan.ephemeral_cwd != self.empty_dir_cwd:
            raise DeployFailed("adx emptyDir requires matching AGENT_RUNTIME_ADX_EMPTY_DIR_CWD")
        # 挂载映射缺失在任何网络调用前拒绝（不创建任何远端资源）
        for pvc in plan.pvc_mounts:
            if pvc.claim_name not in self._volume_map:
                raise DeployFailed(
                    f"adx deploy: pvc_mounts claim {pvc.claim_name!r} has no "
                    "AGENT_RUNTIME_ADX_VOLUME_MAP entry; refusing to guess a directory"
                )
        # env_from 从可信本地目录解析（值不落模板/日志）；显式 env 覆盖 envFrom
        env_values = self._resolve_deploy_env(plan)
        if _AGENT_RPC_BEARER_ENV in env_values:
            raise DeployFailed(
                "adx deploy: env var JIUWENSWARM_AGENT_RPC_TOKEN (Gateway bearer "
                "token) must not be passed to AgentServer; AgentServer accepts only "
                "the SHA-256 verifier digest"
            )

        started = time.monotonic()
        reserve = min(REGISTER_RESERVE_SECONDS, plan.ready_timeout * 0.2)
        budget = plan.ready_timeout - reserve
        deadline = started + budget

        try:
            async with asyncio.timeout(budget):
                mounts = await self._ensure_volumes(plan.pvc_mounts, deadline)
        except TimeoutError as exc:
            raise DeployFailed("adx deploy: volume ensure exceeded deployment budget") from exc

        name = self._new_environment_name()
        request_id = f"create-{uuid.uuid4()}"
        expected_id = f"{self.namespace}-{name}"
        remaining = deadline - time.monotonic()
        if remaining <= _CREATE_MIN_ATTEMPTS_BUDGET:
            raise DeployFailed(
                f"adx deploy: no time budget left after volume ensure: name={name} "
                f"request_id={request_id} budget={budget:.1f}s"
            )
        # ADX create 超时契约（resolve_create_timeout）：(create, schedule, init)
        # 需满足 create >= schedule + 30，且实际总预算 >= schedule + init + 30。
        # 常规预算下取 create=remaining-2、schedule=30、init=create-60，使服务端
        # 在客户端 HTTP 超时前给出明确结果；预算不足 65s 时用最小合法组合
        # （create=31/schedule=0/init=0，服务端实际 61s），客户端先超时则按结果
        # 不明记录身份待对账。
        if int(remaining) >= 65:
            create_timeout_s = int(remaining) - 2
            schedule_timeout_s = 30
            init_timeout_s = create_timeout_s - 60
        else:
            create_timeout_s = 31
            schedule_timeout_s = 0
            init_timeout_s = 0
        body = self._build_environment_body(
            plan,
            name=name,
            mounts=mounts,
            env=env_values,
            create_timeout_seconds=create_timeout_s,
            schedule_timeout_seconds=schedule_timeout_s,
            init_timeout_seconds=init_timeout_s,
        )
        logger.info(
            "adx create environment: name=%s namespace=%s request_id=%s image=%s "
            "ports=%s mounts=%d create_timeout_s=%d budget_s=%.1f",
            name,
            self.namespace,
            request_id,
            plan.image,
            plan.ports,
            len(mounts),
            create_timeout_s,
            budget,
        )
        result = await self._create_with_retry(
            name=name,
            expected_id=expected_id,
            request_id=request_id,
            body=body,
            deadline=deadline,
        )
        env_id = result["environmentId"]
        pod_sse_url = (
            f"{self._ingress_url}/{quote(env_id, safe='')}/"
            f"{plan.sse_port}{plan.sse_path}"
        )
        # 归属已确认：此后失败/取消才允许把补偿 ID 交给上层兜底删除
        try:
            await self._wait_ingress_ready(env_id, plan, deadline)
        except BaseException as exc:  # noqa: BLE001 - 含取消路径
            _attach_owner(exc, env_id, self.namespace)
            raise
        logger.info(
            "adx environment ready: env=%s name=%s request_id=%s url=%s elapsed_s=%.1f",
            env_id,
            name,
            request_id,
            pod_sse_url,
            time.monotonic() - started,
        )
        return PodDeployInfo(
            pod_id=env_id,
            namespace=self.namespace,
            pod_ip=self._ingress_host,
            published_port=plan.sse_port,
            pod_sse_url=pod_sse_url,
            newly_created=True,
        )

    def _new_environment_name(self) -> str:
        return f"{self._name_prefix}-{uuid.uuid4().hex[:12]}"

    def _build_environment_body(
        self,
        plan: _DeployPlan,
        *,
        name: str,
        mounts: list[dict[str, Any]],
        env: dict[str, str],
        create_timeout_seconds: int,
        schedule_timeout_seconds: int,
        init_timeout_seconds: int,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "name": name,
            "namespace": self.namespace,
            "image": plan.image,
            "ports": list(plan.ports),
            "createTimeoutSeconds": int(create_timeout_seconds),
            "scheduleTimeoutSeconds": int(schedule_timeout_seconds),
            "initCallTimeoutSeconds": int(init_timeout_seconds),
            "readinessProbe": dict(plan.readiness_probe),
        }
        if env:
            body["env"] = dict(env)
        if plan.ephemeral_cwd:
            # emptyDir 映射：Execd 在 runtime Ready 前创建目录及缺失父目录
            body["cwd"] = plan.ephemeral_cwd
        if plan.labels:
            body["labels"] = dict(plan.labels)
        if plan.resources:
            body.update(plan.resources)
        if plan.process is not None:
            body["process"] = plan.process
        elif plan.inherit_entrypoint:
            body["inheritEntrypoint"] = True
        if mounts:
            body["mounts"] = mounts
        return body

    async def _create_with_retry(
        self,
        *,
        name: str,
        expected_id: str,
        request_id: str,
        body: dict[str, Any],
        deadline: float,
    ) -> dict[str, Any]:
        url = self._api_url_for("/environments")
        headers = {
            "X-Auth": self._api_key,
            "X-Request-Id": request_id,
            "Accept": "application/json",
        }
        attempts = 0
        last_error = ""
        while attempts < 2:
            remaining = deadline - time.monotonic()
            if remaining <= _CREATE_MIN_ATTEMPTS_BUDGET:
                break
            attempts += 1
            try:
                async with self._http_client(remaining) as client:
                    resp = await client.post(url, headers=headers, json=body)
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "adx create transport error: name=%s request_id=%s attempt=%d error=%s",
                    name, request_id, attempts, last_error,
                )
                continue
            except asyncio.CancelledError:
                self._record_uncertain(
                    name=name,
                    request_id=request_id,
                    expected_environment_id=expected_id,
                    reason="cancelled while create request in flight",
                )
                raise
            if resp.status_code >= 400:
                detail = _parse_error_detail(resp)
                last_error = _format_error(detail)
                logger.warning(
                    "adx create error response: name=%s request_id=%s attempt=%d %s",
                    name, request_id, attempts, last_error,
                )
                if self._create_error_retryable(detail):
                    continue
                raise DeployFailed(
                    f"adx create environment failed: name={name} "
                    f"request_id={request_id} {last_error}"
                )
            try:
                result = _decode_envelope(resp, what="create environment")
            except DeployFailed as exc:
                last_error = str(exc)
                logger.warning(
                    "adx create malformed success response: name=%s request_id=%s attempt=%d error=%s",
                    name, request_id, attempts, last_error,
                )
                continue
            problem = self._check_create_result(
                result, expected_id=expected_id, request_id=request_id
            )
            if problem:
                returned_id = (
                    str(result.get("environmentId") or "")
                    if isinstance(result, dict)
                    else ""
                )
                self._record_uncertain(
                    name=name,
                    request_id=request_id,
                    expected_environment_id=expected_id,
                    returned_environment_id=returned_id,
                    reason=problem,
                )
                raise DeployFailed(
                    f"adx create environment not owned by this deploy: name={name} "
                    f"request_id={request_id} {problem}"
                )
            return result

        reason = last_error or "create result unknown"
        self._record_uncertain(
            name=name,
            request_id=request_id,
            expected_environment_id=expected_id,
            reason=reason,
        )
        raise DeployFailed(
            f"adx create environment outcome unknown (recorded for reconciliation): "
            f"name={name} request_id={request_id} attempts={attempts} detail={reason}"
        )

    @staticmethod
    def _create_error_retryable(detail: dict[str, Any]) -> bool:
        """按 ADX 错误契约判断创建失败是否可用相同身份重试一次。

        - ``retry=never`` 或 ``outcome=terminal``：明确终态/未开始，不重试。
        - 结构化错误带 ``same_operation``/``after_backoff`` 或 ``outcome=unknown``：
          允许用原请求身份与相同请求体重放。
        - 缺少结构化错误（如代理返回的 5xx/408/429）：保守按结果不明重放一次；
          4xx 客户端/配置错误直接失败。
        """
        retry_ = str(detail.get("retry") or "")
        outcome = str(detail.get("outcome") or "")
        if retry_ == "never" or outcome == "terminal":
            return False
        if retry_ in ("same_operation", "after_backoff"):
            return True
        if outcome == "unknown":
            return True
        status = int(detail.get("status") or 0)
        if status in (408, 429) or status >= 500:
            return True
        if status >= 400:
            return False
        return True

    @staticmethod
    def _check_create_result(
        result: Any, *, expected_id: str, request_id: str
    ) -> str:
        """归属校验：全部满足才返回空串；否则返回拒绝原因（不暴露可删 ID）。"""
        if not isinstance(result, dict):
            return "create result is not a JSON object"
        newly_created = result.get("newlyCreated")
        if newly_created is not True:
            return (
                "newlyCreated is not boolean true "
                f"({newly_created!r}); refusing to adopt a reused or unknown-ownership environment"
            )
        env_id = result.get("environmentId")
        if not isinstance(env_id, str) or env_id != expected_id:
            return (
                f"environmentId mismatch: expected {expected_id!r}, got {env_id!r}"
            )
        returned_request = result.get("requestId")
        if not isinstance(returned_request, str) or returned_request != request_id:
            return (
                f"creation requestId mismatch: expected {request_id!r}, "
                f"got {returned_request!r}"
            )
        status = result.get("status")
        if status != "running":
            return f"create result status is not running ({status!r})"
        return ""

    async def _ensure_volumes(
        self, pvc_mounts: tuple[_PvcMount, ...], deadline: float,
    ) -> list[dict[str, Any]]:
        """确保被引用目录卷定义存在且一致，返回带卷 UID 的挂载引用列表。"""
        ensured: dict[str, str] = {}
        mounts: list[dict[str, Any]] = []
        for pvc in pvc_mounts:
            mapping = self._volume_map[pvc.claim_name]
            uid = ensured.get(mapping.volume_id)
            if uid is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                uid = await self._ensure_volume(mapping, min(self.request_timeout, remaining))
                ensured[mapping.volume_id] = uid
            mounts.append({
                "type": "bind",
                "target": pvc.mount_path,
                "options": ["ro"] if pvc.read_only else ["rw"],
                "volume_id": mapping.volume_id,
                "volume_uid": uid,
            })
        return mounts

    async def _ensure_volume(self, mapping: AdxVolumeMapping, timeout: float) -> str:
        url = self._api_url_for("/volumes")
        headers = {"X-Auth": self._api_key, "Accept": "application/json"}
        try:
            async with self._http_client(timeout) as client:
                resp = await client.post(url, headers=headers, json=mapping.ensure_body())
        except httpx.HTTPError as exc:
            raise DeployFailed(
                f"adx ensure volume failed: volume_id={mapping.volume_id} "
                f"error={type(exc).__name__}: {exc}"
            ) from exc
        if resp.status_code >= 400:
            detail = _parse_error_detail(resp)
            raise DeployFailed(
                f"adx ensure volume failed: volume_id={mapping.volume_id} "
                f"{_format_error(detail)}"
            )
        try:
            info = _decode_envelope(resp, what="ensure volume")
        except DeployFailed as exc:
            raise DeployFailed(
                f"adx ensure volume failed: volume_id={mapping.volume_id} {exc}"
            ) from exc
        if not isinstance(info, dict):
            raise DeployFailed(
                f"adx ensure volume: malformed response for volume_id={mapping.volume_id}"
            )
        uid = info.get("uid")
        if (
            not isinstance(uid, str)
            or not uid.strip()
            or len(uid.encode("utf-8")) > 256
            or _has_control(uid)
        ):
            raise DeployFailed(
                f"adx ensure volume: invalid uid for volume_id={mapping.volume_id}"
            )
        conflict = _volume_spec_conflict(mapping, info.get("spec"))
        if conflict:
            raise DeployFailed(
                f"adx ensure volume conflict: volume_id={mapping.volume_id} {conflict}"
            )
        return uid

    @staticmethod
    def _healthy(response: httpx.Response) -> bool:
        if response.status_code >= 400:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        return isinstance(payload, dict) and bool(payload.get("ok"))

    async def _wait_ingress_ready(
        self, env_id: str, plan: _DeployPlan, deadline: float
    ) -> None:
        """创建成功后经可信入口确认应用健康（与创建/重试共享 ready_timeout 预算）。"""
        last = "no attempt"
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeployFailed(
                    f"adx environment not reachable through ingress within deploy "
                    f"budget: env={env_id} port={plan.sse_port} "
                    f"path={plan.health_path} last={last}"
                )
            timeout = min(self.health_probe_timeout, remaining)
            try:
                resp = await self._ingress_get(
                    env_id, plan.sse_port, plan.health_path, timeout=timeout
                )
                last = f"http {resp.status_code}"
                if self._healthy(resp):
                    return
            except httpx.HTTPError as exc:
                last = f"{type(exc).__name__}: {exc}"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                continue
            await asyncio.sleep(min(plan.poll_interval, remaining))

    # -------------------------------------------------------------- delete

    async def delete(self, pod_id: str, namespace: str) -> str:
        """Only acknowledge confirmed deletion or absence. Never delete volumes."""
        if not isinstance(pod_id, str) or not pod_id:
            raise DeployFailed("adx delete: missing environment ID")
        if namespace and namespace != self.namespace:
            raise DeployFailed("adx delete: namespace mismatch")
        url = self._api_url_for(f"/environments/{quote(pod_id, safe='')}")
        request_id = f"delete-{uuid.uuid4()}"
        headers = {
            "X-Auth": self._api_key,
            "X-Request-Id": request_id,
            "Accept": "application/json",
        }
        try:
            async with self._http_client(self.request_timeout) as client:
                resp = await client.delete(url, headers=headers)
        except httpx.HTTPError as exc:
            raise DeployFailed(
                f"adx delete environment failed: env={pod_id} "
                f"request_id={request_id} error={type(exc).__name__}: {exc}"
            ) from exc
        if resp.status_code != 200:
            detail = _parse_error_detail(resp)
            if _confirmed_not_found(detail) and detail["environmentId"] == pod_id:
                return pod_id
            raise DeployFailed(
                f"adx delete environment failed: env={pod_id} "
                f"request_id={request_id} {_format_error(detail)}"
            )
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        # DELETE without termination options returns a 200 envelope with null data.
        result = payload if isinstance(payload, dict) else {}
        code = result.get("code")
        valid_code = type(code) is int and code == 200
        if not valid_code or result.get("data", False) is not None or "error" in result:
            raise DeployFailed(
                f"adx delete environment failed: env={pod_id} request_id={request_id} "
                f"envelope_code={code if type(code) is int else 'invalid'}"
            )
        logger.info("adx delete environment ok: env=%s request_id=%s", pod_id, request_id)
        return pod_id

    # -------------------------------------------------------------- 查询

    async def _get_instance_view(self, pod_id: str) -> dict[str, Any] | None:
        """精确查询单个 Environment 视图。

        仅结构化确认的 404 NOT_FOUND 返回 ``None``；其余异常/未确认 404/畸形响应
        全部抛 DeployFailed，避免上层把控制面故障当成实例消失而误 purge。
        """
        url = f"{self._api_url}/api/instances"
        params = {"instance_id": pod_id}
        headers = {"X-Auth": self._api_key, "Accept": "application/json"}
        try:
            async with self._http_client(self.request_timeout) as client:
                resp = await client.get(url, headers=headers, params=params)
        except httpx.HTTPError as exc:
            raise DeployFailed(
                f"adx get instance failed: env={pod_id} "
                f"error={type(exc).__name__}: {exc}"
            ) from exc
        if resp.status_code == 404:
            detail = _parse_error_detail(resp)
            if _confirmed_not_found(detail):
                return None
            raise DeployFailed(
                f"adx get instance unconfirmed 404: env={pod_id} {_format_error(detail)}"
            )
        if resp.status_code >= 400:
            detail = _parse_error_detail(resp)
            raise DeployFailed(
                f"adx get instance failed: env={pod_id} {_format_error(detail)}"
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise DeployFailed(
                f"adx get instance: non-JSON response env={pod_id}"
            ) from exc
        if not isinstance(payload, list):
            raise DeployFailed(
                f"adx get instance: expected an array response env={pod_id}"
            )
        if not payload:
            raise DeployFailed(
                f"adx get instance: exact query returned an empty array env={pod_id}"
            )
        for item in payload:
            if isinstance(item, dict) and item.get("id") == pod_id:
                return item
        raise DeployFailed(
            f"adx get instance: exact query returned no matching instance env={pod_id}"
        )

    def _pod_info_from_view(self, pod_id: str, view: dict[str, Any]) -> PodInfo:
        status = view.get("status")
        if not isinstance(status, str) or not status:
            raise DeployFailed(
                f"adx get instance: view missing status env={pod_id}"
            )
        phase_map: dict[str, tuple[str, bool]] = {
            "running": ("Running", True),
            "pending": ("Pending", False),
            "starting": ("Pending", False),
            "resuming": ("Pending", False),
            "pausing": ("Pausing", False),
            "paused": ("Paused", False),
            "failed": ("Failed", False),
            "deleting": ("Terminating", False),
            "deleted": ("Terminating", False),
        }
        mapped = phase_map.get(status)
        if mapped is None:
            raise DeployFailed(
                f"adx get instance: unknown environment status env={pod_id} status={status!r}"
            )
        phase, ready = mapped
        reason = ""
        failure = view.get("failure")
        if isinstance(failure, dict):
            # PodInfo.reason 会进入巡检日志，只保留 ADX RuntimeFailureReason 枚举。
            reason = failure.get("reason")
            if reason not in (
                "OomKilled", "Exited", "RuntimeStopped", "Missing", "ProbeFailed",
                "DeadlineExceeded", "WorkspaceQuotaExceeded",
            ):
                reason = "Failure"
        elif status != "running":
            reason = status
        return PodInfo(
            pod_id=pod_id,
            namespace=self.namespace,
            phase=phase,
            ready=ready,
            pod_ip=self._ingress_host,
            labels=None,
            reason=reason,
        )

    async def get_pod(self, pod_id: str, namespace: str) -> PodInfo | None:
        if not isinstance(pod_id, str) or not pod_id:
            raise DeployFailed("adx get_pod: environment id is required")
        if namespace and namespace != self.namespace:
            logger.warning(
                "adx get_pod skipped (namespace mismatch): env=%s namespace=%s "
                "provider_namespace=%s",
                pod_id, namespace, self.namespace,
            )
            return None
        view = await self._get_instance_view(pod_id)
        if view is None:
            return None
        return self._pod_info_from_view(pod_id, view)

    async def list_pods(self, namespace: str, label_selector: str) -> list[PodInfo]:
        raise DeployFailed(
            "adx deploy mode does not support list_pods / bulk cleanup: ADX instance "
            "views do not expose labels, so environment ownership cannot be verified "
            "by label selector; rely on resource-pool reclaim/delete instead"
        )

    # -------------------------------------------------------------- 探活

    async def probe_health(
        self,
        pod_ip: str,
        sse_port: int,
        health_path: str = "/health",
        *,
        timeout: float = DEFAULT_HEALTH_PROBE_TIMEOUT,
    ) -> bool:
        raise DeployFailed(
            "adx deploy mode cannot probe health without environment identity; "
            "use probe_pod_health"
        )

    async def probe_pod_health(
        self,
        *,
        pod_id: str,
        namespace: str,
        pod_ip: str,
        sse_port: int,
        health_path: str = "/health",
        timeout: float | None = None,
    ) -> bool:
        """两段式探活：先查管理面状态（暂停/未运行直接跳过），再经入口探测。

        - 已暂停或未运行（pending/starting/resuming/pausing）：返回 True（跳过主动
          探活，避免唤醒暂停实例，也不累计健康失败）。
        - 管理面查询失败/未确认 404/未知状态：抛异常（sweeper 只计 failed、下拍重试）。
        - 运行中经 Ingress 探测：HTTP < 400 且 JSON ok 为真 → True；入口级/来源不明状态码（400/401/403/404/
          409/426/429/502/503/504）与网络异常 → 抛异常（不累计健康失败）；其余非
          200（如 500/501/505）→ False（确认应用返回不健康，累计 health_fails）。
        """
        effective_timeout = (
            self.health_probe_timeout if timeout is None else _positive_float("timeout", timeout)
        )
        if namespace and namespace != self.namespace:
            raise DeployFailed(
                f"adx probe namespace mismatch: env={pod_id} namespace={namespace} "
                f"provider_namespace={self.namespace}"
            )
        view = await self._get_instance_view(pod_id)
        if view is None:
            # 确认实例不存在：交由 sweeper 的 get_pod 流程回收 Redis 条目，不计健康失败
            raise DeployFailed(
                f"adx probe: environment confirmed absent: env={pod_id}"
            )
        status = str(view.get("status") or "")
        if status != "running":
            if status in ("paused", "pausing", "pending", "starting", "resuming"):
                logger.debug(
                    "adx probe skipped for non-running environment: env=%s status=%s",
                    pod_id, status,
                )
                return True
            raise DeployFailed(
                f"adx probe: environment not running: env={pod_id} status={status!r}"
            )
        health_path = adx_health_path(health_path)
        try:
            resp = await self._ingress_get(
                pod_id, sse_port, health_path, timeout=effective_timeout
            )
        except httpx.HTTPError as exc:
            raise DeployFailed(
                f"adx probe transport error: env={pod_id} "
                f"error={type(exc).__name__}: {exc}"
            ) from exc
        status_code = resp.status_code
        if self._healthy(resp):
            return True
        if status_code in INGRESS_ERROR_STATUSES:
            # 入口自身可生成的状态码或 404 歧义（入口 404 不证明应用返回）：保守重试
            raise DeployFailed(
                f"adx probe ambiguous ingress/entry response {status_code}: env={pod_id}"
            )
        logger.info(
            "adx probe app unhealthy: env=%s status=%s path=%s",
            pod_id, status_code, health_path,
        )
        return False
