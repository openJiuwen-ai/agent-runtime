"""配置版本管理 API：模板草稿/版本，集群草稿/版本/下发。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.config_version.cluster_version_service import (
    ClusterConfigVersionService,
)
from manager_server.core.config_version.common import ConfigVersionError
from manager_server.core.config_version.template_version_service import TemplateVersionService
from manager_server.infrastructure.cluster_id import validate_cluster_id
from manager_server.infrastructure.db import get_db_handler
from manager_server.models.config_version_models import (
    TEMPLATE_TYPE_AGENT,
    TEMPLATE_TYPE_SERVICE,
)
from manager_server.routers.auth_guards import CurrentUser
from manager_server.schemas.common_schemas import ResponseModel
from manager_server.schemas.config_version_schemas import (
    PublishConfigVersionBody,
    SaveClusterDraftBody,
    SaveTemplateDraftBody,
)

config_version_router = APIRouter()
_Handler = Annotated[DBHandler, Depends(get_db_handler)]


def _ok(data: Any = None) -> ResponseModel:
    return ResponseModel(code=200, message="success", data=data)


def _user_id(user: Any) -> str:
    user_id = str(getattr(user, "user_id", "") or "").strip()
    if not user_id:
        raise HTTPException(status_code=401, detail="unauthorized")
    return user_id


def _map_error(exc: Exception) -> Exception:
    if isinstance(exc, ConfigVersionError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    return exc


async def _jid(handler: DBHandler, cluster_id: str) -> str:
    try:
        return await validate_cluster_id(handler, cluster_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _register_template_routes(path_kind: str) -> None:
    kind = (
        TEMPLATE_TYPE_AGENT
        if path_kind == "agent-templates"
        else TEMPLATE_TYPE_SERVICE
    )

    @config_version_router.get(
        f"/{path_kind}/{{template_id}}/versions/head",
        response_model=ResponseModel,
    )
    async def get_template_version_head(
        template_id: str, handler: _Handler, user: CurrentUser
    ):
        try:
            return _ok(
                await TemplateVersionService(handler).head(
                    kind, template_id, _user_id(user)
                )
            )
        except Exception as exc:
            raise _map_error(exc) from exc

    @config_version_router.get(
        f"/{path_kind}/{{template_id}}/draft",
        response_model=ResponseModel,
    )
    async def get_template_draft(template_id: str, handler: _Handler, user: CurrentUser):
        draft = await TemplateVersionService(handler).get_draft(
            kind, template_id, _user_id(user)
        )
        return _ok(draft)

    @config_version_router.put(
        f"/{path_kind}/{{template_id}}/draft",
        response_model=ResponseModel,
    )
    async def save_template_draft(
        template_id: str,
        body: SaveTemplateDraftBody,
        handler: _Handler,
        user: CurrentUser,
    ):
        try:
            draft = await TemplateVersionService(handler).save_draft(
                kind,
                template_id,
                _user_id(user),
                ref_snapshot=body.ref_snapshot,
                data=body.data,
            )
            return _ok(draft)
        except Exception as exc:
            raise _map_error(exc) from exc

    @config_version_router.delete(
        f"/{path_kind}/{{template_id}}/draft",
        response_model=ResponseModel,
    )
    async def delete_template_draft(
        template_id: str, handler: _Handler, user: CurrentUser
    ):
        removed = await TemplateVersionService(handler).delete_draft(
            kind, template_id, _user_id(user)
        )
        return _ok({"removed": removed})

    @config_version_router.get(
        f"/{path_kind}/{{template_id}}/versions",
        response_model=ResponseModel,
    )
    async def list_template_versions(template_id: str, handler: _Handler):
        items = await TemplateVersionService(handler).list_versions(kind, template_id)
        return _ok({"items": items})

    @config_version_router.post(
        f"/{path_kind}/{{template_id}}/versions",
        response_model=ResponseModel,
    )
    async def publish_template_version(
        template_id: str,
        body: PublishConfigVersionBody,
        handler: _Handler,
        user: CurrentUser,
    ):
        try:
            created = await TemplateVersionService(handler).publish(
                kind,
                template_id,
                _user_id(user),
                version=body.version,
                description=body.description,
            )
            return _ok(created)
        except Exception as exc:
            raise _map_error(exc) from exc

    @config_version_router.get(
        f"/{path_kind}/{{template_id}}/versions/{{version}}",
        response_model=ResponseModel,
    )
    async def get_template_version(template_id: str, version: str, handler: _Handler):
        row = await TemplateVersionService(handler).get_version(kind, template_id, version)
        if row is None:
            raise HTTPException(status_code=404, detail="template version not found")
        return _ok(row)

    @config_version_router.delete(
        f"/{path_kind}/{{template_id}}/versions/{{version}}",
        response_model=ResponseModel,
    )
    async def delete_template_version(template_id: str, version: str, handler: _Handler):
        try:
            await TemplateVersionService(handler).delete_version(kind, template_id, version)
            return _ok({"removed": True})
        except Exception as exc:
            raise _map_error(exc) from exc


_register_template_routes("agent-templates")
_register_template_routes("service-config-templates")


@config_version_router.get(
    "/instances/{cluster_id}/config/versions/head",
    response_model=ResponseModel,
)
async def get_cluster_version_head(cluster_id: str, handler: _Handler, user: CurrentUser):
    jid = await _jid(handler, cluster_id)
    return _ok(await ClusterConfigVersionService(handler).head(jid, _user_id(user)))


@config_version_router.get(
    "/instances/{cluster_id}/config/draft",
    response_model=ResponseModel,
)
async def get_cluster_draft(cluster_id: str, handler: _Handler, user: CurrentUser):
    jid = await _jid(handler, cluster_id)
    return _ok(await ClusterConfigVersionService(handler).get_draft(jid, _user_id(user)))


@config_version_router.put(
    "/instances/{cluster_id}/config/draft",
    response_model=ResponseModel,
)
async def save_cluster_draft(
    cluster_id: str,
    body: SaveClusterDraftBody,
    handler: _Handler,
    user: CurrentUser,
):
    jid = await _jid(handler, cluster_id)
    snapshots = body.model_dump(exclude_unset=True)
    data = snapshots.pop("data", None)
    try:
        draft = await ClusterConfigVersionService(handler).save_draft(
            jid,
            _user_id(user),
            snapshots=snapshots or None,
            data=data,
        )
        return _ok(draft)
    except Exception as exc:
        raise _map_error(exc) from exc


@config_version_router.delete(
    "/instances/{cluster_id}/config/draft",
    response_model=ResponseModel,
)
async def delete_cluster_draft(cluster_id: str, handler: _Handler, user: CurrentUser):
    jid = await _jid(handler, cluster_id)
    removed = await ClusterConfigVersionService(handler).delete_draft(jid, _user_id(user))
    return _ok({"removed": removed})


@config_version_router.get(
    "/instances/{cluster_id}/config/versions",
    response_model=ResponseModel,
)
async def list_cluster_versions(cluster_id: str, handler: _Handler):
    jid = await _jid(handler, cluster_id)
    items = await ClusterConfigVersionService(handler).list_versions(jid)
    return _ok({"items": items})


@config_version_router.post(
    "/instances/{cluster_id}/config/versions",
    response_model=ResponseModel,
)
async def publish_cluster_version(
    cluster_id: str,
    body: PublishConfigVersionBody,
    handler: _Handler,
    user: CurrentUser,
):
    jid = await _jid(handler, cluster_id)
    try:
        created = await ClusterConfigVersionService(handler).publish(
            jid,
            _user_id(user),
            version=body.version,
            description=body.description,
        )
        return _ok(created)
    except Exception as exc:
        raise _map_error(exc) from exc


@config_version_router.get(
    "/instances/{cluster_id}/config/versions/{version}",
    response_model=ResponseModel,
)
async def get_cluster_version(cluster_id: str, version: str, handler: _Handler):
    jid = await _jid(handler, cluster_id)
    row = await ClusterConfigVersionService(handler).get_version(jid, version)
    if row is None:
        raise HTTPException(status_code=404, detail="cluster version not found")
    return _ok(row)


@config_version_router.delete(
    "/instances/{cluster_id}/config/versions/{version}",
    response_model=ResponseModel,
)
async def delete_cluster_version(cluster_id: str, version: str, handler: _Handler):
    jid = await _jid(handler, cluster_id)
    try:
        await ClusterConfigVersionService(handler).delete_version(jid, version)
        return _ok({"removed": True})
    except Exception as exc:
        raise _map_error(exc) from exc


@config_version_router.post(
    "/instances/{cluster_id}/config/versions/{version}/deploy",
    response_model=ResponseModel,
)
async def deploy_cluster_version(
    cluster_id: str, version: str, handler: _Handler, user: CurrentUser
):
    jid = await _jid(handler, cluster_id)
    try:
        deployed = await ClusterConfigVersionService(handler).deploy(
            jid, version, _user_id(user)
        )
        return _ok(deployed)
    except Exception as exc:
        raise _map_error(exc) from exc
