"""Directory APIs guarded by the caller's current management eligibility."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from openjiuwen_runtime.foundation.db.handler import DBHandler

from identity_center.core.iam import OrgService, UserService
from identity_center.infrastructure.db import get_db_handler
from identity_center.routers.deps import require_admin
from identity_center.schemas.iam_schemas import (
    AddMembersBody,
    OrgCreateBody,
    OrgListQuery,
    OrgUpdateBody,
    SetMembershipBody,
    UserCreateBody,
    UserListQuery,
    UsersBatchCreateBody,
    UserUpdateBody,
)

_Handler = Annotated[DBHandler, Depends(get_db_handler)]


def _bad(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# ============== 组织（admin） ==============
org_router = APIRouter(dependencies=[Depends(require_admin)])


@org_router.get("/")
async def list_orgs(
    handler: _Handler,
    query: Annotated[OrgListQuery, Query()],
):
    return await OrgService(handler).list(
        query.page,
        query.page_size,
        search=query.search,
        status=query.status,
        sort_by=query.sort_by,
        sort_order=query.sort_order,
    )


@org_router.post("/")
async def create_org(body: OrgCreateBody, handler: _Handler):
    try:
        return await OrgService(handler).create(body.group_id, body.display_name)
    except ValueError as e:
        raise _bad(e) from e


@org_router.get("/{group_id}")
async def get_org(group_id: str, handler: _Handler):
    org = await OrgService(handler).get(group_id)
    if org is None:
        raise HTTPException(status_code=404, detail="org not found")
    return org


@org_router.patch("/{group_id}")
async def update_org(group_id: str, body: OrgUpdateBody, handler: _Handler):
    org = await OrgService(handler).update(group_id, body.display_name, body.status)
    if org is None:
        raise HTTPException(status_code=404, detail="org not found")
    return org


@org_router.get("/{group_id}/members")
async def list_org_members(group_id: str, handler: _Handler):
    return {"users": await OrgService(handler).list_members(group_id)}


@org_router.post("/{group_id}/members")
async def add_org_members(group_id: str, body: AddMembersBody, handler: _Handler):
    try:
        return {"added": await OrgService(handler).add_members(group_id, body.user_ids)}
    except ValueError as e:
        raise _bad(e) from e


@org_router.delete("/{group_id}/members/{user_id}")
async def remove_org_member(group_id: str, user_id: str, handler: _Handler):
    try:
        await OrgService(handler).remove_member(group_id, user_id)
    except ValueError as e:
        raise _bad(e) from e
    return {"removed": True}


@org_router.delete("/{group_id}")
async def delete_org(group_id: str, handler: _Handler):
    try:
        ok = await OrgService(handler).delete(group_id)
    except ValueError as e:
        raise _bad(e) from e
    if not ok:
        raise HTTPException(status_code=404, detail="org not found")
    return {"deleted": True}


# ============== 用户（admin） ==============
user_router = APIRouter(dependencies=[Depends(require_admin)])


@user_router.get("/")
async def list_users(
    handler: _Handler,
    query: Annotated[UserListQuery, Query()],
):
    return await UserService(handler).list(
        query.page,
        query.page_size,
        search=query.search,
        status=query.status,
        is_admin=query.is_admin,
        sort_by=query.sort_by,
        sort_order=query.sort_order,
    )


@user_router.post("/")
async def create_user(body: UserCreateBody, handler: _Handler):
    try:
        return await UserService(handler).create(
            user_id=body.user_id, display_name=body.display_name, is_admin=body.is_admin,
            username=body.username, password=body.password,
        )
    except ValueError as e:
        raise _bad(e) from e


@user_router.post("/batch")
async def batch_create_users(body: UsersBatchCreateBody, handler: _Handler):
    """批量新建用户（前端解析 Excel/CSV 后提交 JSON）。

    逐行处理、部分成功：建用户失败(重名/缺项)只标记该行 error；组织无效或设置报错
    仅忽略该组织并归入无组织(告警),绝不使建用户失败。
    """
    usvc = UserService(handler)
    # Resolve names and IDs across all directory pages before creating users.
    orgs = []
    if any(item.orgs for item in body.users):
        org_service = OrgService(handler)
        page = 1
        while True:
            response = await org_service.list(page, 200, sort_by="group_id", sort_order="asc")
            orgs.extend(response["items"])
            if len(orgs) >= response["total"] or not response["items"]:
                break
            page += 1
    valid_ids = {org["group_id"] for org in orgs}
    name_to_id = {
        org["display_name"]: org["group_id"] for org in orgs if org.get("display_name")
    }

    results: list[dict[str, Any]] = []
    ok_count = 0
    for idx, item in enumerate(body.users):
        row = idx + 1
        try:
            created = await usvc.create(
                user_id=None, display_name=(item.display_name or item.username).strip(),
                is_admin=item.is_admin, username=item.username, password=item.password,
            )
        except ValueError as exc:
            results.append({"row": row, "username": item.username, "ok": False, "error": str(exc)})
            continue
        uid = created["user_id"]
        warnings: list[str] = []
        resolved: list[str] = []
        for token in item.orgs:
            tok = str(token).strip()
            if not tok:
                continue
            gid = tok if tok in valid_ids else name_to_id.get(tok)
            if gid:
                resolved.append(gid)
            else:
                warnings.append(f"组织 '{tok}' 不存在，已忽略")
        if resolved:
            try:
                await usvc.set_orgs(uid, resolved)
            except ValueError as exc:  # 极端情况：仍归入无组织，不失败
                warnings.append(f"设置组织失败，已归入无组织：{exc}")
        ok_count += 1
        results.append({"row": row, "username": item.username, "ok": True, "user_id": uid, "warnings": warnings})

    return {
        "summary": {"total": len(body.users), "ok": ok_count, "failed": len(body.users) - ok_count},
        "results": results,
    }


@user_router.get("/federated")
async def list_federated_users(
    handler: _Handler,
    connection_id: str | None = None,
    page: int = 1,
    page_size: int = 50,
):
    """Paginated export of federated identities for bulk migration tooling.

    Returns ``user_id`` / ``preferred_username`` / ``connection_id`` per item so
    the migration script can build the "old ID → sub" mapping without the
    single-username scan. Must stay registered before ``/{user_id}``.
    """
    return await UserService(handler).list_federated_users(
        connection_id=connection_id, page=page, page_size=page_size,
    )


@user_router.get("/by-username/{username}")
async def get_user_by_username(username: str, handler: _Handler, connection_id: str | None = None):
    """Return directory metadata for a username, never credentials.

    Resolves a local login name first, then a federated user by the
    ``preferred_username`` claim (migration mapping for pre-IAM data).
    ``connection_id`` disambiguates usernames shared across IdPs.
    """
    try:
        user = await UserService(handler).get_by_local_username(username)
    except ValueError:
        user = None
    if user is None:
        user = await UserService(handler).get_by_federated_username(
            username, connection_id=connection_id
        )
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    return user


@user_router.get("/{user_id}")
async def get_user(user_id: str, handler: _Handler):
    user = await UserService(handler).get(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    return user


@user_router.patch("/{user_id}")
async def update_user(user_id: str, body: UserUpdateBody, handler: _Handler):
    user = await UserService(handler).update(
        user_id, display_name=body.display_name, is_admin=body.is_admin,
        status=body.status, password=body.password,
    )
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    return user


@user_router.delete("/{user_id}")
async def delete_user(user_id: str, handler: _Handler):
    ok = await UserService(handler).delete(user_id)
    if not ok:
        raise HTTPException(status_code=404, detail="user not found")
    return {"deleted": True}


@user_router.get("/{user_id}/orgs")
async def list_user_orgs(user_id: str, handler: _Handler):
    return {"group_ids": await UserService(handler).list_org_ids(user_id)}


@user_router.put("/{user_id}/orgs")
async def set_user_orgs(user_id: str, body: SetMembershipBody, handler: _Handler):
    try:
        return {"group_ids": await UserService(handler).set_orgs(user_id, body.group_ids)}
    except ValueError as e:
        raise _bad(e) from e
