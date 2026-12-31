"""配额 API：实例级工作区配额策略。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.config_version.cluster_draft_ops import draft_ops
from manager_server.core.config_version.draft_scope import require_user_id, wants_config_draft
from manager_server.core.quota import (
    TeamQuotaPolicyService,
    TeamSwarmflowPolicyService,
    WorkspaceQuotaGrantService,
    WorkspaceQuotaPolicyService,
    WorkspaceQuotaUsageService,
)
from manager_server.infrastructure.config import settings
from manager_server.infrastructure.db import get_db_handler
from manager_server.routers.auth_guards import require_permission
from manager_server.schemas.common_schemas import ResponseModel
from manager_server.schemas.quota_schemas import (
    TeamQuotaPolicyUpsertBody,
    TeamSwarmflowPolicyUpsertBody,
    WorkspaceQuotaEffectiveQuery,
    WorkspaceQuotaGrantListQuery,
    WorkspaceQuotaGrantPatchBody,
    WorkspaceQuotaPolicyCreateBody,
    WorkspaceQuotaPolicyListQuery,
    WorkspaceQuotaPolicyPatchBody,
    WorkspaceQuotaUsageListQuery,
)

quota_router = APIRouter()

_ReadQuota = Annotated[Any, Depends(require_permission("quota:read"))]
_WriteQuota = Annotated[Any, Depends(require_permission("quota:write"))]

WORKSPACE_QUOTA_FEATURE_DISABLED = "WORKSPACE_QUOTA_FEATURE_DISABLED"


def _require_workspace_quota_feature() -> None:
    if not settings.workspace_quota_enabled:
        raise HTTPException(status_code=403, detail=WORKSPACE_QUOTA_FEATURE_DISABLED)


def _workspace_quota_svc(handler: DBHandler) -> WorkspaceQuotaPolicyService:
    return WorkspaceQuotaPolicyService(handler)


def _workspace_quota_usage_svc(handler: DBHandler) -> WorkspaceQuotaUsageService:
    return WorkspaceQuotaUsageService(handler)


def _workspace_quota_grant_svc(handler: DBHandler) -> WorkspaceQuotaGrantService:
    return WorkspaceQuotaGrantService(handler)


def _actor(user: Any) -> str | None:
    uid = str(getattr(user, "user_id", "") or "").strip()
    return uid or None


@quota_router.get(
    "/{cluster_id}/workspace-quota/policies",
    response_model=ResponseModel,
)
async def list_workspace_quota_policies(
    cluster_id: str,
    request: Request,
    _user: _ReadQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[WorkspaceQuotaPolicyListQuery, Query()],
):
    _require_workspace_quota_feature()
    if wants_config_draft(request):
        data = await draft_ops(handler, cluster_id, require_user_id(_user)).list_workspace_quota(query)
        return ResponseModel(code=200, message="success", data=data)
    data = await _workspace_quota_svc(handler).list_policies(
        cluster_id=cluster_id,
        query=query,
    )
    return ResponseModel(code=200, message="success", data=data)


@quota_router.post(
    "/{cluster_id}/workspace-quota/policies",
    response_model=ResponseModel,
)
async def create_workspace_quota_policy(
    cluster_id: str,
    request: Request,
    user: _WriteQuota,
    body: WorkspaceQuotaPolicyCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    _require_workspace_quota_feature()
    if wants_config_draft(request):
        payload = body.model_dump()
        payload["enabled"] = True
        payload["source"] = "manual"
        data = await draft_ops(handler, cluster_id, require_user_id(user)).upsert_workspace_quota(payload)
        return ResponseModel(code=200, message="success", data=data)
    try:
        data = await _workspace_quota_svc(handler).create(
            cluster_id=cluster_id,
            policy_name=body.policy_name,
            policy_desc=body.policy_desc,
            match_expr=body.match_expr,
            priority=body.priority,
            limit_bytes=body.limit_bytes,
            soft_percent=body.soft_percent,
            hard_percent=body.hard_percent,
            source_order_num=body.source_order_num,
            actor_id=_actor(user),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@quota_router.patch(
    "/{cluster_id}/workspace-quota/policies/{policy_id}",
    response_model=ResponseModel,
)
async def patch_workspace_quota_policy(
    cluster_id: str,
    policy_id: str,
    request: Request,
    user: _WriteQuota,
    body: WorkspaceQuotaPolicyPatchBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    _require_workspace_quota_feature()
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="at least one field is required")
    if "match_expr" in changes and changes["match_expr"] is None:
        raise HTTPException(status_code=400, detail="match_expr cannot be null")
    if "policy_name" in changes and changes["policy_name"] is None:
        raise HTTPException(status_code=400, detail="policy_name cannot be null")
    if "soft_percent" in changes and changes["soft_percent"] is None:
        raise HTTPException(status_code=400, detail="soft_percent cannot be null")
    if "hard_percent" in changes and changes["hard_percent"] is None:
        raise HTTPException(status_code=400, detail="hard_percent cannot be null")
    if wants_config_draft(request):
        try:
            data = await draft_ops(handler, cluster_id, require_user_id(user)).upsert_workspace_quota(
                changes, policy_id=policy_id
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return ResponseModel(code=200, message="success", data=data)
    try:
        data = await _workspace_quota_svc(handler).update(
            policy_id,
            changes,
            actor_id=_actor(user),
            cluster_id=cluster_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if data is None:
        raise HTTPException(status_code=404, detail="workspace quota policy not found")
    return ResponseModel(code=200, message="success", data=data)


@quota_router.delete(
    "/{cluster_id}/workspace-quota/policies/{policy_id}",
    response_model=ResponseModel,
)
async def delete_workspace_quota_policy(
    cluster_id: str,
    policy_id: str,
    request: Request,
    _user: _WriteQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    _require_workspace_quota_feature()
    if wants_config_draft(request):
        await draft_ops(handler, cluster_id, require_user_id(_user)).delete_workspace_quota(policy_id)
        return ResponseModel(code=200, message="success", data=None)
    try:
        await _workspace_quota_svc(handler).delete(policy_id, cluster_id=cluster_id)
    except ValueError as exc:
        message = str(exc)
        status = 404 if "not found" in message else 400
        raise HTTPException(status_code=status, detail=message) from exc
    return ResponseModel(code=200, message="success", data=None)


@quota_router.get(
    "/{cluster_id}/workspace-quota/grants",
    response_model=ResponseModel,
)
async def list_workspace_quota_grants(
    cluster_id: str,
    _user: _ReadQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[WorkspaceQuotaGrantListQuery, Query()],
):
    _require_workspace_quota_feature()
    data = await _workspace_quota_grant_svc(handler).list_grants(
        cluster_id=cluster_id,
        grant_id=query.grant_id,
        user_id=query.user_id,
        group_id=query.group_id,
        bot_id=query.bot_id,
        enabled=query.enabled,
        search=query.search,
        sort_by=query.sort_by,
        sort_order=query.sort_order,
        page=query.page,
        page_size=query.page_size,
    )
    return ResponseModel(code=200, message="success", data=data)


@quota_router.patch(
    "/{cluster_id}/workspace-quota/grants/{grant_id}",
    response_model=ResponseModel,
)
async def patch_workspace_quota_grant(
    cluster_id: str,
    grant_id: str,
    user: _WriteQuota,
    body: WorkspaceQuotaGrantPatchBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    _require_workspace_quota_feature()
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=400, detail="at least one field is required")
    for field in (
        "user_id",
        "group_id",
        "bot_id",
        "limit_bytes",
        "soft_percent",
        "hard_percent",
        "source_order_num",
        "enabled",
    ):
        if field in changes and changes[field] is None:
            raise HTTPException(status_code=400, detail=f"{field} cannot be null")
    svc = _workspace_quota_grant_svc(handler)
    try:
        data = await svc.update(
            grant_id,
            changes,
            cluster_id=cluster_id,
            actor_id=_actor(user),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if data is None:
        raise HTTPException(status_code=404, detail="workspace quota grant not found")
    try:
        await svc.push_upsert(cluster_id, data)
    except Exception as exc:  # noqa: BLE001 - Manager row is kept so the write can be retried
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@quota_router.delete(
    "/{cluster_id}/workspace-quota/grants/{grant_id}",
    response_model=ResponseModel,
)
async def delete_workspace_quota_grant(
    cluster_id: str,
    grant_id: str,
    _user: _WriteQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    _require_workspace_quota_feature()
    svc = _workspace_quota_grant_svc(handler)
    existing = await svc.get(grant_id, cluster_id=cluster_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="workspace quota grant not found")
    try:
        await svc.push_delete(cluster_id, grant_id)
    except Exception as exc:  # noqa: BLE001 - keep Manager row until Gateway copy is gone
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    try:
        await svc.delete(grant_id, cluster_id=cluster_id)
    except ValueError as exc:
        message = str(exc)
        status = 404 if "not found" in message else 400
        raise HTTPException(status_code=status, detail=message) from exc
    return ResponseModel(code=200, message="success", data=None)


@quota_router.get(
    "/{cluster_id}/workspace-quota/effective",
    response_model=ResponseModel,
)
async def get_workspace_quota_effective(
    cluster_id: str,
    _user: _ReadQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[WorkspaceQuotaEffectiveQuery, Depends()],
):
    _require_workspace_quota_feature()
    data = await _workspace_quota_svc(handler).effective(
        cluster_id=cluster_id,
        user_id=query.user_id,
        group_id=query.group_id,
        bot_id=query.bot_id,
    )
    if data is None:
        raise HTTPException(status_code=404, detail="no matching workspace quota policy")
    return ResponseModel(code=200, message="success", data=data)


@quota_router.get(
    "/{cluster_id}/workspace-quota/usage",
    response_model=ResponseModel,
)
async def list_workspace_quota_usage(
    cluster_id: str,
    user: _ReadQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[WorkspaceQuotaUsageListQuery, Query()],
):
    _require_workspace_quota_feature()
    try:
        data = await _workspace_quota_usage_svc(handler).list_usage(
            cluster_id=cluster_id,
            query=query,
            actor_id=_actor(user),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


def _team_quota_svc(handler: DBHandler) -> TeamQuotaPolicyService:
    return TeamQuotaPolicyService(handler)


def _team_swarmflow_svc(handler: DBHandler) -> TeamSwarmflowPolicyService:
    return TeamSwarmflowPolicyService(handler)


@quota_router.get(
    "/{cluster_id}/team-quota/policies",
    response_model=ResponseModel,
)
async def list_team_quota_policies(
    cluster_id: str,
    request: Request,
    user: _ReadQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        data = await draft_ops(handler, cluster_id, require_user_id(user)).list_named_policies(
            "team_quota_policies"
        )
        return ResponseModel(code=200, message="success", data=data)
    data = await _team_quota_svc(handler).list_policies(cluster_id=cluster_id)
    return ResponseModel(code=200, message="success", data=data)


@quota_router.put(
    "/{cluster_id}/team-quota/policy",
    response_model=ResponseModel,
)
async def upsert_team_quota_policy(
    cluster_id: str,
    request: Request,
    body: TeamQuotaPolicyUpsertBody,
    user: _WriteQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        data = await draft_ops(handler, cluster_id, require_user_id(user)).upsert_named_policy(
            "team_quota_policies", body.model_dump()
        )
        return ResponseModel(code=200, message="success", data=data)
    try:
        data = await _team_quota_svc(handler).upsert(
            cluster_id=cluster_id,
            policy_id=body.policy_id,
            policy_name=body.policy_name,
            policy_desc=body.policy_desc,
            match_expr=body.match_expr,
            priority=body.priority,
            max_teams_per_user=body.max_teams_per_user,
            max_teammates_per_team=body.max_teammates_per_team,
            max_teams_per_org=body.max_teams_per_org,
            enabled=body.enabled,
            actor_id=_actor(user),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@quota_router.delete(
    "/{cluster_id}/team-quota/policies/{policy_id}",
    response_model=ResponseModel,
)
async def delete_team_quota_policy(
    cluster_id: str,
    policy_id: str,
    request: Request,
    user: _WriteQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        try:
            await draft_ops(handler, cluster_id, require_user_id(user)).delete_named_policy(
                "team_quota_policies", policy_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return ResponseModel(code=200, message="success", data={"ok": True})
    try:
        await _team_quota_svc(handler).delete(policy_id, cluster_id=cluster_id)
    except ValueError as exc:
        message = str(exc)
        status = 404 if message == "policy not found" else 400
        raise HTTPException(status_code=status, detail=message) from exc
    return ResponseModel(code=200, message="success", data={"ok": True})


@quota_router.get(
    "/{cluster_id}/team-quota/usage",
    response_model=ResponseModel,
)
async def list_team_quota_usage(
    cluster_id: str,
    user: _ReadQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        data = await _team_quota_svc(handler).list_usage(cluster_id=cluster_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@quota_router.get(
    "/{cluster_id}/team-swarmflow/policies",
    response_model=ResponseModel,
)
async def list_team_swarmflow_policies(
    cluster_id: str,
    request: Request,
    user: _ReadQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        data = await draft_ops(handler, cluster_id, require_user_id(user)).list_named_policies(
            "team_swarmflow_policies"
        )
        return ResponseModel(code=200, message="success", data=data)
    data = await _team_swarmflow_svc(handler).list_policies(cluster_id=cluster_id)
    return ResponseModel(code=200, message="success", data=data)


@quota_router.put(
    "/{cluster_id}/team-swarmflow/policy",
    response_model=ResponseModel,
)
async def upsert_team_swarmflow_policy(
    cluster_id: str,
    request: Request,
    body: TeamSwarmflowPolicyUpsertBody,
    user: _WriteQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        payload = body.model_dump()
        if body.swarmflow is not None:
            payload["swarmflow"] = body.swarmflow.model_dump()
        data = await draft_ops(handler, cluster_id, require_user_id(user)).upsert_named_policy(
            "team_swarmflow_policies", payload
        )
        return ResponseModel(code=200, message="success", data=data)
    try:
        data = await _team_swarmflow_svc(handler).upsert(
            cluster_id=cluster_id,
            policy_id=body.policy_id,
            policy_name=body.policy_name,
            policy_desc=body.policy_desc,
            match_expr=body.match_expr,
            priority=body.priority,
            swarmflow=body.swarmflow.model_dump() if body.swarmflow is not None else None,
            enabled=body.enabled,
            actor_id=_actor(user),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@quota_router.delete(
    "/{cluster_id}/team-swarmflow/policies/{policy_id}",
    response_model=ResponseModel,
)
async def delete_team_swarmflow_policy(
    cluster_id: str,
    policy_id: str,
    request: Request,
    user: _WriteQuota,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        try:
            await draft_ops(handler, cluster_id, require_user_id(user)).delete_named_policy(
                "team_swarmflow_policies", policy_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return ResponseModel(code=200, message="success", data={"ok": True})
    try:
        await _team_swarmflow_svc(handler).delete(policy_id, cluster_id=cluster_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data={"ok": True})

