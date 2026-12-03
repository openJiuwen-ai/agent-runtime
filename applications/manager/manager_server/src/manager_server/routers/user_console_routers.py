"""用户控制台 API（当前用户可访问的 Agent 上下文 + 用户面选路 + 扩容申请）。

路径：
- ``GET /v1/user-console/agent-contexts``
- ``POST /v1/user-console/active-cluster``（写入 Cookie ``cluster_id``，兼容旧名）
- ``DELETE /v1/user-console/active-cluster``（清除 Cookie ``cluster_id`` / 旧名）
- ``GET /v1/user-console/user-face-upstream``（nginx auth_request 解析上游）
- ``POST /v1/user-console/workspace/expand-requests``
- ``GET /v1/user-console/approvals/candidates``
- ``GET /v1/user-console/approvals/mine``
- ``POST /v1/user-console/approvals/{order_num}/cancel``
身份来自 JWT（``get_current_user``）；组织 id 取 claims.groups。
"""

from __future__ import annotations

import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Query, Response
from openjiuwen_runtime.foundation.db.handler import DBHandler
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from manager_server.core.approval import ApprovalService, PendingWorkspaceExpandExistsError
from manager_server.core.authz.service import AuthzService
from manager_server.core.skill_upload.errors import SkillUploadError
from manager_server.core.skill_upload.service import SkillUploadService
from manager_server.core.user_console import UserConsoleService
from manager_server.core.user_console.user_face_upstream import (
    CLUSTER_ID_COOKIE,
    JIUWENCLAW_ID_COOKIE,
    resolve_user_face_upstreams,
)
from manager_server.infrastructure.config import settings
from manager_server.infrastructure.db import get_db_handler
from manager_server.routers.auth_guards import get_current_user
from manager_server.schemas.approval_schemas import UserConsoleExpandSubmitBody
from manager_server.schemas.common_schemas import ResponseModel
from manager_server.schemas.skill_upload_schemas import (
    SkillUploadInstallResultBody,
    SkillUploadSubmitBody,
)

WORKSPACE_QUOTA_FEATURE_DISABLED = "WORKSPACE_QUOTA_FEATURE_DISABLED"

_Handler = Annotated[DBHandler, Depends(get_db_handler)]
_CurUser = Annotated[Any, Depends(get_current_user)]

# platform_admin 判定按 uid 短 TTL 缓存（issue #124 审查 #3）：
# resolve_user_face_upstream 是 nginx auth_request 子请求，每个用户面资源请求
# 都会命中；AuthzService.is_platform_admin 内部至少 1 次 list_records + N 次 get
# 且无内置缓存，裸查库会让 QPS 与 DB 查询量线性放大。platform_admin 状态变化
# 不频繁（角色绑定由管理员操作），5s TTL 足够覆盖大部分 hot path。
_PLATFORM_ADMIN_CACHE_TTL_S = 5.0
_platform_admin_cache: dict[str, tuple[float, bool]] = {}


async def _is_platform_admin_cached(handler: DBHandler, uid: str) -> bool:
    """带 TTL 缓存的 is_platform_admin 判定。

    DB 异常时降级为 False（router 转 403），避免 auth_request 返回 5xx 把
    整个用户面拖成 500（issue #124 审查 #1）。
    """
    if not uid:
        return False
    now = time.monotonic()
    hit = _platform_admin_cache.get(uid)
    if hit is not None:
        expires_at, value = hit
        if expires_at > now:
            return value
        _platform_admin_cache.pop(uid, None)

    try:
        value = await AuthzService(handler).is_platform_admin(uid)
    except Exception:  # noqa: BLE001 — DB 抖动/连接池耗尽等
        # 降级：不让 auth_request 冒 5xx。失败不缓存，下一拍重试。
        return False
    _platform_admin_cache[uid] = (now + _PLATFORM_ADMIN_CACHE_TTL_S, value)
    return value


def _ok(data: Any = None) -> ResponseModel:
    return ResponseModel(code=200, message="success", data=data)


def _user_id(user: Any) -> str:
    return str(getattr(user, "user_id", "") or "")


class ActiveClusterBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    cluster_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        validation_alias=AliasChoices("cluster_id", "jiuwenclaw_id"),
    )


user_console_router = APIRouter()
# Logout cleanup must also work with expired tokens; only this cookie-only
# endpoint is mounted outside the authenticated business subtree.
public_user_console_router = APIRouter()


@user_console_router.get(
    "/agent-contexts",
    response_model=ResponseModel,
    dependencies=[Depends(get_current_user)],
)
async def list_my_agent_contexts(
    handler: _Handler,
    user: _CurUser,
    authorization: Annotated[str | None, Header()] = None,
):
    """根据 instance_grant + instance_agent_resource 返回可访问组合。

    业务键：``bot_id`` / ``group_id`` / ``user_id``（均为 id）。
    返回 ``agent_name``、``agent_id`` / ``runtime_template_id`` /
    ``agent_template_id``、``resource_name``、``group_name`` /
    ``cluster_name``；列表为空时附带 ``empty_reason``：
    ``no_grant``（无授权/无匹配）或 ``no_agent_template``（未配置 Agent 模板）。
    """
    data = await UserConsoleService(handler).list_accessible_contexts_with_meta(
        getattr(user, "user_id"),
        getattr(user, "groups", []),
        authorization=authorization,
    )
    return _ok(data)


@user_console_router.post(
    "/active-cluster",
    response_model=ResponseModel,
    dependencies=[Depends(get_current_user)],
)
async def set_active_cluster(
    body: ActiveClusterBody,
    response: Response,
    handler: _Handler,
    user: _CurUser,
):
    """设置用户面动态反代 Cookie（``cluster_id``；过渡期同步旧名）。"""
    jid = body.cluster_id.strip()
    allowed = await UserConsoleService(handler).user_can_access_instance(
        getattr(user, "user_id"),
        jid,
        getattr(user, "groups", []),
    )
    if not allowed:
        raise HTTPException(status_code=403, detail="instance not admitted")
    cookie_kwargs = dict(
        value=jid,
        path="/",
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )
    response.set_cookie(key=CLUSTER_ID_COOKIE, **cookie_kwargs)
    # 过渡期双写，兼容尚未切换的前端 / Gateway
    response.set_cookie(key=JIUWENCLAW_ID_COOKIE, **cookie_kwargs)
    return _ok({"cluster_id": jid})


@public_user_console_router.delete("/active-cluster", response_model=ResponseModel)
async def clear_active_cluster(response: Response):
    """清除用户面动态反代 Cookie（登出 / 换用户 / 无上下文进入 /chat 前调用）。

    不要求登录：登出时 token 可能已失效，但仍须清掉 HttpOnly 选集群 Cookie，
    否则下一用户会被 ``user-face-upstream`` 按旧实例鉴权拒绝（403）。
    """
    for key in (CLUSTER_ID_COOKIE, JIUWENCLAW_ID_COOKIE):
        response.delete_cookie(
            key=key,
            path="/",
            httponly=True,
            samesite="lax",
        )
    return _ok({"cleared": True})


@user_console_router.get(
    "/user-face-upstream",
    dependencies=[Depends(get_current_user)],
)
async def resolve_user_face_upstream(
    handler: _Handler,
    user: _CurUser,
    cluster_id: Annotated[str | None, Cookie(alias=CLUSTER_ID_COOKIE)] = None,
    jiuwenclaw_id: Annotated[str | None, Cookie(alias=JIUWENCLAW_ID_COOKIE)] = None,
) -> Response:
    """鉴权 + 按 Cookie 下发用户面上游 origin（供 nginx ``auth_request_set``）。

    响应头：``X-User-Web-Upstream`` / ``X-Gateway-Http-Upstream`` / ``X-Gateway-Ws-Upstream``。

    ``platform_admin`` 跳过 ``instance_grant`` 准入检查：平台管理员需要跨所有实例
    读取 gateway-api 资源（团队配额策略等），不应被逐实例授权表挡住。

    ``is_platform_admin`` 判定按 ``uid`` 加短 TTL 缓存：本端点是 nginx
    ``auth_request`` 子请求，每个用户面资源请求都会命中；``AuthzService.is_platform_admin``
    内部至少 1 次 ``list_records`` + N 次 ``get`` 且无内置缓存，裸查库会让 QPS 与
    DB 查询量线性放大。``platform_admin`` 状态变化不频繁（角色绑定由管理员操作），
    5s TTL 足够覆盖大部分 hot path；DB 异常时降级为 ``bypass_admission=False``（403），
    避免 auth_request 返回 5xx 把整个用户面拖成 500。
    """
    uid = str(getattr(user, "user_id", "") or "")
    bypass_admission = await _is_platform_admin_cached(handler, uid)
    try:
        upstreams = await resolve_user_face_upstreams(
            handler,
            user_id=uid,
            groups=list(getattr(user, "groups", []) or []),
            jiuwenclaw_id=(cluster_id or jiuwenclaw_id),
            bypass_admission=bypass_admission,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        # auth_request 对非 401/403 会变成 500；实例缺失/上游不全统一 403
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    headers = upstreams.as_headers()
    headers["Cache-Control"] = "no-store"
    return Response(status_code=200, content=b"", headers=headers)


@user_console_router.post(
    "/workspace/expand-requests",
    response_model=ResponseModel,
)
async def submit_workspace_expand(
    body: UserConsoleExpandSubmitBody,
    handler: _Handler,
    user: _CurUser,
    authorization: Annotated[str | None, Header()] = None,
):
    """用户面发起扩容：校验上下文准入，服务端解析生效配额后建单。"""
    if not settings.workspace_quota_enabled:
        raise HTTPException(status_code=403, detail=WORKSPACE_QUOTA_FEATURE_DISABLED)
    uid = _user_id(user)
    allowed = await UserConsoleService(handler).user_can_access_context(
        uid,
        jiuwenclaw_id=body.cluster_id,
        group_id=body.group_id,
        bot_id=body.bot_id,
        groups=list(getattr(user, "groups", []) or []),
        authorization=authorization,
    )
    if not allowed:
        raise HTTPException(status_code=403, detail="context not admitted")
    try:
        result = await ApprovalService(handler).submit_from_user_console(
            applicant_id=uid,
            group_id=body.group_id,
            bot_id=body.bot_id,
            cluster_id=body.cluster_id,
            requested_limit_bytes=body.requested_limit_bytes,
            reason=body.reason,
            used_bytes=body.used_bytes,
            approver_id=body.approver_id,
        )
    except PendingWorkspaceExpandExistsError as exc:
        # 409：冲突且带上已有单号，客户端可跳转确认，避免超时重试后只看到笼统失败。
        raise HTTPException(
            status_code=409,
            detail={
                "code": exc.code,
                "message": str(exc),
                "order_num": exc.order_num,
            },
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _ok(result)


@user_console_router.get(
    "/approvals/candidates",
    response_model=ResponseModel,
)
async def list_approval_candidates(
    handler: _Handler,
    user: _CurUser,
):
    """扩容申请可选审批人：持有 approval:act 且非当前用户。"""
    items = await ApprovalService(handler).list_approver_candidates(
        exclude_user_id=_user_id(user),
    )
    return _ok({"items": items})


@user_console_router.get(
    "/approvals/mine",
    response_model=ResponseModel,
)
async def list_my_approvals(
    handler: _Handler,
    user: _CurUser,
    business_type: Annotated[str | None, Query(max_length=64)] = None,
    status: Literal["pending", "approved", "rejected", "cancelled", "expired"] | None = None,
    search: Annotated[str | None, Query(max_length=128)] = None,
):
    """申请人侧「我的申请」：通用审批列表，可按业务类型/状态/关键字过滤。

    ``search`` 匹配单号、标题、申请说明。
    """
    try:
        items = await ApprovalService(handler).list_mine(
            applicant_id=_user_id(user),
            business_type=business_type,
            status=status,
            search=search,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _ok({"items": items})


@user_console_router.post(
    "/skills/upload-requests",
    response_model=ResponseModel,
)
async def submit_skill_upload_request(
    body: SkillUploadSubmitBody,
    handler: _Handler,
    user: _CurUser,
    authorization: Annotated[str | None, Header()] = None,
):
    """企业版按包上传：校验后建单；同单号幂等，同名或同包复用进行中的单。"""
    uid = _user_id(user)
    allowed = await UserConsoleService(handler).user_can_access_context(
        uid,
        jiuwenclaw_id=body.cluster_id,
        group_id=body.group_id,
        bot_id=body.bot_id,
        groups=list(getattr(user, "groups", []) or []),
        authorization=authorization,
    )
    if not allowed:
        raise HTTPException(status_code=403, detail="context not admitted")
    try:
        result = await SkillUploadService(handler).submit(
            applicant_id=uid,
            jiuwenclaw_id=body.cluster_id,
            group_id=body.group_id,
            bot_id=body.bot_id,
            reason=body.reason,
            approver_id=body.approver_id,
            replace=body.replace,
            package_info=body.package_info,
        )
    except SkillUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return _ok(result)


@user_console_router.get(
    "/skills/upload-requests",
    response_model=ResponseModel,
)
async def list_skill_upload_requests(
    handler: _Handler,
    user: _CurUser,
    cluster_id: Annotated[str | None, Query(max_length=64)] = None,
    scope: Literal["active", "history", "all"] = "all",
    status: Literal["pending", "approved", "rejected", "expired"] | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 10,
):
    """申请人侧的「我的上传」：进行中 / 历史 / 全部。"""
    try:
        result = await SkillUploadService(handler).list_mine(
            applicant_id=_user_id(user),
            cluster_id=cluster_id,
            scope=scope,
            status=status,
            page=page,
            page_size=page_size,
        )
    except SkillUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return _ok(result)


@user_console_router.get(
    "/skills/upload-requests/active",
    response_model=ResponseModel,
)
async def find_active_skill_upload_request(
    handler: _Handler,
    user: _CurUser,
    cluster_id: Annotated[str, Query(max_length=64)],
    skill_name: Annotated[str, Query(max_length=128)] = "",
    digest: Annotated[str, Query(max_length=71)] = "",
):
    """上传暂存后预检：同名技能或同包已有进行中单时直接返回，前端不再进入选审批人步骤。"""
    try:
        result = await SkillUploadService(handler).find_active(
            applicant_id=_user_id(user),
            cluster_id=cluster_id,
            skill_name=skill_name,
            digest=digest,
        )
    except SkillUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return _ok(result)


@user_console_router.get(
    "/skills/upload-requests/{order_num}",
    response_model=ResponseModel,
)
async def get_skill_upload_request(
    order_num: str,
    handler: _Handler,
    user: _CurUser,
    view: Literal["full", "authorization"] = "full",
    cluster_id: Annotated[str | None, Query(max_length=64)] = None,
    jiuwenclaw_id: Annotated[str | None, Query(max_length=64)] = None,
):
    """单据详情；``view=authorization`` 只给 Gateway 复核用的摘要。"""
    try:
        result = await SkillUploadService(handler).get_order(
            order_num=order_num,
            viewer_id=_user_id(user),
            view=view,
            jiuwenclaw_id=(cluster_id or jiuwenclaw_id),
        )
    except SkillUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return _ok(result)


@user_console_router.post(
    "/skills/upload-requests/{order_num}/install-result",
    response_model=ResponseModel,
)
async def record_skill_upload_install_result(
    order_num: str,
    body: SkillUploadInstallResultBody,
    handler: _Handler,
    user: _CurUser,
):
    """Gateway 回写安装结果；幂等，不改变审批状态。"""
    try:
        result = await SkillUploadService(handler).record_install_result(
            order_num=order_num,
            viewer_id=_user_id(user),
            jiuwenclaw_id=body.cluster_id,
            upload_id=body.upload_id,
            digest=body.digest,
            status=body.status,
            detail=body.detail,
        )
    except SkillUploadError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return _ok(result)


@user_console_router.post(
    "/approvals/{order_num}/cancel",
    response_model=ResponseModel,
)
async def cancel_my_approval(
    order_num: str,
    handler: _Handler,
    user: _CurUser,
):
    """申请人撤回本人 pending 申请（任意 business_type）。"""
    try:
        result = await ApprovalService(handler).cancel(
            order_num=order_num,
            operator_id=_user_id(user),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="approval order not found")
    return _ok(result)
