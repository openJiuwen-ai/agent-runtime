"""实例管理 API（路径与设计文档 4.1 对齐）。

Gateway / Runtime 存活由 Manager 周期探活 ``*_config_host`` 健康检查确认。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.config_version.cluster_draft_ops import draft_ops
from manager_server.core.config_version.draft_scope import require_user_id, wants_config_draft
from manager_server.core.instance import InstanceService, get_instance_row
from manager_server.core.instance.component_status import build_component_status
from manager_server.core.instance.link_binding_service import (
    InstanceLinkBindingService,
    LinkBindingConflict,
)
from manager_server.core.instance.pod_status_cache import (
    get_pod_status_snapshot,
)
from manager_server.infrastructure.db import get_db_handler
from manager_server.routers.auth_guards import AdminUser, CurrentUser
from manager_server.schedulers.heartbeat_scanner import scan_instance_health_once
from manager_server.schemas.common_schemas import ResponseModel
from manager_server.schemas.instance_schemas import (
    CreateInstanceBody,
    InstanceListQuery,
    InstanceUpdateBody,
)
from manager_server.schemas.link_binding_schemas import LinkBindingCreateBody

instance_router = APIRouter()


def _svc(handler: DBHandler) -> InstanceService:
    return InstanceService(handler)


def _link_svc(handler: DBHandler) -> InstanceLinkBindingService:
    return InstanceLinkBindingService(handler)


def _request_volume_value(bv: dict, key: str, legacy_key: str | None = None) -> int:
    value = bv.get(key)
    if value is None and legacy_key is not None:
        value = bv.get(legacy_key)
    return int(value or 0)


def _normalize_request_volume(bv: dict) -> dict:
    return {
        "gateway_queued": _request_volume_value(bv, "gateway_queued"),
        "gateway_running": _request_volume_value(bv, "gateway_running"),
        "service_manager_queued": _request_volume_value(bv, "service_manager_queued", "sm_queued"),
        "service_manager_routing": _request_volume_value(
            bv, "service_manager_routing", "sm_routing"
        ),
        "service_manager_running": _request_volume_value(
            bv, "service_manager_running", "sm_running"
        ),
        "requests_started_total": _request_volume_value(bv, "requests_started_total"),
        "requests_finished_total": _request_volume_value(bv, "requests_finished_total"),
        "pods_in_use": _request_volume_value(bv, "pods_in_use"),
        "pods_idle": _request_volume_value(bv, "pods_idle"),
    }


def _build_request_volume_summary(bv: dict) -> dict:
    queued_requests = _request_volume_value(bv, "gateway_queued") + _request_volume_value(
        bv, "service_manager_queued", "sm_queued"
    )
    running_requests = _request_volume_value(
        bv, "service_manager_running", "sm_running"
    ) or _request_volume_value(bv, "gateway_running")
    return {
        "queued_requests": queued_requests,
        "running_requests": running_requests,
        "finished_requests": _request_volume_value(bv, "requests_finished_total"),
        "active_pods": _request_volume_value(bv, "pods_in_use"),
        "idle_pods": _request_volume_value(bv, "pods_idle"),
    }


@instance_router.post("/", response_model=ResponseModel)
async def create_instance(
    body: CreateInstanceBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@instance_router.get("/", response_model=ResponseModel)
async def list_instances(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[InstanceListQuery, Query()],
):
    svc = _svc(handler)
    data = await svc.list_instances(query)
    return ResponseModel(code=200, message="success", data=data)


@instance_router.post("/health-probe", response_model=ResponseModel)
async def probe_instance_health(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    cluster_id: Annotated[str | None, Query()] = None,
):
    """Probe Gateway / Runtime now. Omit cluster_id to scan every instance."""
    jid = str(cluster_id or "").strip() or None
    if jid and await get_instance_row(handler, jid) is None:
        raise HTTPException(status_code=404, detail=f"instance not found: {jid}")
    stats = await scan_instance_health_once(handler, cluster_id=jid)
    return ResponseModel(code=200, message="success", data=stats)


@instance_router.patch("/{cluster_id}", response_model=ResponseModel)
async def update_instance(
    cluster_id: str,
    body: InstanceUpdateBody,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        try:
            data = await draft_ops(handler, cluster_id, require_user_id(user)).patch_instance(
                body.model_dump(exclude_unset=True)
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ResponseModel(code=200, message="success", data=data)
    svc = _svc(handler)
    try:
        row = await svc.update(cluster_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="instance not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@instance_router.get("/{cluster_id}", response_model=ResponseModel)
async def get_instance(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        try:
            data = await draft_ops(handler, cluster_id, require_user_id(user)).get_instance()
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return ResponseModel(code=200, message="success", data=data)
    svc = _svc(handler)
    row = await svc.get(cluster_id)
    if row is None:
        raise HTTPException(status_code=404, detail="instance not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@instance_router.delete("/{cluster_id}", response_model=ResponseModel)
async def delete_instance(
    cluster_id: str,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    force: bool = Query(False),
):
    _ = force  # 预留：后续对接 K8S 强制回收等
    svc = _svc(handler)
    ok = await svc.delete(cluster_id)
    if not ok:
        raise HTTPException(status_code=404, detail="instance not found")
    return ResponseModel(code=200, message="success", data={"deleted": True})


@instance_router.put("/{cluster_id}/link-binding", response_model=ResponseModel)
async def bind_instance_link(
    cluster_id: str,
    body: LinkBindingCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    admin: AdminUser,
):
    """建立当前有效的 Gateway ↔ Runtime 绑定；完全相同请求幂等。"""
    _ = admin
    try:
        binding = await _link_svc(handler).bind(cluster_id, body)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LinkBindingConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=binding.model_dump())


@instance_router.get("/{cluster_id}/link-binding", response_model=ResponseModel)
async def get_instance_link_binding(
    cluster_id: str,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    admin: AdminUser,
):
    _ = admin
    binding = await _link_svc(handler).get(cluster_id)
    if binding is None:
        raise HTTPException(status_code=404, detail="link binding not found")
    return ResponseModel(code=200, message="success", data=binding.model_dump())


@instance_router.delete("/{cluster_id}/link-binding", response_model=ResponseModel)
async def unbind_instance_link(
    cluster_id: str,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    admin: AdminUser,
    updated_by: str = Query("system", min_length=1, max_length=64),
):
    _ = admin
    try:
        binding, rotation_required = await _link_svc(handler).unbind(
            cluster_id, updated_by=updated_by
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LinkBindingConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ResponseModel(
        code=200,
        message="success",
        data={
            **binding.model_dump(),
            "rotation_required": rotation_required,
        },
    )


@instance_router.get("/{cluster_id}/component-status", response_model=ResponseModel)
async def get_instance_component_status(
    cluster_id: str,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    """组件连接状态 + 命名空间内 Gateway/Runtime/AgentServer Pod 与 CPU/内存用量。"""
    data = await build_component_status(handler, cluster_id=cluster_id)
    if data is None:
        raise HTTPException(status_code=404, detail="instance not found")
    return ResponseModel(code=200, message="success", data=data)


@instance_router.get("/{cluster_id}/pods", response_model=ResponseModel)
async def get_instance_pods(
    cluster_id: str,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    include_metrics: bool = Query(False, description="是否包含 CPU/Memory 使用率"),
):
    """获取指定集群实例的所有 Pod 状态。

    Args:
        cluster_id: 集群实例 ID（即 gateway_id）
        include_metrics: 是否包含 CPU/Memory 使用率

    Returns:
        {
            "code": 200,
            "message": "success",
            "data": {
                "total": 5,
                "running": 4,
                "failed": 1,
                "pods": [...]
            }
        }
    """
    svc = _svc(handler)
    instance = await svc.get(cluster_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="instance not found")

    # 2. 读取 Gateway 上报的最近一次 Pod 状态快照（当前无写入路径时返回空）
    pod_data = get_pod_status_snapshot(cluster_id)
    if pod_data is None:
        pod_data = {
            "source": "no_snapshot",
            "stale": True,
            "snapshot_age_seconds": None,
            "cluster_id": cluster_id,
            "namespace": getattr(instance, "namespace", None) or "default",
            "total": 0,
            "running": 0,
            "failed": 0,
            "pods": [],
        }
    pod_data["include_metrics_requested"] = include_metrics
    return ResponseModel(code=200, message="success", data=pod_data)


@instance_router.get("/{cluster_id}/request-volume", response_model=ResponseModel)
async def get_instance_request_volume(
    cluster_id: str,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    """获取指定 Gateway 实例的业务量统计（排队中 / 运行中消息数）。

    数据来源：Gateway 上报的 Pod 状态快照（含 request_volume 字段）。
    stale=true 表示快照已超过 90 秒未更新。
    """
    svc = _svc(handler)
    instance = await svc.get(cluster_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="instance not found")

    snapshot = get_pod_status_snapshot(cluster_id)
    if snapshot is None:
        return ResponseModel(
            code=200,
            message="success",
            data={
                "cluster_id": cluster_id,
                "snapshot_time": None,
                "stale": True,
                "request_volume": None,
                "summary": None,
            },
        )

    bv = snapshot.get("request_volume")
    summary = None
    if isinstance(bv, dict):
        bv = _normalize_request_volume(bv)
        summary = _build_request_volume_summary(bv)

    return ResponseModel(
        code=200,
        message="success",
        data={
            "cluster_id": cluster_id,
            "snapshot_time": snapshot.get("snapshot_time"),
            "snapshot_age_seconds": snapshot.get("snapshot_age_seconds"),
            "stale": snapshot.get("stale", True),
            "request_volume": bv,
            "summary": summary,
        },
    )
