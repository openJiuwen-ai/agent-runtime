"""实例资源 API：instance_agent_resource / instance_service_resource。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.config_version.cluster_draft_ops import draft_ops
from manager_server.core.config_version.draft_scope import require_user_id, wants_config_draft
from manager_server.core.instance_resource import InstanceAgentResourceService, InstanceServiceResourceService
from manager_server.infrastructure.db import get_db_handler
from manager_server.routers.auth_guards import CurrentUser
from manager_server.infrastructure.errors import AppError, ErrorCodes
from manager_server.infrastructure.cluster_id import validate_cluster_id
from manager_server.schemas.common_schemas import ResponseModel
from manager_server.schemas.instance_resource_schemas import (
    CreateInstanceAgentResourceBody,
    CreateInstanceServiceResourceBody,
    ListInstanceAgentResourcesQuery,
    ListInstanceServiceResourcesQuery,
    UpdateInstanceAgentResourceBody,
    UpdateInstanceServiceResourceBody,
)

_Handler = Annotated[DBHandler, Depends(get_db_handler)]

instance_resource_router = APIRouter()


def _ok(data: Any = None) -> ResponseModel:
    return ResponseModel(code=200, message="success", data=data)


async def _jid(handler: DBHandler, cluster_id: str) -> str:
    try:
        return await validate_cluster_id(handler, cluster_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


def _map_write_error(exc: Exception) -> Exception:
    """将通用异常映射为 HTTP/AppError；``AppError`` 原样上抛由全局 handler 本地化。"""
    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@instance_resource_router.get("/instances/{cluster_id}/agent-resources", response_model=ResponseModel)
async def list_instance_agent_resources(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: _Handler,
    q: Annotated[ListInstanceAgentResourcesQuery, Depends()],
):
    jid = await _jid(handler, cluster_id)
    if wants_config_draft(request):
        return _ok(
            await draft_ops(handler, jid, require_user_id(user)).list_resources(
                False,
                page=q.page,
                page_size=q.page_size,
                search=q.search,
                enabled=q.enabled,
                sort_by=q.sort_by,
                sort_order=q.sort_order,
            )
        )
    return _ok(
        {
            **await InstanceAgentResourceService(handler).list_instance_agent_resources(
                jid,
                page=q.page,
                page_size=q.page_size,
                search=q.search,
                enabled=q.enabled,
                sort_by=q.sort_by,
                sort_order=q.sort_order,
            )
        }
    )


@instance_resource_router.post("/instances/{cluster_id}/agent-resources", response_model=ResponseModel)
async def create_instance_agent_resource(
    cluster_id: str,
    body: CreateInstanceAgentResourceBody,
    request: Request,
    user: CurrentUser,
    handler: _Handler,
):
    jid = await _jid(handler, cluster_id)
    try:
        if wants_config_draft(request):
            items = await draft_ops(handler, jid, require_user_id(user)).write_resource(
                False, body.ref_template_id, body.match_exprs,
                resource_id=body.resource_id,
                resource_name=body.resource_name, resource_desc=body.resource_desc,
                granted_by=None, enabled=body.enabled,
                expires_at=body.expires_at, data=body.data,
                ref_version=body.ref_version,
            )
        else:
            items = await InstanceAgentResourceService(handler).create_resource(
                jid, body.ref_template_id, body.match_exprs,
                resource_id=body.resource_id,
                resource_name=body.resource_name, resource_desc=body.resource_desc,
                granted_by=None, enabled=body.enabled,
                expires_at=body.expires_at, data=body.data,
                ref_version=body.ref_version,
            )
        return _ok({"items": items})
    except (AppError, ValueError, LookupError) as e:
        raise _map_write_error(e) from e


@instance_resource_router.patch(
    "/instances/{cluster_id}/agent-resources/{resource_id}",
    response_model=ResponseModel,
)
async def update_instance_agent_resource(
    cluster_id: str,
    resource_id: str,
    body: UpdateInstanceAgentResourceBody,
    request: Request,
    user: CurrentUser,
    handler: _Handler,
):
    jid = await _jid(handler, cluster_id)
    try:
        if wants_config_draft(request):
            snapshots = await draft_ops(handler, jid, require_user_id(user)).working_snapshots()
            existing = next(
                (
                    item
                    for item in snapshots.get("agent_resource_snapshot") or []
                    if isinstance(item, dict) and str(item.get("resource_id") or "") == resource_id
                ),
                None,
            )
            if existing is None:
                raise LookupError(f"instance agent resource not found: {resource_id}")
            items = await draft_ops(handler, jid, require_user_id(user)).write_resource(
                False,
                (body.ref_template_id or existing.get("ref_template_id")),
                body.match_exprs,
                resource_id=resource_id,
                resource_name=body.resource_name, resource_desc=body.resource_desc,
                granted_by=None, enabled=body.enabled,
                expires_at=body.expires_at, data=body.data,
                ref_version=body.ref_version,
                update=True,
            )
        else:
            items = await InstanceAgentResourceService(handler).update_resource(
                jid, resource_id, body.match_exprs,
                ref_template_id=body.ref_template_id,
                resource_name=body.resource_name, resource_desc=body.resource_desc,
                granted_by=None, enabled=body.enabled,
                expires_at=body.expires_at, data=body.data,
                ref_version=body.ref_version,
            )
        return _ok({"items": items})
    except (AppError, ValueError, LookupError) as e:
        raise _map_write_error(e) from e


@instance_resource_router.delete(
    "/instances/{cluster_id}/agent-resources/{resource_id}",
    response_model=ResponseModel,
)
async def remove_instance_agent_resource(
    cluster_id: str, resource_id: str, request: Request, user: CurrentUser, handler: _Handler
):
    jid = await _jid(handler, cluster_id)
    if wants_config_draft(request):
        removed = await draft_ops(handler, jid, require_user_id(user)).remove_resource(False, resource_id)
    else:
        removed = await InstanceAgentResourceService(handler).remove_resource(jid, resource_id)
    if not removed:
        raise AppError(
            ErrorCodes.INSTANCE_AGENT_RESOURCE_NOT_FOUND,
            status_code=404,
            resource_id=resource_id,
        )
    return _ok({"removed": True})


@instance_resource_router.get("/instances/{cluster_id}/service-resources", response_model=ResponseModel)
async def list_instance_service_resources(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: _Handler,
    q: Annotated[ListInstanceServiceResourcesQuery, Depends()],
):
    jid = await _jid(handler, cluster_id)
    if wants_config_draft(request):
        return _ok(
            await draft_ops(handler, jid, require_user_id(user)).list_resources(
                True,
                page=q.page,
                page_size=q.page_size,
                search=q.search,
                enabled=q.enabled,
                sort_by=q.sort_by,
                sort_order=q.sort_order,
            )
        )
    return _ok(
        {
            **await InstanceServiceResourceService(handler).list_instance_resources(
                jid,
                page=q.page,
                page_size=q.page_size,
                search=q.search,
                enabled=q.enabled,
                sort_by=q.sort_by,
                sort_order=q.sort_order,
            )
        }
    )


@instance_resource_router.post("/instances/{cluster_id}/service-resources", response_model=ResponseModel)
async def create_instance_service_resource(
    cluster_id: str,
    body: CreateInstanceServiceResourceBody,
    request: Request,
    user: CurrentUser,
    handler: _Handler,
):
    jid = await _jid(handler, cluster_id)
    try:
        if wants_config_draft(request):
            items = await draft_ops(handler, jid, require_user_id(user)).write_resource(
                True, body.ref_template_id, body.match_exprs,
                resource_id=body.resource_id,
                resource_name=body.resource_name, resource_desc=body.resource_desc,
                priority=body.priority, granted_by=None,
                enabled=body.enabled, expires_at=body.expires_at, data=body.data,
                ref_version=body.ref_version,
            )
        else:
            items = await InstanceServiceResourceService(handler).create_resource(
                jid, body.ref_template_id, body.match_exprs,
                resource_id=body.resource_id,
                resource_name=body.resource_name, resource_desc=body.resource_desc,
                priority=body.priority, granted_by=None,
                enabled=body.enabled, expires_at=body.expires_at, data=body.data,
                ref_version=body.ref_version,
            )
        return _ok({"items": items})
    except (AppError, ValueError, LookupError) as e:
        raise _map_write_error(e) from e


@instance_resource_router.patch(
    "/instances/{cluster_id}/service-resources/{resource_id}",
    response_model=ResponseModel,
)
async def update_instance_service_resource(
    cluster_id: str,
    resource_id: str,
    body: UpdateInstanceServiceResourceBody,
    request: Request,
    user: CurrentUser,
    handler: _Handler,
):
    jid = await _jid(handler, cluster_id)
    try:
        if wants_config_draft(request):
            snapshots = await draft_ops(handler, jid, require_user_id(user)).working_snapshots()
            existing = next(
                (
                    item
                    for item in snapshots.get("runtime_resource_snapshot") or []
                    if isinstance(item, dict) and str(item.get("resource_id") or "") == resource_id
                ),
                None,
            )
            if existing is None:
                raise LookupError(f"instance service resource not found: {resource_id}")
            items = await draft_ops(handler, jid, require_user_id(user)).write_resource(
                True,
                (body.ref_template_id or existing.get("ref_template_id")),
                body.match_exprs,
                resource_id=resource_id,
                resource_name=body.resource_name, resource_desc=body.resource_desc,
                priority=body.priority, granted_by=None,
                enabled=body.enabled, expires_at=body.expires_at, data=body.data,
                ref_version=body.ref_version,
                update=True,
            )
        else:
            items = await InstanceServiceResourceService(handler).update_resource(
                jid, resource_id, body.match_exprs,
                ref_template_id=body.ref_template_id,
                resource_name=body.resource_name, resource_desc=body.resource_desc,
                priority=body.priority, granted_by=None,
                enabled=body.enabled, expires_at=body.expires_at, data=body.data,
                ref_version=body.ref_version,
            )
        return _ok({"items": items})
    except (AppError, ValueError, LookupError) as e:
        raise _map_write_error(e) from e


@instance_resource_router.delete(
    "/instances/{cluster_id}/service-resources/{resource_id}",
    response_model=ResponseModel,
)
async def remove_instance_service_resource(
    cluster_id: str, resource_id: str, request: Request, user: CurrentUser, handler: _Handler
):
    jid = await _jid(handler, cluster_id)
    try:
        if wants_config_draft(request):
            removed = await draft_ops(handler, jid, require_user_id(user)).remove_resource(True, resource_id)
        else:
            removed = await InstanceServiceResourceService(handler).remove_resource(jid, resource_id)
    except (AppError, ValueError) as e:
        raise _map_write_error(e) from e
    if not removed:
        raise AppError(
            ErrorCodes.INSTANCE_SERVICE_RESOURCE_NOT_FOUND,
            status_code=404,
            resource_id=resource_id,
        )
    return _ok({"removed": True})
