"""实例 Agent 资源变更时，编排 agent 模板 / 嵌套普通模板 / resource 下发到 Gateway。

agent 模板本身的 CRUD 推送见 ``push_template_to_gateway``（``agent_templates`` kind）。
本模块只负责 ``instance_agent_resource`` 生命周期，以及授权时连带推送模板。
"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.push_template_to_gateway import (
    _apply_slot_pair_delta,
    delete_agent_template_on_gateway,
    ensure_referenced_templates_on_gateway,
    slot_template_pairs_from_template_ref,
    upsert_agent_template_on_gateway,
)
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.template_ref import read_template_ref_from_row
from manager_server.infrastructure.utils import iso_datetime
from manager_server.manager_config_push import gateway_request
from manager_server.models.instance_resource_models import INSTANCE_AGENT_RESOURCE_TABLE_DEF
from manager_server.models.template_models import AGENT_TEMPLATE_TABLE_DEF

logger = get_logger(__name__)

_LIST_ALL_CAP = 10_000
_GRANT = INSTANCE_AGENT_RESOURCE_TABLE_DEF.table_name
_AGENT_TPL = AGENT_TEMPLATE_TABLE_DEF.table_name

_AGENT_RESOURCE_PATH = "/api/v1/instance-agent-resources"


def _g(row: Any, key: str, default: Any = None) -> Any:
    return getattr(row, key, default)


async def _count_distinct_resources_for_template(
    handler: DBHandler,
    cluster_id: str,
    template_id: str,
) -> int:
    rows = await handler.list_records(
        _GRANT,
        {"cluster_id": cluster_id, "ref_template_id": template_id},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    return len({str(_g(r, "resource_id") or "").strip() for r in rows if _g(r, "resource_id")})


async def _build_agent_resource_payload(
    handler: DBHandler,
    cluster_id: str,
    resource_id: str,
) -> dict[str, Any]:
    rid = str(resource_id or "").strip()
    if not rid:
        raise ValueError("resource_id is required")
    rows = await handler.list_records(
        _GRANT,
        {"cluster_id": cluster_id, "resource_id": rid},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    if not rows:
        raise ValueError(f"instance agent resource not found: {rid}")
    primary = rows[0]
    exprs: list[Any] = []
    for row in rows:
        expr = _g(row, "match_expr")
        if expr is None or expr == [] or expr == "":
            continue
        if isinstance(expr, list):
            exprs.extend(expr)
        else:
            exprs.append(expr)
    if not exprs:
        match_expr: Any = []
    elif len(exprs) == 1:
        match_expr = exprs[0]
    else:
        match_expr = exprs
    return build_agent_resource_gateway_payload(
        resource_id=rid,
        ref_template_id=str(_g(primary, "ref_template_id") or ""),
        resource_name=_g(primary, "resource_name"),
        resource_desc=_g(primary, "resource_desc"),
        match_expr=match_expr,
        granted_by=_g(primary, "granted_by"),
        enabled=bool(_g(primary, "enabled", True)),
        expires_at=iso_datetime(_g(primary, "expires_at")),
        data=_g(primary, "data"),
        ref_version=_g(primary, "reserve1"),
    )


def build_agent_resource_gateway_payload(
    *,
    resource_id: str,
    ref_template_id: str,
    resource_name: Any,
    resource_desc: Any,
    match_expr: Any = None,
    granted_by: Any = None,
    enabled: bool = True,
    expires_at: Any = None,
    data: Any = None,
    ref_version: Any = None,
) -> dict[str, Any]:
    """构造下发 Gateway 的 agent resource payload（无 cluster_id / 时间戳）。

    ``created_at`` / ``updated_at`` 由 Gateway 落库时自行刷新，不下发。
    """
    return {
        "resource_id": str(resource_id or "").strip(),
        "ref_template_id": str(ref_template_id or "").strip(),
        "resource_name": resource_name,
        "resource_desc": resource_desc,
        "match_expr": [] if match_expr is None else match_expr,
        "granted_by": granted_by,
        "enabled": bool(enabled),
        "expires_at": expires_at,
        "data": data,
        "ref_version": ref_version,
    }


async def _upsert_agent_resource_on_gateway(
    cluster_id: str,
    payload: dict[str, Any],
) -> None:
    await gateway_request(
        cluster_id,
        "POST",
        _AGENT_RESOURCE_PATH,
        payload,
    )


async def _delete_agent_resource_on_gateway(
    cluster_id: str,
    resource_id: str,
) -> None:
    rid = str(resource_id or "").strip()
    if not rid:
        return
    await gateway_request(
        cluster_id,
        "DELETE",
        f"{_AGENT_RESOURCE_PATH}/{rid}",
        {},
    )


async def sync_agent_resource_to_gateway(
    handler: DBHandler,
    cluster_id: str,
    resource_id: str,
    template_id: str,
    *,
    was_first_for_template: bool | None = None,
    resource_payload: dict[str, Any] | None = None,
) -> None:
    """向 Gateway 推送 agent 模板、引用模板与授权行。

    调用方应在 Manager 落库前调用；``resource_payload`` 可直接传入待写内容，
    避免依赖尚未写入的 Manager 行。
    """
    jid = str(cluster_id or "").strip()
    tid = str(template_id or "").strip()
    rid = str(resource_id or "").strip()
    if not jid or not tid or not rid:
        raise ValueError("cluster_id, template_id and resource_id are required")

    tpl_row = await handler.get(_AGENT_TPL, {"template_id": tid})
    if tpl_row is None:
        raise ValueError(f"agent_template not found: {tid}")

    if was_first_for_template is None:
        was_first_for_template = (
            await _count_distinct_resources_for_template(handler, jid, tid) == 0
            if resource_payload is not None
            else await _count_distinct_resources_for_template(handler, jid, tid) == 1
        )

    template_ref = read_template_ref_from_row(tpl_row)
    if was_first_for_template:
        await _apply_slot_pair_delta(
            handler,
            jid,
            added=slot_template_pairs_from_template_ref(template_ref),
            removed=set(),
        )
    else:
        await ensure_referenced_templates_on_gateway(handler, jid, template_ref)

    await upsert_agent_template_on_gateway(handler, jid, tid)
    payload = resource_payload or await _build_agent_resource_payload(handler, jid, rid)
    await _upsert_agent_resource_on_gateway(jid, payload)
    logger.info(
        "[push_agent_template] synced resource cluster_id=%s resource_id=%s template_id=%s",
        jid,
        rid,
        tid,
    )


async def unload_agent_template_if_unreferenced(
    handler: DBHandler,
    cluster_id: str,
    template_id: str,
    *,
    remaining_resources_after: int | None = None,
) -> None:
    """实例上已无 resource 引用该 agent 模板时，卸槽位并删除 Gateway 上的 agent 模板。

    不删除 instance-agent-resource（改绑场景下 resource 仍在，只是换了模板）。
    ``remaining_resources_after`` 为调用方已知的剩余引用数；``None`` 时现场统计。
    """
    jid = str(cluster_id or "").strip()
    tid = str(template_id or "").strip()
    if not jid or not tid:
        return

    if remaining_resources_after is None:
        remaining = await _count_distinct_resources_for_template(handler, jid, tid)
    else:
        remaining = max(0, int(remaining_resources_after))
    if remaining > 0:
        logger.info(
            "[push_agent_template] template still referenced cluster_id=%s "
            "template_id=%s by %d resource(s)",
            jid,
            tid,
            remaining,
        )
        return

    # 清理为尽力而为：改绑场景常在 Manager 落库之后调用；Gateway 失败/404
    # 不应让上层改绑接口变成 500，否则旧模板残留且重试无法再卸载。
    try:
        tpl_row = await handler.get(_AGENT_TPL, {"template_id": tid})
        if tpl_row is not None:
            await _apply_slot_pair_delta(
                handler,
                jid,
                added=set(),
                removed=slot_template_pairs_from_template_ref(
                    read_template_ref_from_row(tpl_row)
                ),
            )
        await delete_agent_template_on_gateway(jid, tid)
    except Exception as exc:  # noqa: BLE001
        detail = str(exc)
        if "status=404" in detail or "not found" in detail.lower():
            logger.info(
                "[push_agent_template] unload skipped (already absent) "
                "cluster_id=%s template_id=%s detail=%s",
                jid,
                tid,
                detail,
            )
            return
        logger.warning(
            "[push_agent_template] unload failed (best-effort) "
            "cluster_id=%s template_id=%s: %s",
            jid,
            tid,
            exc,
        )
        return
    logger.info(
        "[push_agent_template] unloaded unused agent_template "
        "cluster_id=%s template_id=%s",
        jid,
        tid,
    )


async def delete_agent_resource_from_gateway(
    handler: DBHandler,
    cluster_id: str,
    resource_id: str,
    *,
    ref_template_id: str,
    remaining_resources_after: int | None = None,
) -> None:
    """从 Gateway 移除授权；必要时清理 agent 模板与引用模板。

    调用方应在 Manager 删库前调用。若尚未删库，须传入删除后仍剩余的
    ``remaining_resources_after``（不含当前 resource）。
    """
    jid = str(cluster_id or "").strip()
    rid = str(resource_id or "").strip()
    tid = str(ref_template_id or "").strip()
    if not jid or not rid:
        return

    await _delete_agent_resource_on_gateway(jid, rid)
    logger.info(
        "[push_agent_template] resource removed cluster_id=%s resource_id=%s "
        "template_id=%s",
        jid,
        rid,
        tid or "-",
    )
    await unload_agent_template_if_unreferenced(
        handler,
        jid,
        tid,
        remaining_resources_after=remaining_resources_after,
    )


async def push_agent_resources_sync_to_gateway(
    handler: DBHandler,
    cluster_id: str,
) -> dict[str, Any]:
    """Gateway 注册后：bulk 同步该实例全部 Agent 资源及相关模板。

    嵌套普通模板通常已由 ``sync_referenced_templates_to_gateway`` 推送；
    这里仍 ensure + upsert agent 模板，以便本函数可单独调用。
    """
    jid = str(cluster_id or "").strip()
    if not jid:
        raise ValueError("cluster_id is required")

    rows = await handler.list_records(
        _GRANT,
        {"cluster_id": jid},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    resource_ids: list[str] = []
    seen_resources: set[str] = set()
    template_ids: set[str] = set()
    resource_templates: dict[str, set[str]] = {}
    for row in rows:
        rid = str(_g(row, "resource_id") or "").strip()
        tid = str(_g(row, "ref_template_id") or "").strip()
        if tid:
            template_ids.add(tid)
        if rid and rid not in seen_resources:
            seen_resources.add(rid)
            resource_ids.append(rid)
        if rid and tid:
            # 一个资源可被授权多个 agent 模板：按集合记录，失败判断不能只看一条。
            resource_templates.setdefault(rid, set()).add(tid)

    synced_templates = 0
    failed_templates: dict[str, str] = {}
    for tid in sorted(template_ids):
        tpl_row = await handler.get(_AGENT_TPL, {"template_id": tid})
        if tpl_row is None:
            # 模板行缺失：记入 failed，引用它的资源一并跳过，避免网关悬空引用。
            failed_templates[tid] = "agent template row not found"
            continue
        try:
            await ensure_referenced_templates_on_gateway(
                handler,
                jid,
                read_template_ref_from_row(tpl_row),
            )
            await upsert_agent_template_on_gateway(handler, jid, tid)
        except ValueError as exc:
            # 单个模板依赖不可解析时告警并跳过，不阻断同批其余 agent 资源下发；
            # 失败明细记入返回值，避免「网关缺模板却报成功」。
            logger.warning(
                "[push_agent_template] skip agent template %s on bulk sync: %s", tid, exc
            )
            failed_templates[tid] = str(exc)
            continue
        synced_templates += 1

    synced_resources = 0
    for rid in resource_ids:
        failed_ref = sorted(
            t for t in resource_templates.get(rid, ()) if t in failed_templates
        )
        if failed_ref:
            # 引用的任一 agent 模板下发失败：资源一并跳过，避免网关出现悬空引用。
            logger.warning(
                "[push_agent_template] skip agent resource %s: template(s) %s failed to sync",
                rid,
                ", ".join(failed_ref),
            )
            continue
        payload = await _build_agent_resource_payload(handler, jid, rid)
        await _upsert_agent_resource_on_gateway(jid, payload)
        synced_resources += 1

    result = {
        "success_flag": True,
        "result": {
            "agent_templates": synced_templates,
            "agent_resources": synced_resources,
        },
        "transport": "http",
    }
    if failed_templates:
        result["success_flag"] = False
        result["result"]["failed"] = failed_templates
    return result


__all__ = (
    "build_agent_resource_gateway_payload",
    "delete_agent_resource_from_gateway",
    "push_agent_resources_sync_to_gateway",
    "sync_agent_resource_to_gateway",
    "unload_agent_template_if_unreferenced",
)
