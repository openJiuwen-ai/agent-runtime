"""身份目录管理：组织 / 用户 / 成员 的 CRUD 与批量（权威库=身份库）。

bot / 可见性 / 模板等平台配置不在此（留在 claw_manager 管理库）。
DBHandler.get/list_records 返回记录对象（属性访问），统一用 ``_g`` 读取。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from identity_center.core.auth.password import hash_password
from identity_center.infrastructure.logger import get_logger
from identity_center.infrastructure.utils import (
    iso_datetime,
    new_uuid4,
    strip_optional,
    utc_now,
    validate_identity_id,
)
from identity_center.models.identity_models import (
    AUTH_IDENTITY_TABLE_DEF,
    AUTH_SESSION_TABLE_DEF,
    FEDERATED_IDENTITY_TABLE_DEF,
    FEDERATION_CONNECTION_TABLE_DEF,
    FEDERATION_LOGIN_CODE_TABLE_DEF,
    IDENTITY_ORG_TABLE_DEF,
    IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF,
    IDENTITY_USER_TABLE_DEF,
    NO_ORG_GROUP_ID,
)

_log = get_logger(__name__)

_IDENTITY_USER = IDENTITY_USER_TABLE_DEF.table_name
_AUTH_IDENTITY = AUTH_IDENTITY_TABLE_DEF.table_name
_AUTH_SESSION = AUTH_SESSION_TABLE_DEF.table_name
_FEDERATED_IDENTITY = FEDERATED_IDENTITY_TABLE_DEF.table_name
_FEDERATION_CONNECTION = FEDERATION_CONNECTION_TABLE_DEF.table_name
_FEDERATION_LOGIN_CODE = FEDERATION_LOGIN_CODE_TABLE_DEF.table_name
_IDENTITY_ORG = IDENTITY_ORG_TABLE_DEF.table_name
_MEMBERSHIP = IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF.table_name
_LOCAL = "local"
_CAP = 100_000
_ORG_SORT_FIELDS = frozenset({"group_id", "display_name", "status", "created_at", "updated_at"})


def _g(row: Any, key: str, default: Any = None) -> Any:
    return getattr(row, key, default)


def _resolve_order_by(
    sort_by: str | None,
    sort_order: str | None,
    *,
    allowed: frozenset[str],
    default: list[tuple[str, bool]],
) -> list[tuple[str, bool]]:
    field = (sort_by or "").strip()
    order = (sort_order or "").strip().lower()
    if not field or field not in allowed or order not in {"asc", "desc"}:
        return list(default)
    return [(field, order == "desc")]


def _org_matches_search(row: Any, query: str) -> bool:
    q = query.lower()
    return q in str(_g(row, "group_id") or "").lower() or q in str(_g(row, "display_name") or "").lower()


_USER_SORT_FIELDS = frozenset({"user_id", "display_name", "is_admin", "status", "created_at", "updated_at"})


def _user_matches_search(row: Any, query: str) -> bool:
    q = query.lower()
    return q in str(_g(row, "user_id") or "").lower() or q in str(_g(row, "display_name") or "").lower()


async def _delete_where(
    handler: DBHandler, table: str, filters: dict[str, Any], pk_field: str
) -> None:
    rows = await handler.list_records(table, filters, limit=_CAP, offset=0)
    for r in rows:
        await handler.delete(table, {pk_field: _g(r, pk_field)})


@dataclass(frozen=True)
class _PageOpts:
    """分页/排序选项（把分页相关参数收进具名对象，避免函数参数过多）。"""
    page: int = 1
    page_size: int = 50
    order_by: list[tuple[str, bool]] | None = None


async def _paginate(
    handler: DBHandler, table: str, filters: dict[str, Any], row_out, opts: _PageOpts,
) -> dict[str, Any]:
    page = max(opts.page, 1)
    page_size = min(max(opts.page_size, 1), 200)
    offset = (page - 1) * page_size
    rows = await handler.list_records(
        table, filters, limit=page_size, offset=offset, order_by=opts.order_by,
    )
    total = await handler.count_records(table, filters)
    return {"items": [row_out(r) for r in rows], "total": total, "page": page, "page_size": page_size}


# ======================= 组织 =======================
def _org_out(row: Any) -> dict[str, Any]:
    return {
        "group_id": _g(row, "group_id"),
        "display_name": _g(row, "display_name"),
        "status": _g(row, "status"),
        "created_at": iso_datetime(_g(row, "created_at")),
        "updated_at": iso_datetime(_g(row, "updated_at")),
    }


class OrgService:
    def __init__(self, handler: DBHandler) -> None:
        self._h = handler

    async def list(
        self,
        page: int = 1,
        page_size: int = 50,
        *,
        search: str | None = None,
        status: str | None = None,
        sort_by: str | None = None,
        sort_order: str | None = None,
    ) -> dict[str, Any]:
        filters: dict[str, Any] = {}
        status_q = strip_optional(status)
        if status_q:
            filters["status"] = status_q
        order_by = _resolve_order_by(
            sort_by,
            sort_order,
            allowed=_ORG_SORT_FIELDS,
            default=[("created_at", False)],
        )
        search_q = (search or "").strip()
        if search_q:
            page = max(page, 1)
            page_size = min(max(page_size, 1), 200)
            rows = await self._h.list_records(
                _IDENTITY_ORG, filters, limit=_CAP, offset=0, order_by=order_by,
            )
            items = [_org_out(r) for r in rows if _org_matches_search(r, search_q)]
            total = len(items)
            offset = (page - 1) * page_size
            return {
                "items": items[offset:offset + page_size],
                "total": total,
                "page": page,
                "page_size": page_size,
            }
        return await _paginate(self._h, _IDENTITY_ORG, filters, _org_out, _PageOpts(page, page_size, order_by))

    async def get(self, group_id: str) -> dict[str, Any] | None:
        row = await self._h.get(_IDENTITY_ORG, {"group_id": group_id})
        return _org_out(row) if row is not None else None

    async def create(self, group_id: str | None, display_name: str) -> dict[str, Any]:
        gid = validate_identity_id(strip_optional(group_id) or new_uuid4(), field="group_id")
        if await self._h.get(_IDENTITY_ORG, {"group_id": gid}) is not None:
            raise ValueError(f"org already exists: {gid}")
        now = utc_now()
        await self._h.create(
            _IDENTITY_ORG,
            {
                "group_id": gid,
                "display_name": display_name.strip(),
                "status": "active",
                "created_at": now,
                "updated_at": now,
            },
        )
        _log.info("[IAM] org.create", group_id=gid, display_name=display_name.strip())
        return _org_out(await self._h.get(_IDENTITY_ORG, {"group_id": gid}))

    async def update(
        self, group_id: str, display_name: str | None, status: str | None
    ) -> dict[str, Any] | None:
        if await self._h.get(_IDENTITY_ORG, {"group_id": group_id}) is None:
            return None
        updates: dict[str, Any] = {"updated_at": utc_now()}
        if display_name is not None:
            updates["display_name"] = display_name.strip()
        if status is not None:
            updates["status"] = status.strip()
        await self._h.update(_IDENTITY_ORG, {"group_id": group_id}, updates)
        return _org_out(await self._h.get(_IDENTITY_ORG, {"group_id": group_id}))

    async def delete(self, group_id: str) -> bool:
        if group_id == NO_ORG_GROUP_ID:
            raise ValueError("cannot delete the reserved '无组织' org")
        if await self._h.get(_IDENTITY_ORG, {"group_id": group_id}) is None:
            return False
        bound_connections = await self._h.list_records(
            _FEDERATION_CONNECTION,
            {"group_id": group_id},
            limit=1,
            offset=0,
        )
        if bound_connections:
            raise ValueError("cannot delete an org bound to a federation connection")
        await _delete_where(self._h, _MEMBERSHIP, {"group_id": group_id}, "id")
        # bot 可见性（org scope）在管理库,由 claw_manager 侧自行清理（跨库,不在此处理）。
        await self._h.delete(_IDENTITY_ORG, {"group_id": group_id})
        _log.info("[IAM] org.delete", group_id=group_id)
        return True

    async def list_members(self, group_id: str) -> list[dict[str, Any]]:
        """列出某组织的用户；``__none__`` = 无任何组织绑定的用户。"""
        if group_id == NO_ORG_GROUP_ID:
            users = await self._h.list_records(_IDENTITY_USER, {}, limit=_CAP, offset=0)
            out: list[dict[str, Any]] = []
            for u in users:
                mem = await self._h.list_records(_MEMBERSHIP, {"user_id": _g(u, "user_id")}, limit=1, offset=0)
                if not mem:
                    out.append(_user_out(u))
            return out
        rows = await self._h.list_records(_MEMBERSHIP, {"group_id": group_id}, limit=_CAP, offset=0)
        members: list[dict[str, Any]] = []
        for r in rows:
            u = await self._h.get(_IDENTITY_USER, {"user_id": _g(r, "user_id")})
            if u is not None:
                members.append(_user_out(u))
        return members

    async def add_members(self, group_id: str, user_ids: list[str]) -> list[str]:
        if group_id == NO_ORG_GROUP_ID:
            raise ValueError("cannot add members to the no-org group")
        if await self._h.get(_IDENTITY_ORG, {"group_id": group_id}) is None:
            raise ValueError(f"org not found: {group_id}")
        added: list[str] = []
        now = utc_now()
        for raw in user_ids:
            uid = strip_optional(raw)
            if not uid:
                continue
            if await self._h.get(_IDENTITY_USER, {"user_id": uid}) is None:
                raise ValueError(f"user not found: {uid}")
            exists = await self._h.list_records(_MEMBERSHIP, {"user_id": uid, "group_id": group_id}, limit=1, offset=0)
            if exists:
                continue
            await self._h.create(
                _MEMBERSHIP,
                {
                    "user_id": uid,
                    "group_id": group_id,
                    # Admin-granted membership: unrelated to the federated IdP groups,
                    # so the sync-removal of federated memberships must never touch it.
                    "data": {"source": "manual"},
                    "created_at": now,
                    "updated_at": now,
                },
            )
            added.append(uid)
        _log.info("[IAM] org.add_members", group_id=group_id, added=added)
        return added

    async def remove_member(self, group_id: str, user_id: str) -> bool:
        if group_id == NO_ORG_GROUP_ID:
            raise ValueError("cannot remove members from the no-org group")
        await _delete_where(self._h, _MEMBERSHIP, {"user_id": user_id, "group_id": group_id}, "id")
        _log.info("[IAM] org.remove_member", group_id=group_id, user_id=user_id)
        return True


# ======================= 用户 =======================
def _user_out(row: Any) -> dict[str, Any]:
    return {
        "user_id": _g(row, "user_id"),
        "display_name": _g(row, "display_name"),
        "is_admin": bool(_g(row, "is_admin")),
        "status": _g(row, "status"),
        "created_at": iso_datetime(_g(row, "created_at")),
        "updated_at": iso_datetime(_g(row, "updated_at")),
    }


class UserService:
    def __init__(self, handler: DBHandler) -> None:
        self._h = handler

    async def list(
        self,
        page: int = 1,
        page_size: int = 50,
        *,
        search: str | None = None,
        status: str | None = None,
        is_admin: bool | None = None,
        sort_by: str | None = None,
        sort_order: str | None = None,
    ) -> dict[str, Any]:
        filters: dict[str, Any] = {}
        status_q = strip_optional(status)
        if status_q:
            filters["status"] = status_q
        if is_admin is not None:
            filters["is_admin"] = is_admin
        order_by = _resolve_order_by(
            sort_by,
            sort_order,
            allowed=_USER_SORT_FIELDS,
            default=[("created_at", False)],
        )
        search_q = (search or "").strip()
        if search_q:
            page = max(page, 1)
            page_size = min(max(page_size, 1), 200)
            rows = await self._h.list_records(
                _IDENTITY_USER, filters, limit=_CAP, offset=0, order_by=order_by,
            )
            items = [_user_out(r) for r in rows if _user_matches_search(r, search_q)]
            total = len(items)
            offset = (page - 1) * page_size
            return {
                "items": items[offset:offset + page_size],
                "total": total,
                "page": page,
                "page_size": page_size,
            }
        return await _paginate(self._h, _IDENTITY_USER, filters, _user_out, _PageOpts(page, page_size, order_by))

    async def get(self, user_id: str) -> dict[str, Any] | None:
        row = await self._h.get(_IDENTITY_USER, {"user_id": user_id})
        if row is None:
            return None
        out = _user_out(row)
        # Username is safe directory metadata needed by Manager configuration
        # backup/restore. Credentials and password hashes remain private and
        # are never included in this projection.
        local_identities = await self._h.list_records(
            _AUTH_IDENTITY,
            {"provider": _LOCAL, "user_id": user_id},
            limit=1,
            offset=0,
        )
        out["username"] = (
            str(_g(local_identities[0], "external_subject"))
            if local_identities else None
        )
        out["identity_provider"] = _LOCAL if local_identities else "federated"
        out["group_ids"] = await self.list_org_ids(user_id)
        return out

    async def get_by_local_username(self, username: str) -> dict[str, Any] | None:
        """Resolve safe user metadata by local login name without credentials."""
        normalized = validate_identity_id(username, field="username")
        identities = await self._h.list_records(
            _AUTH_IDENTITY,
            {"provider": _LOCAL, "external_subject": normalized},
            limit=1,
            offset=0,
        )
        if not identities:
            return None
        return await self.get(str(_g(identities[0], "user_id") or ""))

    async def get_by_federated_username(
        self, username: str, connection_id: str | None = None
    ) -> dict[str, Any] | None:
        """Resolve a federated user by the ``preferred_username`` claim captured at login.

        The migration mapping for pre-IAM data: existing Jiuwen/skillhub/insight
        usernames are matched to the federated ``fuser_*`` identity so old
        sessions, workspaces, publishers, traces and project memberships can be
        re-bound. Case-insensitive; federated usernames may contain characters
        (dots, etc.) that local login names cannot, so no charset restriction is
        applied here. ``connection_id`` narrows the lookup when the same username
        exists across several IdPs. The scan is paginated, so the whole table is
        reachable regardless of size (no 1000-row cap).
        """
        needle = (username or "").strip().lower()
        if not needle:
            return None
        filters: dict[str, Any] = {}
        if connection_id:
            filters["connection_id"] = connection_id
        offset = 0
        while True:
            rows = await self._h.list_records(
                _FEDERATED_IDENTITY,
                filters,
                limit=200,
                offset=offset,
                order_by=[("id", False)],
            )
            if not rows:
                return None
            for row in rows:
                claims = _g(row, "attributes")
                if isinstance(claims, str):
                    try:
                        claims = json.loads(claims)
                    except ValueError:
                        continue
                if not isinstance(claims, dict):
                    continue
                candidate = str(claims.get("preferred_username") or "").strip().lower()
                if not candidate or candidate != needle:
                    continue
                user = await self.get(str(_g(row, "user_id") or ""))
                if user is not None:
                    user["username"] = str(claims.get("preferred_username") or "")
                return user
            offset += len(rows)

    async def list_federated_users(
        self,
        *,
        connection_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        """Paginated export of federated identities for bulk migration tooling.

        Each item carries ``user_id``, the ``preferred_username``, the
        ``connection_id`` (so a username shared across IdPs stays unambiguous)
        and the last login time. The migration script maps every pre-IAM ID by
        walking the pages instead of the single-username lookup.
        """
        filters: dict[str, Any] = {}
        if connection_id:
            filters["connection_id"] = connection_id
        page = max(page, 1)
        page_size = min(max(page_size, 1), 200)
        offset = (page - 1) * page_size
        rows = await self._h.list_records(
            _FEDERATED_IDENTITY,
            filters,
            limit=page_size,
            offset=offset,
            order_by=[("id", False)],
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            user_id = str(_g(row, "user_id") or "")
            claims = _g(row, "attributes")
            if isinstance(claims, str):
                try:
                    claims = json.loads(claims)
                except ValueError:
                    claims = {}
            user = await self.get(user_id)
            if user is None:
                continue
            user["username"] = str(
                (claims if isinstance(claims, dict) else {}).get("preferred_username") or ""
            )
            user["connection_id"] = str(_g(row, "connection_id") or "")
            user["last_login_at"] = iso_datetime(_g(row, "last_login_at"))
            items.append(user)
        total = await self._h.count_records(_FEDERATED_IDENTITY, filters)
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    async def create(
        self, *, user_id: str | None, display_name: str, is_admin: bool = False, username: str, password: str
    ) -> dict[str, Any]:
        username = validate_identity_id(username, field="username")
        uid = validate_identity_id(strip_optional(user_id) or username, field="user_id")
        if await self._h.get(_IDENTITY_USER, {"user_id": uid}) is not None:
            raise ValueError(f"user already exists: {uid}")
        dup = await self._h.list_records(
            _AUTH_IDENTITY, {"provider": _LOCAL, "external_subject": username}, limit=1, offset=0,
        )
        if dup:
            raise ValueError(f"username already taken: {username}")
        now = utc_now()
        _ = is_admin  # 兼容旧入参；新建用户固定 is_admin=false
        await self._h.create(
            _IDENTITY_USER,
            {"user_id": uid, "display_name": display_name.strip(), "is_admin": False,
             "status": "active", "created_at": now, "updated_at": now},
        )
        await self._h.create(
            _AUTH_IDENTITY,
            {"user_id": uid, "provider": _LOCAL, "external_subject": username,
             "credential": hash_password(password), "created_at": now, "updated_at": now},
        )
        _log.info("[IAM] user.create", user_id=uid, username=username)
        created = await self.get(uid)
        if created is None:  # pragma: no cover - 刚写入必存在
            raise RuntimeError(f"user just created but missing: {uid}")
        return created

    async def update(
        self, user_id: str, *, display_name: str | None, is_admin: bool | None,
        status: str | None, password: str | None,
    ) -> dict[str, Any] | None:
        if await self._h.get(_IDENTITY_USER, {"user_id": user_id}) is None:
            return None
        now = utc_now()
        updates: dict[str, Any] = {"updated_at": now}
        if display_name is not None:
            updates["display_name"] = display_name.strip()
        # is_admin 字段保留在表中，但不再接受写入（权限改为 Manager 角色）
        _ = is_admin
        if status is not None:
            updates["status"] = status.strip()
        await self._h.update(_IDENTITY_USER, {"user_id": user_id}, updates)
        if password:
            await self._set_local_password(user_id, password, now)
        _log.info("[IAM] user.update", user_id=user_id,
                  fields=[k for k in updates if k != "updated_at"], password_changed=bool(password))
        return await self.get(user_id)

    async def _set_local_password(self, user_id: str, password: str, now: Any) -> None:
        rows = await self._h.list_records(_AUTH_IDENTITY, {"provider": _LOCAL, "user_id": user_id}, limit=1, offset=0)
        cred = hash_password(password)
        if rows:
            await self._h.update(_AUTH_IDENTITY, {"id": _g(rows[0], "id")}, {"credential": cred, "updated_at": now})
        else:
            await self._h.create(
                _AUTH_IDENTITY,
                {"user_id": user_id, "provider": _LOCAL, "external_subject": user_id,
                 "credential": cred, "created_at": now, "updated_at": now},
            )

    async def delete(self, user_id: str) -> bool:
        if await self._h.get(_IDENTITY_USER, {"user_id": user_id}) is None:
            return False
        await _delete_where(self._h, _AUTH_IDENTITY, {"user_id": user_id}, "id")
        await _delete_where(self._h, _AUTH_SESSION, {"user_id": user_id}, "id")
        await _delete_where(self._h, _FEDERATION_LOGIN_CODE, {"user_id": user_id}, "id")
        await _delete_where(self._h, _FEDERATED_IDENTITY, {"user_id": user_id}, "id")
        await _delete_where(self._h, _MEMBERSHIP, {"user_id": user_id}, "id")
        await self._h.delete(_IDENTITY_USER, {"user_id": user_id})
        _log.info("[IAM] user.delete", user_id=user_id)
        return True

    async def list_org_ids(self, user_id: str) -> list[str]:
        rows = await self._h.list_records(_MEMBERSHIP, {"user_id": user_id}, limit=_CAP, offset=0)
        return [str(_g(r, "group_id")) for r in rows]

    async def set_orgs(self, user_id: str, group_ids: list[str]) -> list[str]:
        """整体覆盖该用户的组织绑定（批量）。校验组织存在。"""
        if await self._h.get(_IDENTITY_USER, {"user_id": user_id}) is None:
            raise ValueError(f"user not found: {user_id}")
        target: set[str] = set()
        for gid in group_ids:
            g = strip_optional(gid)
            if not g:
                continue
            if await self._h.get(_IDENTITY_ORG, {"group_id": g}) is None:
                raise ValueError(f"org not found: {g}")
            target.add(g)
        current = set(await self.list_org_ids(user_id))
        now = utc_now()
        for gid in target - current:
            await self._h.create(
                _MEMBERSHIP,
                {
                    "user_id": user_id,
                    "group_id": gid,
                    # Admin-assigned membership (explicit override) — never auto-removed
                    # by the federated group sync.
                    "data": {"source": "manual"},
                    "created_at": now,
                    "updated_at": now,
                },
            )
        for gid in current - target:
            await _delete_where(self._h, _MEMBERSHIP, {"user_id": user_id, "group_id": gid}, "id")
        _log.info("[IAM] user.set_orgs", user_id=user_id,
                  added=sorted(target - current), removed=sorted(current - target))
        return sorted(target)


def _membership_data(row: Any) -> dict[str, Any]:
    """Membership ``data`` column as a dict (json column; SQLite may return text)."""
    data = _g(row, "data")
    if isinstance(data, str):
        try:
            return json.loads(data)
        except ValueError:
            return {}
    return data if isinstance(data, dict) else {}


async def backfill_federated_membership_markers(handler: DBHandler) -> int:
    """One-time upgrade: mark historical federated department memberships.

    Versions before the sync-removal feature wrote department memberships for
    federated users without the ``data.source=federated`` marker, so the new
    cleanup (which only removes marked rows) would leave them behind forever.

    Only memberships that really came from the IdP are backfilled: the group
    must appear in the federated identity's captured ``attributes.groups``, and
    the row must carry no explicit source. Admin-granted memberships
    (``data.source=manual``) and any other explicitly-sourced row are left
    untouched even when the group overlaps the current IdP claims, so manual
    authorization is never reclaimed by the federated group sync. Local users
    and the connection's own org membership are also untouched. Idempotent and
    paginated (no 1000-row cap); call once at startup when tenant groups are
    enabled.
    """
    _log.info("[IAM] membership backfill start")
    now = utc_now()
    updated = 0
    offset = 0
    while True:
        identities = await handler.list_records(
            _FEDERATED_IDENTITY, {}, limit=200, offset=offset, order_by=[("id", False)]
        )
        if not identities:
            break
        for identity in identities:
            user_id = str(_g(identity, "user_id") or "")
            connection_id = str(_g(identity, "connection_id") or "")
            if not user_id or not connection_id:
                continue
            claims = _g(identity, "attributes")
            if isinstance(claims, str):
                try:
                    claims = json.loads(claims)
                except ValueError:
                    claims = {}
            groups = (claims if isinstance(claims, dict) else {}).get("groups")
            if not isinstance(groups, list):
                continue
            idp_groups = {str(group) for group in groups if str(group).strip()}
            if not idp_groups:
                continue
            connection_rows = await handler.list_records(
                _FEDERATION_CONNECTION,
                {"connection_id": connection_id},
                limit=1,
                offset=0,
            )
            conn_org = (
                str(_g(connection_rows[0], "group_id") or "") if connection_rows else ""
            )
            memberships = await handler.list_records(
                _MEMBERSHIP, {"user_id": user_id}, limit=_CAP, offset=0
            )
            for membership in memberships:
                group_id = str(_g(membership, "group_id") or "")
                if not group_id or group_id == conn_org or group_id not in idp_groups:
                    continue
                # Any explicit source (manual grant, already federated, ...) is
                # authoritative — never re-mark an admin-granted row.
                if _membership_data(membership).get("source") in {"manual", "federated"}:
                    continue
                marker = {"source": "federated", "connection_id": connection_id}
                await handler.update(
                    _MEMBERSHIP,
                    {"id": _g(membership, "id")},
                    {"data": marker, "updated_at": now},
                )
                updated += 1
        offset += len(identities)
    if updated:
        _log.info("[IAM] membership backfill completed", updated=updated)
    return updated
