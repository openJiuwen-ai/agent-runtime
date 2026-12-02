"""按实例服务资源引用关系，将服务配置模板同步到 Agent Runtime。

与 ``push_template_to_gateway`` 对称：引用索引复用 ``jid_template_ref``，
用 ``slot=service_config`` 与 Gateway 普通模板槽位区分。

Runtime 侧目前只有全量 ``config_sync``（``{containers, templates, scopes}``），
因此模板更新 = 对引用了该模板的每个实例重推全量投影。
"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.instance_resource.runtime_config_sync import sync_runtime_config
from manager_server.core.template.push_template_to_gateway import (
    _apply_slot_pair_delta,
    _list_active_jid_template_ref_rows,
)
from manager_server.infrastructure.logger import get_logger
from manager_server.models.instance_resource_models import (
    INSTANCE_SERVICE_RESOURCE_TABLE_DEF,
)
from manager_server.models.jid_template_ref_models import JID_TEMPLATE_REF_TABLE_DEF
from manager_server.models.template_models import SERVICE_CONFIG_TEMPLATE_TABLE_DEF
from manager_server.schemas.template_slot_schemas import SERVICE_CONFIG_SLOT

logger = get_logger(__name__)

_LIST_ALL_CAP = 10_000
_GRANT = INSTANCE_SERVICE_RESOURCE_TABLE_DEF.table_name
_SVC_TPL = SERVICE_CONFIG_TEMPLATE_TABLE_DEF.table_name
_JID_TEMPLATE_REF = JID_TEMPLATE_REF_TABLE_DEF.table_name

SERVICE_CONFIG_TEMPLATES_KIND = "service_config_templates"


def _g(row: Any, key: str, default: Any = None) -> Any:
    return getattr(row, key, default)


def service_config_slot_pair(template_id: str) -> tuple[str, str]:
    return (SERVICE_CONFIG_SLOT, str(template_id or "").strip())


def _collect_nonempty_jiuwenclaw_ids(rows: list[Any]) -> set[str]:
    out: set[str] = set()
    for row in rows:
        jid = str(_g(row, "jiuwenclaw_id") or "").strip()
        if jid:
            out.add(jid)
    return out


async def collect_jiuwenclaw_ids_for_service_template(
    handler: DBHandler,
    template_id: str,
) -> set[str]:
    """查找引用了指定服务配置模板的全部 ``jiuwenclaw_id``（优先索引，回退扫表）。"""
    tid = str(template_id or "").strip()
    if not tid:
        return set()

    indexed = (
        await handler.count_records(
            _JID_TEMPLATE_REF, {"template_id": tid, "slot": SERVICE_CONFIG_SLOT}
        )
    ) > 0
    if indexed:
        rows = await _list_active_jid_template_ref_rows(
            handler, tid, slot_keys=frozenset({SERVICE_CONFIG_SLOT})
        )
        return _collect_nonempty_jiuwenclaw_ids(rows)

    rows = await handler.list_records(
        _GRANT,
        {"ref_template_id": tid},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    return _collect_nonempty_jiuwenclaw_ids(rows)


async def record_service_template_ref_on_runtime(
    handler: DBHandler,
    jiuwenclaw_id: str,
    template_id: str,
) -> None:
    """实例新增一条服务资源对模板的引用时，``jid_template_ref`` ref_count +1。

    不向 Gateway 推送：``_apply_slot_pair_delta`` 对无法解析 kind 的 id 只调索引。
    """
    jid = str(jiuwenclaw_id or "").strip()
    tid = str(template_id or "").strip()
    if not jid or not tid:
        return
    await _apply_slot_pair_delta(
        handler,
        jid,
        added={service_config_slot_pair(tid)},
        removed=set(),
    )


async def unrecord_service_template_ref_on_runtime(
    handler: DBHandler,
    jiuwenclaw_id: str,
    template_id: str,
) -> None:
    """实例移除一条服务资源对模板的引用时，``jid_template_ref`` ref_count -1。"""
    jid = str(jiuwenclaw_id or "").strip()
    tid = str(template_id or "").strip()
    if not jid or not tid:
        return
    await _apply_slot_pair_delta(
        handler,
        jid,
        added=set(),
        removed={service_config_slot_pair(tid)},
    )


def _instance_labels(rows: list[Any]) -> dict[str, str]:
    """jiuwenclaw_id → 「名称(id)」，报错里点名实例用。"""
    out: dict[str, str] = {}
    for row in rows:
        jid = str(_g(row, "jiuwenclaw_id") or "").strip()
        name = str(_g(row, "jiuwenclaw_name") or "").strip()
        if jid:
            out[jid] = f"{name}({jid})" if name and name != jid else jid
    return out


def _partial_apply_error(exc: BaseException, switched: list[str]) -> ValueError:
    """已接受的实例保持新态而 Manager 不写库；只回 Runtime 原始错误会掩盖这点。"""
    return ValueError(
        f"{exc}（另有 {len(switched)} 个实例已切换到新配置：{'、'.join(switched)}；"
        "本次未写入 Manager，重试成功后重新对齐）"
    )


async def _sync_online_instances(
    handler: DBHandler,
    jiuwenclaw_ids: set[str],
    *,
    action: str,
    template_overrides: dict[str, Any] | None = None,
    container_overrides: dict[str, dict[str, Any]] | None = None,
) -> None:
    """对给定实例里的在线者逐个 config_sync；中途被拒即抛出并点名已生效的实例。

    不做补偿回推：Runtime 没有回滚接口，且刚接受换版的实例处于排空窗口，
    立即回推旧配置会被同一个 409 闸门拒绝。
    """
    from manager_server.core.instance.instance_service import list_instance_rows

    online_rows, _ = await list_instance_rows(
        handler, runtime_status="online", offset=0, limit=_LIST_ALL_CAP
    )
    labels = _instance_labels(online_rows)
    switched: list[str] = []
    for jid in sorted(jiuwenclaw_ids):
        if jid not in labels:
            logger.info(
                "[push_template_runtime] skip offline instance jiuwenclaw_id=%s action=%s",
                jid,
                action,
            )
            continue
        try:
            await sync_runtime_config(
                handler,
                jid,
                template_overrides=template_overrides,
                container_overrides=container_overrides,
            )
        except Exception as exc:
            logger.exception(
                "[push_template_runtime] sync failed jiuwenclaw_id=%s action=%s",
                jid,
                action,
            )
            if switched:
                logger.error(
                    "[push_template_runtime] partial apply: action=%s "
                    "already switched=%s failed_at=%s (manager not written)",
                    action,
                    switched,
                    jid,
                )
                raise _partial_apply_error(exc, switched) from exc
            raise
        switched.append(labels[jid])
        logger.info(
            "[push_template_runtime] synced jiuwenclaw_id=%s action=%s", jid, action
        )


async def update_service_template_on_referencing_runtimes(
    handler: DBHandler,
    template_id: str,
    *,
    template_override: Any,
    container_overrides: dict[str, dict[str, Any]] | None = None,
) -> None:
    """服务配置模板变更后，对引用了它的在线实例重推 Runtime 全量投影。

    Runtime 无单模板 PATCH，只能 ``config_sync``；须在 Manager 落库**之前**调用，
    ``template_override`` 传入待落库的目标模板行——全部在线实例接受后调用方才落库，
    任一实例拒绝（如 409 CONFIG_SYNC_BUSY）则抛出、Manager 库零改动。
    ``container_overrides`` 传入随本次请求一并提交、同样尚未落库的容器 wire。

    ``template_override`` **必传且不得为 None**：``config_sync`` 是全量独占契约，
    ``None`` 会被 ``build_runtime_config`` 判成"模板不存在"，等于让 Runtime 删掉
    该实例的模板、容器与 scope。

    HTTP 目标按实例 ``runtime_host`` 解析；这里用 ``runtime_status=online``
    过滤，不依赖 ``gateway_status`` / ``gateway_host``。
    """
    if template_override is None:
        raise ValueError(
            "template_override is required: a None override would drop the "
            "template from the full-sync payload and delete it on Runtime"
        )
    tid = str(template_id or "").strip()
    if not tid:
        return
    if await handler.get(_SVC_TPL, {"template_id": tid}) is None:
        return

    all_refs = await collect_jiuwenclaw_ids_for_service_template(handler, tid)
    await _sync_online_instances(
        handler,
        all_refs,
        action=f"update template_id={tid}",
        template_overrides={tid: template_override},
        container_overrides=container_overrides,
    )


async def update_service_template_on_referencing_jids(
    handler: DBHandler,
    jiuwenclaw_ids: set[str] | list[str],
    *,
    container_overrides: dict[str, dict[str, Any]] | None = None,
) -> None:
    """按实例集合重推 Runtime 全量投影（容器模板共享变更的入口）。

    容器模板被多个运行时模板/多个实例绑定时，逐模板重推会重复同步同一实例；
    这里按 ``jiuwenclaw_id`` 去重后每实例只 ``config_sync`` 一次。
    须在 Manager 落库**之前**调用，``container_overrides`` 传入目标容器 wire；
    任一在线实例拒绝则抛出、Manager 库零改动（同
    :func:`update_service_template_on_referencing_runtimes`）。
    """
    wanted = {str(jid or "").strip() for jid in jiuwenclaw_ids}
    wanted.discard("")
    if not wanted:
        return
    await _sync_online_instances(
        handler,
        wanted,
        action="update source=container_template",
        container_overrides=container_overrides,
    )


__all__ = (
    "SERVICE_CONFIG_SLOT",
    "SERVICE_CONFIG_TEMPLATES_KIND",
    "collect_jiuwenclaw_ids_for_service_template",
    "record_service_template_ref_on_runtime",
    "service_config_slot_pair",
    "unrecord_service_template_ref_on_runtime",
    "update_service_template_on_referencing_jids",
    "update_service_template_on_referencing_runtimes",
)
