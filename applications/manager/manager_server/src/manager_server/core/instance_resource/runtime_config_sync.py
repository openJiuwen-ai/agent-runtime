"""Manager instance resources -> Agent Runtime template/scope full sync.

对齐 Runtime ``config_sync`` 三段式独占契约
``{containers, templates, scopes}``：
- 模板只持引用键 + 模板级字段（禁止与内联容器键 mixed）；
- ``nodeName`` 用 K8s wire 拼写；
- ``routing_rules`` 为布尔表达式字符串（非结构化 list）。
"""

from __future__ import annotations

import ast
import os
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from openjiuwen_runtime.foundation.config_contract.validate import (
    format_validation_errors,
    validate_service_config_payload,
)
from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.service_config_container import load_wires_for_template
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.match_expr import evaluate_match_expr
from manager_server.infrastructure.utils import iso_datetime
from manager_server.manager_config_push.client import runtime_request
from manager_server.models.instance_resource_models import INSTANCE_SERVICE_RESOURCE_TABLE_DEF
from manager_server.models.template_models import (
    SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN,
    SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
)

_log = get_logger(__name__)
_CAP = 100_000

# 与 Runtime TEMPLATE_LEVEL_FIELDS + 引用键对齐（不含内联容器列）
_TEMPLATE_WIRE_KEYS = (
    "template_id",
    "template_name",
    "description",
    "enabled",
    "data",
    "namespace",
    "pod_name",
    "sse_path",
    "ready_timeout",
    "ready_poll_interval",
    "kubeconfig",
    "scope_concurrency",
    "pod_concurrency",
    "session_ttl",
    "pod_ttl",
    "min_idle_pods",
    "message_timeout",
    "pod_labels",
    "periodic_refresh_enabled",
    "periodic_refresh_times",
    "periodic_refresh_timezone",
    # init 形态 sidecar 有序子集（initContainer 装配标记；列表序 = 启动顺序）
    "init_sidecar_container_ids",
)


def _g(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


_SCOPE_SAFE = re.compile(r"[^0-9A-Za-z._-]+")


def _is_expired(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return False
    if not isinstance(value, datetime):
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value <= datetime.now(UTC)


def _scope_id(resource_id: str) -> str:
    safe = _SCOPE_SAFE.sub("-", resource_id).strip("-")
    if not safe:
        safe = uuid.uuid5(uuid.NAMESPACE_URL, resource_id).hex
    return f"service-{safe}"[:128]


async def build_service_scope_index(
    handler: DBHandler, cluster_id: str
) -> list[dict[str, Any]]:
    """Build the runtime scope index for one instance.

    Mirrors the filters in :func:`build_runtime_config` so the resolved template
    matches what is actually synced to Runtime: skip disabled/expired resources,
    missing/disabled service templates, and templates unable to form a split
    payload. Entries are sorted by ``(priority, scope_id)``, the same first-fit
    order Runtime uses.
    """
    resources = await handler.list_records(
        INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name,
        {"cluster_id": cluster_id},
        limit=_CAP,
        offset=0,
    )

    usable: dict[str, bool] = {}
    entries: list[dict[str, Any]] = []
    for resource in resources:
        rid = str(_g(resource, "resource_id") or "").strip()
        if not rid:
            continue
        if not bool(_g(resource, "enabled", True)) or _is_expired(
            _g(resource, "expires_at")
        ):
            continue

        template_id = str(_g(resource, "ref_template_id") or "").strip()
        if not template_id:
            continue

        if template_id not in usable:
            service = await handler.get(
                SERVICE_CONFIG_TEMPLATE_TABLE_DEF.table_name,
                {"template_id": template_id},
            )
            ok = service is not None and bool(_g(service, "enabled", True))
            if ok:
                ok = (await service_template_wire(handler, service)) is not None
            usable[template_id] = ok
        if not usable[template_id]:
            _log.warning(
                "runtime scope skipped for agent name: unusable service template %s",
                template_id,
            )
            continue

        entries.append(
            {
                "scope_id": _scope_id(rid),
                "priority": int(_g(resource, "priority", 0) or 0),
                "ref_template_id": template_id,
                "match_expr": _g(resource, "match_expr"),
            }
        )

    entries.sort(key=lambda item: (item["priority"], item["scope_id"]))
    return entries


def resolve_service_template_id(
    entries: list[dict[str, Any]],
    *,
    user_id: str,
    group_id: str,
    bot_id: str,
) -> str:
    """Return the first matching runtime template id, or ``""`` when none match."""
    for entry in entries:
        if evaluate_match_expr(
            entry.get("match_expr"),
            user_id=user_id,
            group_id=group_id,
            bot_id=bot_id,
        ):
            return str(entry.get("ref_template_id") or "").strip()
    return ""


def _comparison_to_expression(node: ast.Compare) -> dict[str, Any]:
    if len(node.ops) != 1 or len(node.comparators) != 1 or not isinstance(node.left, ast.Name):
        raise ValueError("runtime scope only supports a single comparison")
    field = node.left.id
    if field not in {"user_id", "group_id", "bot_id"}:
        raise ValueError(f"unsupported runtime scope field: {field}")
    op_node = node.ops[0]
    raw = ast.literal_eval(node.comparators[0])
    values = list(raw) if isinstance(raw, (list, tuple, set)) else [raw]
    if not values or any(not isinstance(value, str) for value in values):
        raise ValueError("runtime scope values must be non-empty strings")
    if isinstance(op_node, (ast.Eq, ast.In)):
        op = "in"
    elif isinstance(op_node, (ast.NotEq, ast.NotIn)):
        op = "not_in"
    else:
        raise TypeError("unsupported runtime scope operator")
    return {"field": field, "op": op, "values": values}


def _node_to_rules(node: ast.AST) -> list[dict[str, Any]]:
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        return [rule for value in node.values for rule in _node_to_rules(value)]
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.And):
        expressions: list[dict[str, Any]] = []
        for value in node.values:
            nested = _node_to_rules(value)
            if len(nested) != 1:
                raise ValueError("nested OR inside AND is not supported")
            expressions.extend(nested[0]["expressions"])
        return [{"expressions": expressions}]
    if isinstance(node, ast.Compare):
        return [{"expressions": [_comparison_to_expression(node)]}]
    raise ValueError("unsupported runtime scope match expression")


def _match_expr_to_rule_groups(value: Any) -> list[dict[str, Any]]:
    if value in (None, [], ""):
        return []
    texts = value if isinstance(value, list) else [value]
    rules: list[dict[str, Any]] = []
    for text in texts:
        rules.extend(_node_to_rules(ast.parse(str(text), mode="eval").body))
    return rules


def _escape_expr_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _expr_atom(field: str, op: str, values: list[str]) -> str:
    joined = ", ".join(f"'{_escape_expr_value(v)}'" for v in values)
    if op == "not_in":
        return f"{field} not in ({joined})"
    return f"{field} in ({joined})"


def rule_groups_to_routing_rules(rules: list[dict[str, Any]]) -> str:
    """结构化 match 组 → Runtime routing_rules 表达式字符串。

    组内 expressions 为 and，组间为 or；空 → 通配空串。
    多组 or 时，含 and 的组加括号保证优先级。
    """
    groups: list[str] = []
    group_needs_paren: list[bool] = []
    for rule in rules:
        exprs = rule.get("expressions") if isinstance(rule, dict) else None
        if not isinstance(exprs, list) or not exprs:
            continue
        parts: list[str] = []
        for item in exprs:
            if not isinstance(item, dict):
                continue
            field = str(item.get("field") or "")
            op = str(item.get("op") or "in")
            values = item.get("values")
            if not field or not isinstance(values, list) or not values:
                continue
            parts.append(_expr_atom(field, op, [str(v) for v in values]))
        if not parts:
            continue
        groups.append(" and ".join(parts))
        group_needs_paren.append(len(parts) > 1)
    if not groups:
        return ""
    if len(groups) == 1:
        return groups[0]
    rendered: list[str] = []
    for text, need_paren in zip(groups, group_needs_paren, strict=True):
        rendered.append(f"({text})" if need_paren else text)
    return " or ".join(rendered)


async def service_template_wire(
    handler: DBHandler,
    row: Any,
    *,
    container_overrides: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """模板行 → (split 形态 template wire, containers)（从 DB 加载容器）。

    ``container_overrides``：container_id → 尚未落库的目标 wire（见
    :func:`load_wires_for_template`）。
    """
    return service_template_wire_from_containers(
        row,
        await load_wires_for_template(
            handler, row, container_overrides=container_overrides
        ),
    )


def service_template_wire_from_containers(
    row: Any, containers: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """模板行 + 给定容器集合 → (split 形态 template wire, containers)。

    纯函数：不读库，供「保存前预检」用内存中的目标容器集合替换 DB 旧值
    （issue #203：容器模板更新时新值尚未落库）。
    """
    tid = str(_g(row, "template_id") or "")
    if not tid:
        return None

    by_id = {str(c["container_id"]): c for c in containers}

    main_cid = _g(row, "main_container_id")
    sidecar_ids = _g(row, "sidecar_container_ids")
    if not isinstance(sidecar_ids, list):
        sidecar_ids = []
    sidecar_ids = [str(x) for x in sidecar_ids if isinstance(x, str) and x.strip()]
    # init 形态标记（有序子集）：非法（越界/重复）视为模板不可用，跳过该模板
    init_sidecar_ids = _g(row, SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN)
    if not isinstance(init_sidecar_ids, list):
        init_sidecar_ids = []
    init_sidecar_ids = [
        str(x) for x in init_sidecar_ids if isinstance(x, str) and x.strip()
    ]

    if not (isinstance(main_cid, str) and main_cid.strip()):
        _log.warning(
            "runtime sync skip template %s: missing main_container_id",
            tid,
        )
        return None
    main_cid = main_cid.strip()

    if main_cid not in by_id:
        _log.warning(
            "runtime sync skip template %s: main container %s not in container table "
            "(save full containers via Manager edit page / import)",
            tid,
            main_cid,
        )
        return None

    missing_sidecars = [cid for cid in sidecar_ids if cid not in by_id]
    if missing_sidecars:
        _log.warning(
            "runtime sync skip template %s: missing sidecar containers %s "
            "(save full containers via Manager edit page / import)",
            tid,
            missing_sidecars,
        )
        return None

    invalid_init = [
        cid for cid in init_sidecar_ids
        if cid not in sidecar_ids or init_sidecar_ids.count(cid) > 1
    ]
    if invalid_init:
        _log.warning(
            "runtime sync skip template %s: init_sidecar_container_ids must be "
            "a duplicate-free subset of sidecar_container_ids, invalid entries %s",
            tid,
            invalid_init,
        )
        return None

    if not str(by_id[main_cid].get("image") or "").strip():
        _log.warning("runtime sync skip template %s: empty main container image", tid)
        return None

    used_containers: list[dict[str, Any]] = []
    for cid in [main_cid, *sidecar_ids]:
        container = dict(by_id[cid])
        if cid == main_cid and isinstance(container.get("readinessProbe"), dict):
            # Runtime derives the main-container probe timeout and rejects this
            # otherwise valid catalog field. Keep the stored template unchanged
            # so the same container can still be used as a sidecar elsewhere.
            probe = dict(container["readinessProbe"])
            probe.pop("timeoutSeconds", None)
            container["readinessProbe"] = probe
        used_containers.append(container)

    data = _g(row, "data") if isinstance(_g(row, "data"), dict) else {}
    wire: dict[str, Any] = {
        "template_id": tid,
        "template_name": str(_g(row, "template_name") or ""),
        "description": str(_g(row, "description") or ""),
        "enabled": bool(_g(row, "enabled", True)),
        "data": data,
        # ns 不再由管理面配置(Web UI 入口已删):恒发空串 = 继承,
        # AgentServer 跟随 runtime 自身 ns(Runtime 侧 POD_NAMESPACE 兜底链;
        # 行内存量值不透传)
        "namespace": "",
        "pod_name": str(_g(row, "pod_name") or "agentserver"),
        "sse_path": str(_g(row, "sse_path") or data.get("sse_path") or "/api/v1/events/stream"),
        "ready_timeout": int(_g(row, "ready_timeout") or 300),
        "ready_poll_interval": int(_g(row, "ready_poll_interval") or 2),
        "scope_concurrency": int(_g(row, "scope_concurrency") or 3),
        "pod_concurrency": int(_g(row, "pod_concurrency") or 2),
        "session_ttl": int(_g(row, "session_ttl") or 60),
        "pod_ttl": int(_g(row, "pod_ttl") or 300),
        "min_idle_pods": int(_g(row, "min_idle_pods") or 0),
        "message_timeout": int(_g(row, "message_timeout") or 600),
        "periodic_refresh_enabled": bool(
            _g(row, "periodic_refresh_enabled", False)),
        "periodic_refresh_times": (
            list(_g(row, "periodic_refresh_times") or [])
            if isinstance(_g(row, "periodic_refresh_times"), list)
            else []
        ),
        "periodic_refresh_timezone": str(
            _g(row, "periodic_refresh_timezone") or "Asia/Shanghai"),
        "main_container_id": main_cid,
    }
    node_name = _g(row, "node_name")
    if isinstance(node_name, str) and node_name.strip():
        wire["nodeName"] = node_name.strip()
    fs_group = _g(row, "fs_group")
    if fs_group is not None:
        wire["fsGroup"] = int(fs_group)
    kubeconfig = _g(row, "kubeconfig")
    if kubeconfig:
        wire["kubeconfig"] = kubeconfig
    if sidecar_ids:
        wire["sidecar_container_ids"] = sidecar_ids
    if init_sidecar_ids:
        wire["init_sidecar_container_ids"] = init_sidecar_ids
    volumes = _g(row, "volumes")
    if isinstance(volumes, list) and volumes:
        wire["volumes"] = volumes
    pod_labels = _g(row, "pod_labels")
    if isinstance(pod_labels, dict) and pod_labels:
        wire["pod_labels"] = {
            str(k): str(v)
            for k, v in pod_labels.items()
            if isinstance(k, str) and isinstance(v, str)
        }

    # 仅保留白名单键，杜绝 mixed
    allowed = set(_TEMPLATE_WIRE_KEYS) | {
        "main_container_id",
        "sidecar_container_ids",
        "init_sidecar_container_ids",
        "volumes",
        "nodeName",
        "fsGroup",
    }
    wire = {k: v for k, v in wire.items() if k in allowed}
    return wire, used_containers


def preflight_template_binding(
    template_row: Any,
    containers: list[dict[str, Any]],
) -> None:
    """保存前本地预检一个「模板 + 容器」组合（与 Runtime 共用 foundation 校验）。

    不读库、不访问网络；非法组合直接抛 ``ValueError``，调用方必须在落库前调用。
    已停用的模板不在下发投影里，跳过（否则会被当成“未引用容器”）。
    """
    if _g(template_row, "enabled", True) is False:
        return
    wired = service_template_wire_from_containers(template_row, containers)
    if wired is None:
        return
    tpl_wire, used_containers = wired
    errors = validate_service_config_payload({
        "containers": used_containers,
        "templates": [tpl_wire],
        "scopes": [],
    })
    if errors:
        from manager_server.core.template.runtime_validation import (
            raise_from_validation_errors,
        )

        tid = str(_g(template_row, "template_id") or "")
        raise_from_validation_errors(errors, template_id=tid)


async def build_runtime_config(
    handler: DBHandler,
    cluster_id: str,
    *,
    resource_rows: list[Any] | None = None,
    template_overrides: dict[str, Any] | None = None,
    container_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """将实例 Service Resource 全量投影为 Runtime ``{containers, templates, scopes}``。

    ``resource_rows`` / ``template_overrides``（template_id → 模板行）/ ``container_overrides``
    （container_id → wire）可传入尚未落库的目标态，用于「先 sync 再写库」。
    """
    if resource_rows is None:
        resources = await handler.list_records(
            INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name,
            {"cluster_id": cluster_id},
            limit=_CAP,
            offset=0,
        )
    else:
        resources = resource_rows

    templates: dict[str, dict[str, Any]] = {}
    containers_by_id: dict[str, dict[str, Any]] = {}
    scopes: list[dict[str, Any]] = []

    for resource in resources:
        rid = str(_g(resource, "resource_id") or "").strip()
        if not rid:
            continue
        if not bool(_g(resource, "enabled", True)) or _is_expired(_g(resource, "expires_at")):
            continue

        service_id = str(_g(resource, "ref_template_id") or "").strip()
        service = None
        if template_overrides and service_id in template_overrides:
            service = template_overrides[service_id]
        elif service_id:
            service = await handler.get(
                SERVICE_CONFIG_TEMPLATE_TABLE_DEF.table_name, {"template_id": service_id}
            )
        if service is None or not bool(_g(service, "enabled", True)):
            _log.warning("runtime sync skipped resource without enabled service template: %s", rid)
            continue

        wired = await service_template_wire(
            handler, service, container_overrides=container_overrides
        )
        if wired is None:
            _log.warning(
                "runtime sync skipped resource %s: template %s cannot form split payload",
                rid,
                service_id,
            )
            continue
        tpl_wire, tpl_containers = wired
        templates[service_id] = tpl_wire
        for container in tpl_containers:
            cid = str(container.get("container_id") or "")
            if cid:
                containers_by_id[cid] = container

        scopes.append(
            {
                "scope_id": _scope_id(rid),
                "index": int(_g(resource, "priority", 0) or 0),
                "template_id": service_id,
                "routing_rules": rule_groups_to_routing_rules(
                    _match_expr_to_rule_groups(_g(resource, "match_expr"))
                ),
                "enabled": bool(_g(resource, "enabled", True)),
                "expires_at": iso_datetime(_g(resource, "expires_at")),
                "data": (
                    _g(resource, "data")
                    if isinstance(_g(resource, "data"), dict)
                    else None
                ),
            }
        )

    return {
        "containers": list(containers_by_id.values()),
        "templates": list(templates.values()),
        "scopes": scopes,
    }


def validate_runtime_config_payload(rawdata: dict[str, Any]) -> list[dict[str, str]]:
    """本地预检运行时要下发的投影（不访问网络、不落库）。

    校验实现来自 ``foundation.config_contract``，与 Runtime ``config_sync``
    使用同一套规则，避免 Manager 允许保存、Runtime 整包 400（issue #203）。
    """
    return validate_service_config_payload(rawdata)


async def sync_runtime_config(
    handler: DBHandler,
    cluster_id: str,
    *,
    resource_rows: list[Any] | None = None,
    template_overrides: dict[str, Any] | None = None,
    container_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """向对应实例的 Runtime 全量同步 Service Resource 投影。

    目标地址取自该实例 ``runtime_host``（与 Gateway 下发对称）。
    调用方应在 Manager 落库前传入 ``resource_rows`` / ``template_overrides`` /
    ``container_overrides``（目标态），避免 Manager/Runtime 不一致。
    无 runtime endpoint 时跳过（返回 ``{skipped: True}``）；其它 HTTP 错误上抛。
    下发前先用 foundation 本地校验投影，非法配置在写 Manager 库之前就被拒绝
    （issue #203，与 Runtime config_sync 共用同一套规则）。
    """
    rawdata = await build_runtime_config(
        handler,
        cluster_id,
        resource_rows=resource_rows,
        template_overrides=template_overrides,
        container_overrides=container_overrides,
    )
    errors = validate_runtime_config_payload(rawdata)
    if errors:
        from manager_server.core.template.runtime_validation import (
            raise_from_validation_errors,
        )

        raise_from_validation_errors(errors, template_id=str(cluster_id or ""))
    envelope = {
        "type": "config_sync",
        "metadata": {
            "request_id": f"manager-{uuid.uuid4().hex}",
            "session_id": None,
            "user_id": "manager",
            "bot_id": "manager",
            "extra": {"group_id": cluster_id},
        },
        "rawdata": rawdata,
    }
    try:
        body = await runtime_request(
            cluster_id,
            "POST",
            "/api/session/config_sync",
            envelope,
            handler=handler,
        )
    except ValueError as exc:
        msg = str(exc)
        if "no runtime_host" in msg or "instance not found" in msg:
            _log.info(
                "no runtime endpoint for cluster_id=%s; runtime sync skipped",
                cluster_id,
            )
            return {"skipped": True}
        raise
    _log.info(
        "runtime config synced",
        cluster_id=cluster_id,
        containers=len(rawdata["containers"]),
        templates=len(rawdata["templates"]),
        scopes=len(rawdata["scopes"]),
    )
    # routing 模式：按实例配置的静态 Pod 数量注册外部 AgentServer（幂等）。
    # Pod 名固定 {prefix}-{0..N-1}（StatefulSet 稳定命名），host 为 headless
    # service DNS（Pod 重建后域名自愈）。pending 由 runtime 后台 adopt 循环自愈。
    try:
        await register_external_pods(handler, cluster_id, rawdata=rawdata)
    except Exception:
        _log.exception(
            "register external pods failed cluster_id=%s", cluster_id)
    return body


async def register_external_pods(
    handler: DBHandler,
    cluster_id: str,
    *,
    rawdata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """routing 模式：注册外部 AgentServer Pod（幂等，pending 由 adopt 自愈）。

    Pod 清单来自部署注入的 ``AGENTSERVER_POD_DNS_LIST``（逗号分隔的
    headless service DNS，与 StatefulSet 副本数同源）；Pod 名取 DNS 首段。
    非 routing 模式 / 未注入清单 / 无 runtime endpoint 时返回 None。
    """
    if os.getenv("AGENT_RUNTIME_DEPLOY_MODE", "").strip().lower() != "routing":
        return None
    dns_env = os.getenv("AGENTSERVER_POD_DNS_LIST", "").strip()
    if not dns_env:
        _log.info(
            "register external pods skipped: AGENTSERVER_POD_DNS_LIST not set "
            "cluster_id=%s", cluster_id,
        )
        return None
    if rawdata is None:
        rawdata = await build_runtime_config(handler, cluster_id)
    scope_ids = [
        str(s.get("scope_id"))
        for s in rawdata.get("scopes", [])
        if s.get("scope_id")
    ]
    if not scope_ids:
        return None
    pods = []
    for entry in dns_env.split(","):
        host = entry.strip()
        if host:
            pods.append({"name": host.split(".")[0], "host": host})
    if not pods:
        return None
    result: dict[str, Any] = {"pods": len(pods), "scopes": {}}
    for scope_id in scope_ids:
        envelope = {
            "type": "register_pods",
            "metadata": {
                "request_id": f"manager-register-{uuid.uuid4().hex}",
                "session_id": None,
                "user_id": "manager",
                "bot_id": "manager",
                "extra": {"group_id": cluster_id},
            },
            "rawdata": {"scope_id": scope_id, "pods": pods},
        }
        result["scopes"][scope_id] = await runtime_request(
            cluster_id,
            "POST",
            "/api/session/register_pods",
            envelope,
            handler=handler,
        )
        _log.info(
            "external agentserver pods registered",
            cluster_id=cluster_id,
            scope_id=scope_id,
            pods=len(pods),
        )
    return result
