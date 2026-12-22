# coding: utf-8
"""三段式模板契约:模板级字段校验 + 容器/卷水合(Manager/Runtime 共用)。

Runtime 的 ``config_sync`` 与 Manager 的保存前预检都走这里,避免两套规则
(issue #203:Manager 允许保存的配置被 Runtime 整包 400)。

本模块只做「校验 + 水合」,不构造 Runtime 的 ``Template`` 业务对象——缺省
字段由调用方构造 ``Template`` 时按 dataclass 默认值补齐(与历史行为一致)。
"""

from __future__ import annotations

import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .container_spec import (
    build_canonical,
    canonical_volumes,
    mounted_volume_names,
)
from .containers import MAIN_ROLE, SIDECAR_ROLE, validate_pod_containers
from .errors import fail

# 模板级字段(留在模板表;容器级由容器表水合为统一 canonical,见
# container_spec.build_canonical)。三段式契约的 template dict 只认这些键 +
# main_container_id/sidecar_container_ids/init_sidecar_container_ids/volumes;
# 与 legacy 内联容器键并存 = mixed 形态 → 400。
TEMPLATE_LEVEL_FIELDS: tuple[str, ...] = (
    "template_id", "template_name", "description", "data",
    "namespace", "node_name", "fs_group", "pod_name", "sse_path",
    "ready_timeout", "ready_poll_interval", "kubeconfig",
    "scope_concurrency", "pod_concurrency", "session_ttl", "pod_ttl",
    "min_idle_pods",
    # Pod 自定义 labels（A 类；变更进 deploy_ver，触发优雅日落）
    "pod_labels",
    # 定期重建（B 类；变更不日落，到点由 Runtime 调度器按模板过滤日落）
    "periodic_refresh_enabled",
    "periodic_refresh_times",
    "periodic_refresh_timezone",
)

DEFAULT_PERIODIC_REFRESH_TIMEZONE = "Asia/Shanghai"
_HHMM_RE = re.compile(r"^(\d{1,2}):([0-5]\d)$")

# K8s label name / value（无前缀段）：≤63，字母数字起止，中间可 - _ .
_LABEL_NAME_RE = re.compile(
    r"^[A-Za-z0-9]([-A-Za-z0-9_.]*[A-Za-z0-9])?$")
# K8s label key 可选前缀：DNS-1123 subdomain（小写），≤253
_DNS1123_LABEL_RE = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
_RESERVED_POD_LABEL_KEYS = frozenset({"jiuwenswarm-component", "app"})
_FORBIDDEN_LABEL_PREFIXES = frozenset({"kubernetes.io", "k8s.io"})

# 模板级中按整数解析的字段(DB 列为整型,wire 允许数字字符串)
TEMPLATE_INT_FIELDS = frozenset({
    "ready_timeout", "ready_poll_interval", "min_idle_pods", "pod_concurrency",
    "pod_ttl", "scope_concurrency", "session_ttl",
    "fs_group",
})

# legacy 内联容器键(2026-08 拆表前平铺在模板上的字段;三段式 wire 独占后
# 只作为 mixed-400 检测的黑名单存在——出现在 template dict 即拒绝)
LEGACY_INLINE_CONTAINER_KEYS = frozenset({
    "agent_image", "run_as_user", "run_as_group", "container_name",
    "container_port", "port_name", "sse_port", "health_path", "agent_env",
    "agent_env_from", "image_pull_policy", "readiness_initial_delay",
    "readiness_period", "nfs_server", "nfs_path", "nfs_mount_path",
    "agent_cpu_request", "agent_memory_request", "agent_cpu_limit",
    "agent_memory_limit", "sidecars", "agent_host_path_mounts",
    "agent_configmap_mounts", "agent_pvc_mounts", "agent_nfs_mounts",
    "command", "args",
})

# 模板级 wire 键别名:K8s 派生字段用 K8s 拼写(nodeName);snake 双形态拒绝
# (防静默二义——两个拼写同时给不同值无法仲裁,fail-fast)
TEMPLATE_WIRE_ALIASES = {"node_name": "nodeName",
                         "fs_group": "fsGroup"}

# 策略字段下界(0/负值 = 拒绝服务配置:pod_concurrency=0 会置满 max_pods 个
# 必然用不上的 Pod 后永久 scope_full)
_POLICY_MINIMUMS = {
    "scope_concurrency": 1,
    "pod_concurrency": 1,
    "session_ttl": 1,
    "pod_ttl": 1,
    "min_idle_pods": 0,
    "ready_timeout": 1,
}

# 节点名按宽松 hostname 形态(字母/数字/'-'/'.';K8s 节点名 = DNS subdomain,
# 云厂商 FQDN 形态带 '.',不宜收紧到 DNS label)
_NODE_NAME_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")


def hydrate_containers(
        main_spec: dict[str, Any],
        sidecar_specs: list[dict[str, Any]],
        volumes: dict[str, dict[str, Any]],
        where: str,
        *,
        init_sidecar_specs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """容器内部规范形 + 模板 volumes → ``{main_container, sidecars,
    init_sidecars}``(canonical)。

    读路径(行水合)与写路径(载荷解析)共用的唯一水合出口:build_canonical
    ×N → validate_pod_containers(≤8/重名/撞端口/挂载冲突)。

    ``init_sidecar_specs``:init 形态 sidecar(先于业务容器启动),必须是
    ``sidecar_specs`` 的子集(init 是装配标记,不是新引用;子集关系由
    template_split_kwargs/_parse_payload 保证)——同一容器以 init 形态装配时
    **从普通 sidecars 拆出**(渲染进 initContainers 而非 containers),否则
    同名容器会渲染两次。拆分后的 两组合并成一个列表统一校验(init 与普通
    sidecar 同 Pod 共网络命名空间),再按归属拆回:canonical init 列表
    **保序**(下发顺序 = k8s initContainers 启动顺序,链式依赖语义),
    普通 sidecars 仍按 name 升序(指纹对列表序稳定)。init_sidecar_specs
    缺省 None 时返回 init_sidecars=None(与旧调用方零兼容负担)。

    拆分以容器 name 为键,故 sidecar 段内 name 必须唯一(重名 → 400,避免
    同名未标记项被静默剔除);init 成员的 ``restart_policy`` 仅允许 None/
    ``Always``(k8s 对 initContainers 的唯一合法值)。
    """
    init_specs = list(init_sidecar_specs or [])
    for role_name, candidate in (("main_container", main_spec),
                                 *(("init_sidecars", spec) for spec in init_specs)):
        secctx = (candidate.get("security_context")
                  if isinstance(candidate, dict) else None)
        if isinstance(secctx, dict) and (
                secctx.get("selinux_type")
                or secctx.get("seccomp_localhost_profile")):
            fail(
                f"{where}.{role_name} cannot carry Lite security fields "
                "(only a normal jiuwenbox sidecar is supported)")
    main = build_canonical(main_spec, volumes, where, role=MAIN_ROLE)
    init_names = {
        spec["name"] for spec in init_specs
        if isinstance(spec, dict) and isinstance(spec.get("name"), str)
    }
    # init 按 name 从普通 sidecars 拆出(同一容器只渲染一次)。name 是拆分
    # 依据而非容器唯一键(容器表只约束 container_id):先校验 sidecar name
    # 全局唯一,否则同名但未标记 init 的 sidecar 会被一并剔除(静默丢失且
    # 绕过 validate_pod_containers 的重名 400)。
    sidecar_names = [
        spec["name"] for spec in sidecar_specs
        if isinstance(spec, dict) and isinstance(spec.get("name"), str)
    ]
    dup = sorted({name for name in sidecar_names if sidecar_names.count(name) > 1})
    if dup:
        raise fail(f"{where}.sidecars duplicate container names: {dup}")
    unbound = sorted(init_names - set(sidecar_names))
    if unbound:
        raise fail(
            f"{where}.init_sidecars names not present in sidecars: {unbound}")
    # k8s 契约:per-container restartPolicy 仅 initContainers 可设,且唯一
    # 合法值是 Always(OnFailure/Never 会被 apiserver 拒,必须在这一层拦)。
    for spec in init_specs:
        if not isinstance(spec, dict):
            continue
        policy = spec.get("restart_policy")
        if policy is not None and policy != "Always":
            raise fail(
                f"{where}.init_sidecars restart_policy must be null or "
                f"'Always' for init containers, got {policy!r}")
    normal_specs = [spec for spec in sidecar_specs
                    if not isinstance(spec, dict) or spec.get("name") not in init_names]
    sidecars = [build_canonical(spec, volumes, where, role=SIDECAR_ROLE)
                for spec in normal_specs]
    init_sidecars = [build_canonical(spec, volumes, where, role=SIDECAR_ROLE)
                     for spec in init_specs]
    main, merged = validate_pod_containers(
        main, [*sidecars, *init_sidecars], where)
    by_name = {sc["name"]: sc for sc in (merged or [])}
    init_names_ordered = [sc["name"] for sc in init_sidecars]
    sidecars = [sc for sc in (merged or [])
                if sc["name"] not in set(init_names_ordered)]
    init_sidecars = [by_name[name]
                     for name in init_names_ordered if name in by_name]
    return {
        "main_container": main,
        "sidecars": sidecars or None,
        "init_sidecars": init_sidecars or None,
    }


def _validate_policy_fields(template_id: str, kwargs: dict[str, Any]) -> None:
    problems: list[str] = []
    for field, minimum in _POLICY_MINIMUMS.items():
        value = kwargs.get(field)
        if isinstance(value, int) and value < minimum:
            problems.append(f"{field}={value} < {minimum}")
    if problems:
        fail(
            f"template {template_id!r} policy fields invalid: {'; '.join(problems)}"
        )


def _valid_node_name(value: Any) -> bool:
    """节点名:宽松 hostname(字母/数字/'-'/'.',≤253 字符)。"""
    if not isinstance(value, str) or len(value) > 253:
        return False
    return bool(_NODE_NAME_RE.fullmatch(value))


def _validate_pod_placing_fields(template_id: str, kwargs: dict[str, Any]) -> None:
    """节点绑定字段(node_name)校验(run_as 已随容器 canonical 校验)。

    坏节点名要到 K8s API 侧才失败(Pod 永久 Pending 挂满 ready_timeout,
    错误对下发方不可见)——提前到 config_sync 锁外,确定性 400。
    """
    for field in ("fs_group",):
        value = kwargs.get(field)
        if isinstance(value, int) and value < 0:
            fail(
                f"template {template_id!r} {field}={value} must be >= 0")
    node_name = kwargs.get("node_name")
    if node_name is not None and not _valid_node_name(node_name):
        fail(
            f"template {template_id!r} node_name={node_name!r} must be a "
            "hostname (letters/digits/'-'/'.', no spaces), <=253 chars")


def _resolve_iana_timezone(name: str) -> None:
    """IANA / UTC 可解析性检查；禁止 local（容器本地时区不可控）。"""
    text = (name or "").strip()
    if not text or text.lower() == "local":
        fail(
            "periodic_refresh_timezone must be an IANA name or UTC "
            f"(got {name!r}); 'local' is not allowed"
        )
    if text.upper() == "UTC":
        return
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        fail(
            f"periodic_refresh_timezone {name!r} cannot be resolved; "
            "install tzdata or use a valid IANA name / UTC"
        )


def normalize_periodic_refresh_fields(
        template_id: str, kwargs: dict[str, Any]) -> None:
    """就地规范化并校验定期重建三字段（Manager / Runtime 共用）。

    - 字段均未出现：不写入（由 Template dataclass 默认值补齐）。
    - enabled=false：times 允许空；timezone 缺省填 Asia/Shanghai；非法 timezone 仍拒。
    - enabled=true：至少 1 个 HH:MM；timezone 必须可解析。
    """
    if (
        "periodic_refresh_enabled" not in kwargs
        and "periodic_refresh_times" not in kwargs
        and "periodic_refresh_timezone" not in kwargs
    ):
        return

    raw_enabled = kwargs.get("periodic_refresh_enabled", False)
    if isinstance(raw_enabled, bool):
        enabled = raw_enabled
    elif raw_enabled in (0, 1, "0", "1", "true", "false", "True", "False"):
        enabled = str(raw_enabled).lower() in ("1", "true")
    else:
        fail(
            f"template {template_id!r} periodic_refresh_enabled must be bool, "
            f"got {raw_enabled!r}"
        )
    kwargs["periodic_refresh_enabled"] = enabled

    raw_times = kwargs.get("periodic_refresh_times", [])
    if raw_times is None:
        raw_times = []
    if isinstance(raw_times, str):
        # 兼容误传逗号串；权威形态仍是 JSON 数组
        raw_times = [p.strip() for p in raw_times.split(",") if p.strip()]
    if not isinstance(raw_times, list):
        fail(
            f"template {template_id!r} periodic_refresh_times must be a list "
            f"of HH:MM strings, got {raw_times!r}"
        )
    slots: set[tuple[int, int]] = set()
    for item in raw_times:
        if not isinstance(item, str):
            fail(
                f"template {template_id!r} periodic_refresh_times entries "
                f"must be HH:MM strings, got {item!r}"
            )
        match = _HHMM_RE.fullmatch(item.strip())
        if not match or int(match[1]) > 23:
            fail(
                f"template {template_id!r} invalid periodic_refresh time "
                f"{item!r}: expect HH:MM"
            )
        slots.add((int(match[1]), int(match[2])))
    times = ["%02d:%02d" % slot for slot in sorted(slots)]
    if enabled and not times:
        fail(
            f"template {template_id!r} periodic_refresh_enabled requires at "
            "least one HH:MM in periodic_refresh_times"
        )
    kwargs["periodic_refresh_times"] = times

    raw_tz = kwargs.get("periodic_refresh_timezone")
    if raw_tz is None or (isinstance(raw_tz, str) and not raw_tz.strip()):
        tz = DEFAULT_PERIODIC_REFRESH_TIMEZONE
    elif not isinstance(raw_tz, str):
        fail(
            f"template {template_id!r} periodic_refresh_timezone must be a "
            f"string, got {raw_tz!r}"
        )
    else:
        tz = raw_tz.strip()
    _resolve_iana_timezone(tz)
    kwargs["periodic_refresh_timezone"] = (
        "UTC" if tz.upper() == "UTC" else tz
    )


def _valid_dns1123_subdomain(value: str) -> bool:
    """DNS-1123 subdomain：段合法、总长 ≤253（K8s label key 前缀）。"""
    if not value or len(value) > 253:
        return False
    parts = value.split(".")
    return all(
        part and len(part) <= 63 and _DNS1123_LABEL_RE.fullmatch(part)
        for part in parts
    )


def _valid_label_name(value: str) -> bool:
    """K8s label name / 非空 value：≤63 且字符集合规。"""
    return bool(value) and len(value) <= 63 and bool(
        _LABEL_NAME_RE.fullmatch(value))


def _valid_label_key(key: str) -> bool:
    """K8s label key：可选 ``prefix/name``，前缀为 DNS subdomain。"""
    if not key or key.count("/") > 1:
        return False
    if "/" in key:
        prefix, name = key.split("/", 1)
        return _valid_dns1123_subdomain(prefix) and _valid_label_name(name)
    return _valid_label_name(key)


def _label_prefix(key: str) -> str | None:
    if "/" not in key:
        return None
    return key.split("/", 1)[0]


def normalize_pod_labels_fields(
        template_id: str, kwargs: dict[str, Any]) -> None:
    """就地规范化并校验 ``pod_labels``（Manager / Runtime 共用）。

    - 字段未出现：不写入（由 Template dataclass 默认 ``{}`` 补齐）。
    - null：视为 ``{}``。
    - 必须是 object；键值均为 string；符合 K8s label 语法。
    - 禁止保留键 ``jiuwenswarm-component`` / ``app``（精确匹配）。
    - 禁止前缀 ``kubernetes.io`` / ``k8s.io``（大小写不敏感）。
    """
    if "pod_labels" not in kwargs:
        return

    raw = kwargs.get("pod_labels")
    if raw is None:
        kwargs["pod_labels"] = {}
        return
    if not isinstance(raw, dict):
        fail(
            f"template {template_id!r} pod_labels must be an object of "
            f"string→string, got {raw!r}"
        )

    normalized: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            fail(
                f"template {template_id!r} pod_labels keys must be strings, "
                f"got {key!r}"
            )
        if not isinstance(value, str):
            fail(
                f"template {template_id!r} pod_labels[{key!r}] must be a "
                f"string, got {value!r}"
            )
        if key in _RESERVED_POD_LABEL_KEYS:
            fail(
                f"template {template_id!r} pod_labels must not set reserved "
                f"key {key!r}"
            )
        prefix = _label_prefix(key)
        if prefix is not None and prefix.lower() in _FORBIDDEN_LABEL_PREFIXES:
            fail(
                f"template {template_id!r} pod_labels key {key!r} uses "
                f"forbidden prefix {prefix!r}"
            )
        if not _valid_label_key(key):
            fail(
                f"template {template_id!r} invalid pod_labels key {key!r}: "
                "expect optional DNS subdomain prefix + '/' + name "
                "(≤63, alnum start/end)"
            )
        if value != "" and not _valid_label_name(value):
            fail(
                f"template {template_id!r} invalid pod_labels value for "
                f"{key!r}: {value!r} (empty or ≤63 alnum/-_./ start-end)"
            )
        normalized[key] = value
    kwargs["pod_labels"] = normalized


def template_split_kwargs(
        template_id: str,
        payload: dict[str, Any],
        containers_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """三段式 template dict(容器引用形态)→ (Template 构造 kwargs, 内部卷映射)。

    模板级字段沿用既有校验(int 严格/策略下界/node_name hostname);主容器/
    sidecar 规格来自已解析容器规范形(container_spec),挂载经 volumes join;
    mixed 形态(引用键与 legacy 内联容器键并存)→ 400。

    只返回载荷**显式给出**的模板级字段——缺省字段由调用方构造 ``Template``
    时按 dataclass 默认值补齐;返回卷映射供调用方落 volumes 列。
    """
    inline = {k for k in payload if k in LEGACY_INLINE_CONTAINER_KEYS}
    if inline:
        fail(
            f"template {template_id!r} mixes container references with inline "
            f"legacy keys {sorted(inline)}; container config belongs in the "
            "containers section"
        )
    kwargs: dict[str, Any] = {"template_id": template_id}
    for field in TEMPLATE_LEVEL_FIELDS:
        if field == "template_id":
            continue
        wire_key = TEMPLATE_WIRE_ALIASES.get(field, field)
        if wire_key != field and payload.get(field) is not None:
            fail(
                f"template {template_id!r}: use the k8s wire spelling "
                f"{wire_key!r} for {field!r} in the split contract")
        if wire_key not in payload:
            continue
        value = payload[wire_key]
        # False / [] 是合法显式值；仅跳过 JSON null
        if value is None:
            continue
        if field in TEMPLATE_INT_FIELDS:
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                fail(
                    f"template field {field} must be an integer, got {value!r}"
                )
            try:
                value = int(value)
            except ValueError:
                fail(
                    f"template field {field} must be an integer, got {value!r}"
                )
        kwargs[field] = value
    _validate_policy_fields(template_id, kwargs)
    if kwargs.get("node_name") == "":
        kwargs["node_name"] = None
    _validate_pod_placing_fields(template_id, kwargs)
    normalize_pod_labels_fields(template_id, kwargs)
    normalize_periodic_refresh_fields(template_id, kwargs)

    main_cid = payload.get("main_container_id")
    if not isinstance(main_cid, str) or not main_cid.strip():
        fail(
            f"template {template_id!r} requires a non-empty main_container_id"
        )
    main_spec = containers_by_id.get(main_cid)
    if main_spec is None:
        fail(
            f"template {template_id!r} main_container_id {main_cid!r} not "
            "present in the containers section"
        )
    volumes = canonical_volumes(
        payload.get("volumes"), f"template {template_id!r}.volumes")

    sidecar_ids = payload.get("sidecar_container_ids")
    if sidecar_ids is None:
        sidecar_ids = []
    if not isinstance(sidecar_ids, list) or any(
            not isinstance(cid, str) for cid in sidecar_ids):
        fail(
            f"template {template_id!r} sidecar_container_ids must be a list "
            f"of container ids, got {sidecar_ids!r}"
        )
    if len(set(sidecar_ids)) != len(sidecar_ids):
        fail(
            f"template {template_id!r} sidecar_container_ids has duplicates: "
            f"{sidecar_ids!r}"
        )
    sidecar_specs = []
    for cid in sidecar_ids:
        spec = containers_by_id.get(cid)
        if spec is None:
            fail(
                f"template {template_id!r} sidecar_container_id {cid!r} not "
                "present in the containers section"
            )
        sidecar_specs.append(spec)

    # init 形态 sidecar(先于业务容器启动):init_sidecar_container_ids 是
    # sidecar_container_ids 的**有序子集**——元素资格由绑定关系约束(init 是
    # 装配标记,不是新引用),列表序 = k8s initContainers 启动顺序(链式依赖)
    init_sidecar_ids = payload.get("init_sidecar_container_ids")
    if init_sidecar_ids is None:
        init_sidecar_ids = []
    if not isinstance(init_sidecar_ids, list) or any(
            not isinstance(cid, str) for cid in init_sidecar_ids):
        fail(
            f"template {template_id!r} init_sidecar_container_ids must be a "
            f"list of container ids, got {init_sidecar_ids!r}"
        )
    if len(set(init_sidecar_ids)) != len(init_sidecar_ids):
        fail(
            f"template {template_id!r} init_sidecar_container_ids has "
            f"duplicates: {init_sidecar_ids!r}"
        )
    unbound = [cid for cid in init_sidecar_ids if cid not in sidecar_ids]
    if unbound:
        fail(
            f"template {template_id!r} init_sidecar_container_ids entries "
            f"{unbound!r} must also be listed in sidecar_container_ids "
            "(initContainer marks a deployment position of a bound sidecar)"
        )
    init_sidecar_specs = []
    for cid in init_sidecar_ids:
        spec = containers_by_id.get(cid)
        if spec is None:
            fail(
                f"template {template_id!r} init_sidecar_container_id {cid!r} "
                "not present in the containers section"
            )
        init_sidecar_specs.append(spec)

    # 未挂载卷(fail-fast,与未被引用容器对称:全量语义下 = 配置错误)
    mounted = mounted_volume_names(main_spec)
    for spec in [*sidecar_specs, *init_sidecar_specs]:
        mounted |= mounted_volume_names(spec)
    unused = sorted(set(volumes) - mounted)
    if unused:
        fail(
            f"template {template_id!r} volumes not mounted by any container: "
            f"{unused}"
        )

    where = f"template {template_id!r}"
    kwargs.update(hydrate_containers(
        main_spec, sidecar_specs, volumes, where,
        init_sidecar_specs=init_sidecar_specs))
    return kwargs, volumes
