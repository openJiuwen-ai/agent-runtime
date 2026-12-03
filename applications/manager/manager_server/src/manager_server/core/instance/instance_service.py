"""实例纳管与 Gateway / Runtime 心跳。"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Any, Literal

from openjiuwen_runtime.foundation.db.handler import DBHandler
from sqlalchemy.exc import IntegrityError

from manager_server.core.instance.config_host_probe import (
    require_config_hosts_reachable,
    runtime_probe_enabled,
)
from manager_server.infrastructure.common import resolve_order_by
from manager_server.infrastructure.dev_mode import offline_dev_enabled
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, utc_now
from manager_server.models.instance_models import INSTANCE_INFO_TABLE_DEF
from manager_server.models.link_binding_models import INSTANCE_LINK_BINDING_TABLE_DEF
from manager_server.schemas.instance_schemas import (
    CreateInstanceBody,
    InstanceDetail,
    InstanceListQuery,
    InstanceSummary,
    InstanceUpdateBody,
)

logger = logging.getLogger(__name__)

_INSTANCE_TABLE = INSTANCE_INFO_TABLE_DEF.table_name
_LOG_MASKING_SEEDED_KEY = "log_masking_seeded"
# 只存在 instance_info.data 里，接口响应会剥掉。名称/命名空间下发瞬时失败后，
# 下次 Gateway 探活成功再补一次。4xx 不记，避免旧 Gateway 或单机没有该接口时被心跳打。
_CLUSTER_IDENTITY_PUSH_PENDING_KEY = "cluster_identity_push_pending"
# 历史曾写入 data JSON 的废弃字段；读写时剥离
_RETIRED_DATA_KEYS = (
    "user_web_host",
    "user_web_status",
    "user_web_last_alive",
    "gateway_web_http_host",
    "gateway_web_ws_host",
)

ServiceSide = Literal["gateway", "runtime"]

_DB_INSTANCE_SORT_FIELDS = frozenset({
    "cluster_name",
    "namespace",
    "gateway_status",
    "gateway_last_alive",
    "runtime_status",
    "runtime_last_alive",
    "updated_at",
})
_DEFAULT_INSTANCE_ORDER_BY: list[tuple[str, bool]] = [("updated_at", True)]

_MAX_JIUWENCLAW_ID_ATTEMPTS = 10
_JIUWENCLAW_ID_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,62}[A-Za-z0-9])?$")
_HOST_MAX_LEN = 512
_NAMESPACE_MAX_LEN = 64

# gateway_status / runtime_status 从这些状态切到 online 时触发全量配置下发
_GATEWAY_STATUS_NEEDS_FULL_SYNC = frozenset({"pending", "offline"})
_RUNTIME_STATUS_NEEDS_FULL_SYNC = frozenset({"pending", "offline"})


def _norm_namespace(value: str | None) -> str:
    text = str(value or "").strip()
    return (text[:_NAMESPACE_MAX_LEN] if text else "default")


def _norm_host(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip().rstrip("/")
    return text[:_HOST_MAX_LEN] if text else None


async def _find_config_host_conflict(
    handler: DBHandler,
    host: str,
    *,
    column: str,
    exclude_jiuwenclaw_id: str | None = None,
) -> Any | None:
    """若 host 已被其它实例同列 config_host 占用则返回冲突行。"""
    normalized = _norm_host(host)
    if not normalized:
        return None
    exclude = str(exclude_jiuwenclaw_id or "").strip() or None
    rows = await handler.list_records(
        _INSTANCE_TABLE,
        {column: normalized},
        limit=10,
        offset=0,
    )
    for row in rows:
        jid = str(getattr(row, "cluster_id", "") or "")
        if exclude and jid == exclude:
            continue
        return row
    return None


async def _assert_config_host_available(
    handler: DBHandler,
    host: str,
    *,
    column: str,
    exclude_jiuwenclaw_id: str | None = None,
) -> None:
    conflict = await _find_config_host_conflict(
        handler,
        host,
        column=column,
        exclude_jiuwenclaw_id=exclude_jiuwenclaw_id,
    )
    if conflict is not None:
        raise ValueError(
            f"{column} already in use by instance "
            f"{getattr(conflict, 'cluster_id', '')}"
        )


def _matches_instance_search(row: Any, query: str) -> bool:
    needle = query.strip().lower()
    if not needle:
        return True
    fields = [
        str(getattr(row, "cluster_id", "") or ""),
        str(getattr(row, "cluster_name", "") or ""),
        str(getattr(row, "gateway_status", "") or ""),
        str(getattr(row, "runtime_status", "") or ""),
        str(getattr(row, "namespace", "") or ""),
    ]
    return any(needle in field.lower() for field in fields)


def _instance_row_to_summary(row: Any) -> dict:
    summary = InstanceSummary(
        cluster_id=row.cluster_id,
        cluster_name=row.cluster_name,
        namespace=getattr(row, "namespace", None) or "default",
        space_id=row.space_id,
        gateway_host=str(getattr(row, "gateway_host", "") or ""),
        gateway_status=row.gateway_status,
        gateway_last_alive=iso_datetime(
            getattr(row, "gateway_last_alive", None)
        ),
        runtime_host=str(getattr(row, "runtime_host", "") or ""),
        runtime_status=row.runtime_status,
        runtime_last_alive=iso_datetime(
            getattr(row, "runtime_last_alive", None)
        ),
        created_at=iso_datetime(row.created_at),
        updated_at=iso_datetime(getattr(row, "updated_at", None)),
    )
    return summary.model_dump()


def _public_instance_data(data: Any) -> Any:
    """响应里不带下发重试标记，避免被前端整包写回。"""
    if not isinstance(data, dict) or _CLUSTER_IDENTITY_PUSH_PENDING_KEY not in data:
        return data
    public = {
        key: value
        for key, value in data.items()
        if key != _CLUSTER_IDENTITY_PUSH_PENDING_KEY
    }
    return public or None


def _instance_row_to_detail(row: Any) -> InstanceDetail:
    return InstanceDetail(
        **_instance_row_to_summary(row),
        description=row.description,
        data=_public_instance_data(row.data),
        created_by=row.created_by,
        updated_by=getattr(row, "updated_by", None),
    )


def _instance_data_dict(row: Any | None) -> dict[str, Any]:
    data = getattr(row, "data", None) if row is not None else None
    return dict(data) if isinstance(data, dict) else {}


def _cluster_identity_push_pending(row: Any | None) -> bool:
    return _instance_data_dict(row).get(_CLUSTER_IDENTITY_PUSH_PENDING_KEY) is True


def _cluster_identity_failure_is_transient(exc: BaseException) -> bool:
    """超时和 5xx 再试。4xx（含旧 Gateway / 单机没有该接口）不重试。"""
    text = str(exc)
    if "HTTP push failed" in text:
        return True
    matched = re.search(r"HTTP push rejected status=(\d+)", text)
    return bool(matched and matched.group(1).startswith("5"))


def _instance_data_for_store(incoming: Any, *, push_pending: bool) -> dict[str, Any] | None:
    """写入 data 时丢掉客户端带来的重试标记；已有的待推送状态由服务端保留。"""
    if isinstance(incoming, dict):
        cleaned = _strip_retired_data_keys(dict(incoming))
        cleaned.pop(_CLUSTER_IDENTITY_PUSH_PENDING_KEY, None)
    else:
        cleaned = {}
    if push_pending:
        cleaned[_CLUSTER_IDENTITY_PUSH_PENDING_KEY] = True
    return cleaned or None


def _strip_retired_data_keys(data: dict[str, Any]) -> dict[str, Any]:
    """剥离已废弃字段，避免继续滞留在 data JSON。"""
    cleaned = dict(data)
    for key in _RETIRED_DATA_KEYS:
        cleaned.pop(key, None)
    return cleaned


async def is_log_masking_seeded(handler: DBHandler, jiuwenclaw_id: str) -> bool:
    """``instance_info.data.log_masking_seeded`` 为真时表示 builtin 种子已执行过。"""
    jid = str(jiuwenclaw_id or "").strip()
    if not jid:
        return False
    row = await get_instance_row(handler, jid)
    return bool(_instance_data_dict(row).get(_LOG_MASKING_SEEDED_KEY))


async def create_instance_row(handler: DBHandler, row_data: dict[str, Any]) -> Any:
    now = utc_now()
    payload = dict(row_data)
    payload.setdefault("created_at", now)
    payload.setdefault("updated_at", now)
    payload.setdefault("namespace", "default")
    payload.setdefault("gateway_status", "pending")
    payload.setdefault("gateway_last_alive", None)
    payload.setdefault("runtime_status", "pending")
    payload.setdefault("runtime_last_alive", None)
    # 列暂时保留；业务不再写入时给默认值，避免 NOT NULL 插入失败
    payload.setdefault("user_web_host", "")
    payload.setdefault("user_web_status", "pending")
    payload.setdefault("user_web_last_alive", None)
    payload.setdefault("space_id", "default")
    try:
        return await handler.create(_INSTANCE_TABLE, payload)
    except IntegrityError as exc:
        # 查重与插入之间没有互斥。主键冲突是占用失败的最终判定。
        jiuwenclaw_id = str(payload.get("jiuwenclaw_id") or "")
        raise ValueError(f"jiuwenclaw_id already exists: {jiuwenclaw_id}") from exc


async def get_instance_row(handler: DBHandler, jiuwenclaw_id: str) -> Any | None:
    return await handler.get(_INSTANCE_TABLE, {"cluster_id": jiuwenclaw_id})


async def generate_unique_jiuwenclaw_id(handler: DBHandler) -> str:
    """生成 ``instance_info`` 中尚未占用的 ``cluster_id``。"""
    for _ in range(_MAX_JIUWENCLAW_ID_ATTEMPTS):
        jiuwenclaw_id = new_uuid4()
        if await get_instance_row(handler, jiuwenclaw_id) is None:
            return jiuwenclaw_id
    raise RuntimeError("failed to generate unique cluster_id after retries")


def normalize_requested_jiuwenclaw_id(raw: str) -> str:
    """创建时指定的集群 ID：1–64 位字母、数字、下划线或连字符。"""
    text = str(raw or "").strip()
    if not _JIUWENCLAW_ID_RE.fullmatch(text):
        raise ValueError(
            "jiuwenclaw_id must be 1-64 characters of letters, digits, '_' or '-'"
        )
    return text


async def resolve_jiuwenclaw_id(handler: DBHandler, requested: str | None) -> str:
    """创建实例用的 ID。传入则占用该值，不传则生成 UUID。"""
    text = str(requested or "").strip()
    if not text:
        return await generate_unique_jiuwenclaw_id(handler)
    jiuwenclaw_id = normalize_requested_jiuwenclaw_id(text)
    if await get_instance_row(handler, jiuwenclaw_id) is not None:
        raise ValueError(f"jiuwenclaw_id already exists: {jiuwenclaw_id}")
    return jiuwenclaw_id


async def bootstrap_gateway_log_masking(
    handler: DBHandler,
    jiuwenclaw_id: str,
) -> None:
    """Gateway 首次上线：MDB builtin 种子 + bulk push 到 GDB（``op=sync``）。"""
    jid = str(jiuwenclaw_id or "").strip()
    if not jid:
        return
    try:
        from manager_server.core.application_config.log_masking_rule import (
            push_log_masking_rules_sync_to_gateway,
            seed_builtin_log_masking_rules,
        )

        if not await is_log_masking_seeded(handler, jid):
            seeded = await seed_builtin_log_masking_rules(handler, jid)
            await merge_instance_data(handler, jid, {_LOG_MASKING_SEEDED_KEY: True})
            if seeded:
                logger.info(
                    "[Instance] seeded %d builtin log_masking_rule row(s) for %s",
                    seeded,
                    jid,
                )
            else:
                logger.info(
                    "[Instance] log_masking builtin seed completed for %s (no new rows)",
                    jid,
                )
        sync_ack = await push_log_masking_rules_sync_to_gateway(handler, jid)
        logger.info(
            "[Instance] log_masking_rule sync on gateway online jiuwenclaw_id=%s "
            "success=%s",
            jid,
            sync_ack.get("success_flag"),
        )
    except Exception:
        logger.warning(
            "[Instance] log_masking_rule bootstrap failed for %s",
            jid,
            exc_info=True,
        )


def _resolve_service_side(service_type: str | None) -> ServiceSide:
    st = str(service_type or "gateway").strip().lower()
    if st in ("", "gateway"):
        return "gateway"
    if st == "runtime":
        return "runtime"
    raise ValueError(f"unsupported service_type: {service_type!r}")


async def maybe_full_sync_gateway_on_online(
    handler: DBHandler,
    jiuwenclaw_id: str,
    *,
    previous_gateway_status: str | None,
) -> None:
    """``gateway_status`` 从 pending/offline → online 时全量下发配置。

    失败只记日志，不影响心跳 / 状态更新本身。
    """
    prev = str(previous_gateway_status or "").strip().lower()
    if prev not in _GATEWAY_STATUS_NEEDS_FULL_SYNC:
        return
    jid = str(jiuwenclaw_id or "").strip()
    if not jid:
        return

    from manager_server.manager_config_push.endpoint import require_gateway_endpoint
    from manager_server.core.instance.instance_data_lifecycle import (
        sync_data_to_gateway_on_register,
    )

    try:
        await require_gateway_endpoint(jid)
    except ValueError:
        logger.info(
            "[Instance] skip full sync on online: no gateway_host "
            "jiuwenclaw_id=%s prev_status=%s",
            jid,
            prev,
        )
        return
    try:
        await sync_data_to_gateway_on_register(handler, jid)
        logger.info(
            "[Instance] full sync after gateway online jiuwenclaw_id=%s "
            "prev_status=%s",
            jid,
            prev,
        )
    except Exception:
        logger.warning(
            "[Instance] full sync failed after gateway online jiuwenclaw_id=%s "
            "prev_status=%s",
            jid,
            prev,
            exc_info=True,
        )


async def maybe_full_sync_runtime_on_online(
    handler: DBHandler,
    jiuwenclaw_id: str,
    *,
    previous_runtime_status: str | None,
) -> None:
    """``runtime_status`` 从 pending/offline → online 时全量 ``config_sync``。

    与 Gateway 的 ``maybe_full_sync_gateway_on_online`` 对称：离线期间 Manager
    对服务配置模板的变更不会推到 Runtime，须在 Runtime 重新上线时补齐。

    失败只记日志，不影响探活 / 状态更新本身。
    """
    prev = str(previous_runtime_status or "").strip().lower()
    if prev not in _RUNTIME_STATUS_NEEDS_FULL_SYNC:
        return
    jid = str(jiuwenclaw_id or "").strip()
    if not jid:
        return

    from manager_server.core.instance_resource.runtime_config_sync import (
        sync_runtime_config,
    )

    try:
        result = await sync_runtime_config(handler, jid)
        if isinstance(result, dict) and result.get("skipped"):
            logger.info(
                "[Instance] skip runtime full sync on online: "
                "no runtime endpoint jiuwenclaw_id=%s prev_status=%s",
                jid,
                prev,
            )
            return
        logger.info(
            "[Instance] full sync after runtime online jiuwenclaw_id=%s "
            "prev_status=%s",
            jid,
            prev,
        )
    except Exception:
        logger.warning(
            "[Instance] full sync failed after runtime online jiuwenclaw_id=%s "
            "prev_status=%s",
            jid,
            prev,
            exc_info=True,
        )


async def apply_health_probe_result(
    handler: DBHandler,
    *,
    jiuwenclaw_id: str,
    service_type: str = "gateway",
    alive: bool,
) -> bool:
    """根据 Manager 主动探活结果更新对应侧 status / last_alive。

    - alive：置 online，刷新 last_alive；Gateway / Runtime 从 pending/offline → online
      时各自全量下发（Gateway → WS bootstrap；Runtime → config_sync）
    - 失败：仅当当前为 online 时置 offline；pending 保持不变
    """
    jid = str(jiuwenclaw_id or "").strip()
    if not jid:
        return False
    row = await get_instance_row(handler, jid)
    if row is None:
        return False
    side = _resolve_service_side(service_type)
    now = utc_now()

    status_key = f"{side}_status"
    prev_status = str(getattr(row, status_key, "") or "")

    if alive:
        updates: dict[str, Any] = {
            status_key: "online",
            f"{side}_last_alive": now,
            "updated_at": now,
            "updated_by": "health-probe",
        }
        await handler.update(_INSTANCE_TABLE, {"cluster_id": jid}, updates)
        if side == "gateway":
            await maybe_full_sync_gateway_on_online(
                handler,
                jid,
                previous_gateway_status=prev_status,
            )
            # 用探活开始时读到的行判断。状态更新不改 data，没有标记时不多读一次库。
            if _cluster_identity_push_pending(row):
                await _push_cluster_identity(handler, jid)
        elif side == "runtime":
            await maybe_full_sync_runtime_on_online(
                handler,
                jid,
                previous_runtime_status=prev_status,
            )
        return True

    if prev_status == "online":
        await handler.update(
            _INSTANCE_TABLE,
            {"cluster_id": jid},
            {
                status_key: "offline",
                "updated_at": now,
                "updated_by": "health-probe",
            },
        )
        return True
    return False


async def _write_cluster_identity_push_pending(
    handler: DBHandler,
    jiuwenclaw_id: str,
    *,
    pending: bool,
) -> None:
    """记下或清掉待推送标记。只改 data，不改 updated_at。失败只记日志。"""
    try:
        jid = str(jiuwenclaw_id or "").strip()
        if not jid:
            return
        row = await get_instance_row(handler, jid)
        if row is None:
            return
        data = _instance_data_dict(row)
        if (data.get(_CLUSTER_IDENTITY_PUSH_PENDING_KEY) is True) == pending:
            return
        if pending:
            data[_CLUSTER_IDENTITY_PUSH_PENDING_KEY] = True
        else:
            data.pop(_CLUSTER_IDENTITY_PUSH_PENDING_KEY, None)
        await handler.update(
            _INSTANCE_TABLE,
            {"jiuwenclaw_id": jid},
            {"data": data or None},
        )
    except Exception:
        logger.warning(
            "[Instance] cluster identity push marker update failed jiuwenclaw_id=%s",
            jiuwenclaw_id,
            exc_info=True,
        )


async def _push_cluster_identity(handler: DBHandler, jiuwenclaw_id: str) -> None:
    """名称或命名空间变更后补下发。失败只记日志，不回滚实例更新。

    超时或 5xx 留下待推送标记，下次 Gateway 探活成功再试。4xx 清掉标记，
    单机或旧 Gateway 没有该接口时不会被心跳反复调用。
    """
    try:
        from manager_server.core.instance.cluster_identity import (
            push_cluster_identity_to_gateway,
        )

        await push_cluster_identity_to_gateway(handler, jiuwenclaw_id)
    except Exception as exc:
        logger.warning(
            "[Instance] cluster identity push failed jiuwenclaw_id=%s",
            jiuwenclaw_id,
            exc_info=True,
        )
        await _write_cluster_identity_push_pending(
            handler,
            jiuwenclaw_id,
            pending=_cluster_identity_failure_is_transient(exc),
        )
        return
    await _write_cluster_identity_push_pending(
        handler, jiuwenclaw_id, pending=False
    )


async def mark_instance_offline(
    handler: DBHandler,
    jiuwenclaw_id: str,
    *,
    side: ServiceSide = "gateway",
) -> None:
    """将对应侧标记为 offline（探活失败时也可直接调用）。"""
    await apply_health_probe_result(
        handler,
        jiuwenclaw_id=jiuwenclaw_id,
        service_type=side,
        alive=False,
    )


async def list_instance_rows(
    handler: DBHandler,
    *,
    gateway_status: str | None = None,
    runtime_status: str | None = None,
    offset: int,
    limit: int,
    sort_by: str | None = None,
    sort_order: str | None = None,
) -> tuple[Sequence[Any], int]:
    filters: dict[str, Any] = {}
    if gateway_status:
        filters["gateway_status"] = gateway_status
    if runtime_status:
        filters["runtime_status"] = runtime_status
    total = await handler.count_records(_INSTANCE_TABLE, filters)
    db_sort = sort_by if sort_by in _DB_INSTANCE_SORT_FIELDS else None
    order_by = resolve_order_by(
        db_sort,
        sort_order,
        allowed_sort_fields=_DB_INSTANCE_SORT_FIELDS,
        default_order_by=_DEFAULT_INSTANCE_ORDER_BY,
    )
    rows = await handler.list_records(
        _INSTANCE_TABLE,
        filters,
        limit=limit,
        offset=offset,
        order_by=order_by,
    )
    return rows, int(total)


async def delete_instance_row(handler: DBHandler, jiuwenclaw_id: str) -> None:
    await handler.delete(
        INSTANCE_LINK_BINDING_TABLE_DEF.table_name,
        {"cluster_id": jiuwenclaw_id},
    )
    await handler.delete(_INSTANCE_TABLE, {"cluster_id": jiuwenclaw_id})
    from manager_server.security.keys import delete_instance_enc_pubkey

    await delete_instance_enc_pubkey(handler, jiuwenclaw_id)


async def merge_instance_data(
    handler: DBHandler, jiuwenclaw_id: str, patch: dict
) -> Any | None:
    """仅合并写入 ``instance_info.data`` JSON 列。"""
    row = await get_instance_row(handler, jiuwenclaw_id)
    if row is None:
        return None
    merged = _strip_retired_data_keys(dict(getattr(row, "data", None) or {}))
    merged.update(patch)
    merged = _strip_retired_data_keys(merged)
    now = utc_now()
    return await handler.update(
        _INSTANCE_TABLE,
        {"cluster_id": jiuwenclaw_id},
        {"data": merged, "updated_at": now, "updated_by": "system"},
    )


class InstanceService:
    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def create(self, body: CreateInstanceBody) -> dict:
        offline = offline_dev_enabled()
        jiuwenclaw_id = await resolve_jiuwenclaw_id(
            self._handler, body.cluster_id
        )
        gateway_host = _norm_host(body.gateway_host)
        runtime_host = _norm_host(body.runtime_host)
        if not gateway_host:
            raise ValueError("gateway_host is required")
        if not runtime_host:
            raise ValueError("runtime_host is required")
        await _assert_config_host_available(
            self._handler,
            gateway_host,
            column="gateway_host",
        )
        await _assert_config_host_available(
            self._handler,
            runtime_host,
            column="runtime_host",
        )
        data = _instance_data_for_store(body.data, push_pending=False)
        await require_config_hosts_reachable(
            gateway_host=gateway_host,
            runtime_host=runtime_host if runtime_probe_enabled() else None,
        )
        namespace = _norm_namespace(body.namespace)
        row_data = {
            "cluster_id": jiuwenclaw_id,
            "cluster_name": body.cluster_name.strip(),
            "description": body.description,
            "namespace": namespace,
            "gateway_host": gateway_host,
            "gateway_status": "pending",
            "runtime_host": runtime_host,
            "runtime_status": "pending",
            "data": data,
            "space_id": (body.space_id or "default").strip() or "default",
            "created_by": (body.created_by or "system").strip() or "system",
            "updated_by": (body.created_by or "system").strip() or "system",
        }
        row = await create_instance_row(self._handler, row_data)

        if gateway_host and not offline:
            # 创建时已探活成功：立即置 online（不等待周期扫描）
            await apply_health_probe_result(
                self._handler,
                jiuwenclaw_id=jiuwenclaw_id,
                service_type="gateway",
                alive=True,
            )
            row = await get_instance_row(self._handler, jiuwenclaw_id) or row

        if runtime_probe_enabled() and runtime_host and not offline:
            from manager_server.core.instance.runtime_identity import (
                fetch_runtime_identity_from_health,
            )

            try:
                # 仅校验 Runtime 可达
                await fetch_runtime_identity_from_health(runtime_host)
            except ValueError:
                await delete_instance_row(self._handler, jiuwenclaw_id)
                raise
            await apply_health_probe_result(
                self._handler,
                jiuwenclaw_id=jiuwenclaw_id,
                service_type="runtime",
                alive=True,
            )
            row = await get_instance_row(self._handler, jiuwenclaw_id) or row

        return {
            "cluster_id": jiuwenclaw_id,
            "namespace": getattr(row, "namespace", namespace),
            "gateway_host": getattr(row, "gateway_host", gateway_host),
            "gateway_status": getattr(row, "gateway_status", "pending"),
            "runtime_host": getattr(row, "runtime_host", runtime_host),
            "runtime_status": getattr(row, "runtime_status", "pending"),
        }

    async def list_instances(self, query: InstanceListQuery) -> dict:
        page = max(query.page, 1)
        page_size = min(max(query.page_size, 1), 200)
        search_query = (query.search or "").strip()
        sort_by = str(query.sort_by or "").strip() or None
        # 兼容旧排序字段名
        if sort_by == "jiuwenclaw_name":
            sort_by = "cluster_name"
        needs_memory = bool(search_query)

        filters: dict[str, Any] = {}
        if query.gateway_status:
            filters["gateway_status"] = query.gateway_status
        if query.runtime_status:
            filters["runtime_status"] = query.runtime_status

        if needs_memory:
            order_by = resolve_order_by(
                sort_by if sort_by in _DB_INSTANCE_SORT_FIELDS else None,
                query.sort_order,
                allowed_sort_fields=_DB_INSTANCE_SORT_FIELDS,
                default_order_by=_DEFAULT_INSTANCE_ORDER_BY,
            )
            rows = list(
                await self._handler.list_records(
                    _INSTANCE_TABLE,
                    filters,
                    limit=10_000,
                    offset=0,
                    order_by=order_by,
                )
            )
            if search_query:
                rows = [r for r in rows if _matches_instance_search(r, search_query)]
            total = len(rows)
            offset = (page - 1) * page_size
            page_rows = rows[offset: offset + page_size]
            return {
                "items": [_instance_row_to_summary(r) for r in page_rows],
                "total": total,
                "page": page,
                "page_size": page_size,
            }

        offset = (page - 1) * page_size
        rows, total = await list_instance_rows(
            self._handler,
            gateway_status=query.gateway_status,
            runtime_status=query.runtime_status,
            offset=offset,
            limit=page_size,
            sort_by=sort_by,
            sort_order=query.sort_order,
        )
        return {
            "items": [_instance_row_to_summary(r) for r in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def get(self, jiuwenclaw_id: str) -> InstanceDetail | None:
        row = await get_instance_row(self._handler, jiuwenclaw_id)
        if row is None:
            return None
        return _instance_row_to_detail(row)

    async def delete(self, jiuwenclaw_id: str) -> bool:
        from manager_server.core.instance.instance_data_lifecycle import (
            purge_instance_all_data,
        )

        row = await get_instance_row(self._handler, jiuwenclaw_id)
        if row is None:
            return False
        try:
            await purge_instance_all_data(self._handler, jiuwenclaw_id)
        except Exception:
            logger.warning(
                "[Instance] purge instance data failed for %s",
                jiuwenclaw_id,
                exc_info=True,
            )
        await delete_instance_row(self._handler, jiuwenclaw_id)
        return True

    async def update(
        self, jiuwenclaw_id: str, body: InstanceUpdateBody
    ) -> InstanceDetail | None:
        jid = str(jiuwenclaw_id or "").strip()
        if not jid:
            raise ValueError("cluster_id is required")
        updates = body.model_dump(exclude_unset=True)
        # 兼容旧请求体键名
        if "jiuwenclaw_name" in updates:
            updates["cluster_name"] = updates.pop("jiuwenclaw_name")
        if not updates:
            return await self.get(jid)
        row = await get_instance_row(self._handler, jid)
        if row is None:
            return None

        strip_fields = (
            "cluster_name",
            "description",
            "namespace",
            "space_id",
            "updated_by",
        )
        for field in strip_fields:
            if field in updates and updates[field] is not None:
                updates[field] = str(updates[field]).strip()
        if "namespace" in updates and updates["namespace"] is not None:
            updates["namespace"] = _norm_namespace(updates["namespace"])
        if "gateway_host" in updates:
            updates["gateway_host"] = _norm_host(updates["gateway_host"])
        if "runtime_host" in updates:
            updates["runtime_host"] = _norm_host(updates["runtime_host"])
        if "data" in updates:
            updates["data"] = _instance_data_for_store(
                updates["data"],
                push_pending=_cluster_identity_push_pending(row),
            )

        if "gateway_host" in updates:
            gateway_host = updates["gateway_host"]
            if gateway_host and _norm_host(
                getattr(row, "gateway_host", None)
            ) != gateway_host:
                await _assert_config_host_available(
                    self._handler,
                    gateway_host,
                    column="gateway_host",
                    exclude_jiuwenclaw_id=jid,
                )
        if "runtime_host" in updates:
            runtime_host = updates["runtime_host"]
            if runtime_host and _norm_host(
                getattr(row, "runtime_host", None)
            ) != runtime_host:
                await _assert_config_host_available(
                    self._handler,
                    runtime_host,
                    column="runtime_host",
                    exclude_jiuwenclaw_id=jid,
                )

        await require_config_hosts_reachable(
            gateway_host=(
                updates["gateway_host"]
                if "gateway_host" in updates
                else None
            ),
            runtime_host=(
                updates["runtime_host"]
                if runtime_probe_enabled() and "runtime_host" in updates
                else None
            ),
        )

        updates["updated_at"] = utc_now()
        if not updates.get("updated_by"):
            updates["updated_by"] = "api"
        if await self._handler.update(
            _INSTANCE_TABLE, {"cluster_id": jid}, updates
        ) is None:
            return None
        if "jiuwenclaw_name" in updates or "namespace" in updates:
            await _push_cluster_identity(self._handler, jid)
        return await self.get(jid)
