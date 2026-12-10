"""认证服务：provider 校验凭据 → 签发 access JWT + refresh token；刷新 / 登出 / 播种。

access = 自包含 JWT（不落库，资源服务器公钥验签）；refresh = 不透明串落 ``auth_session``，
可撤销/轮换。``IdentityAuthService.login`` 成功返回 token 束 + 用户信息。
"""

from __future__ import annotations

import secrets
from datetime import UTC, timedelta
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from identity_center.core.auth.password import hash_password
from identity_center.core.auth.providers import get_provider
from identity_center.infrastructure.audit import audit
from identity_center.infrastructure.config import settings
from identity_center.infrastructure.logger import get_logger
from identity_center.infrastructure.utils import utc_now
from identity_center.models.identity_models import (
    AUTH_IDENTITY_TABLE_DEF,
    AUTH_SESSION_TABLE_DEF,
    FEDERATED_IDENTITY_TABLE_DEF,
    FEDERATION_CONNECTION_TABLE_DEF,
    FEDERATION_ROLE_MAPPING_TABLE_DEF,
    IDENTITY_ORG_TABLE_DEF,
    IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF,
    IDENTITY_USER_TABLE_DEF,
    NO_ORG_GROUP_ID,
)
from identity_center.security.tokens import LoginSurface, issue_access_token

_log = get_logger(__name__)

_IDENTITY_USER = IDENTITY_USER_TABLE_DEF.table_name
_AUTH_IDENTITY = AUTH_IDENTITY_TABLE_DEF.table_name
_AUTH_SESSION = AUTH_SESSION_TABLE_DEF.table_name
_IDENTITY_ORG = IDENTITY_ORG_TABLE_DEF.table_name
_MEMBERSHIP = IDENTITY_USER_ORG_MEMBERSHIP_TABLE_DEF.table_name
_FEDERATED_IDENTITY = FEDERATED_IDENTITY_TABLE_DEF.table_name
_FEDERATION_CONNECTION = FEDERATION_CONNECTION_TABLE_DEF.table_name
_FEDERATION_ROLE_MAPPING = FEDERATION_ROLE_MAPPING_TABLE_DEF.table_name

_DEFAULT_PROVIDER = "local"
_CAP = 1000


def public_user(row: Any) -> dict[str, Any]:
    return {
        "user_id": getattr(row, "user_id", None),
        "display_name": getattr(row, "display_name", None),
        "is_admin": bool(getattr(row, "is_admin", False)),
        "status": getattr(row, "status", None),
    }


class IdentityAuthService:
    def __init__(self, handler: DBHandler) -> None:
        self._h = handler

    async def _load_groups(self, user_id: str) -> list[str]:
        """用户所属真实组织 id（排除无组织保留行）。"""
        rows = await self._h.list_records(_MEMBERSHIP, {"user_id": user_id}, limit=_CAP, offset=0)
        gids = [str(getattr(r, "group_id", "")) for r in rows]
        return [g for g in gids if g and g != NO_ORG_GROUP_ID]

    async def _federated_identity(self, user_id: str) -> Any | None:
        rows = await self._h.list_records(
            _FEDERATED_IDENTITY, {"user_id": user_id}, limit=1, offset=0
        )
        return rows[0] if rows else None

    async def _federated_roles(self, user_id: str) -> list[str] | None:
        """联邦用户按最新已知外部属性 + role_mappings 重算 roles；本地用户返回 None。"""
        identity = await self._federated_identity(user_id)
        if identity is None:
            return None
        connection_id = str(getattr(identity, "connection_id", "") or "")
        attributes = getattr(identity, "attributes", None) or {}
        groups = attributes.get("groups") if isinstance(attributes, dict) else None
        mapping_rows = await self._h.list_records(
            _FEDERATION_ROLE_MAPPING, {"connection_id": connection_id}, limit=_CAP, offset=0
        )
        mapping = {
            str(getattr(row, "claim_value", "")).strip(): str(getattr(row, "local_role", "")).strip()
            for row in mapping_rows
        }
        roles = {"member"}
        if isinstance(groups, list):
            for raw in groups:
                local = mapping.get(str(raw).strip())
                if local:
                    roles.add(local)
        return sorted(role for role in roles if role)

    async def _federated_preferred_username(self, user_id: str) -> str | None:
        """联邦用户的稳定上游用户名（preferred_username），用于存量数据关联；本地用户 None。"""
        identity = await self._federated_identity(user_id)
        if identity is None:
            return None
        attributes = getattr(identity, "attributes", None) or {}
        value = attributes.get("preferred_username") if isinstance(attributes, dict) else None
        return str(value).strip() if isinstance(value, str) and value.strip() else None

    async def _federated_primary_org(self, user_id: str) -> str | None:
        """联邦用户主租户：按字典序取最小的非连接组织部门（确定性，跨登录稳定）。"""
        identity = await self._federated_identity(user_id)
        if identity is None:
            return None
        connection = await self._h.get(
            _FEDERATION_CONNECTION,
            {"connection_id": str(getattr(identity, "connection_id", "") or "")},
        )
        connection_org = str(getattr(connection, "group_id", "") or "") if connection else ""
        groups = await self._load_groups(user_id)
        departments = sorted(gid for gid in groups if gid != connection_org)
        if departments:
            return departments[0]
        return groups[0] if groups else None

    async def _issue_for(
        self,
        user: Any,
        surface: LoginSurface,
        *,
        roles: list[str] | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        user_id = str(user.user_id)
        groups = await self._load_groups(user_id)
        # roles/tenant_id 未显式给出时：roles 走 is_admin 默认；tenant 取主租户
        #（联邦=首个部门组织，本地=首个真实组织），保证刷新后与最新成员关系一致。
        effective_roles = list(roles) if roles is not None else (
            ["admin"] if bool(getattr(user, "is_admin", False)) else []
        )
        if tenant_id is None:
            primary = await self._federated_primary_org(user_id)
            tenant_id = primary or (groups[0] if groups else None)
        preferred_username = await self._federated_preferred_username(user_id)
        access, expires_in = issue_access_token(
            user_id,
            display_name=getattr(user, "display_name", None),
            is_admin=bool(getattr(user, "is_admin", False)),
            groups=groups,
            roles=effective_roles,
            tenant_id=tenant_id,
            preferred_username=preferred_username,
            surface=surface,
        )
        now = utc_now()
        refresh = secrets.token_urlsafe(32)
        await self._h.create(
            _AUTH_SESSION,
            {
                "refresh_token": refresh,
                "user_id": user_id,
                # roles/tenant_id 随会话持久化，刷新时据此复现同一组 claim。
                "data": {
                    "surface": surface,
                    "roles": effective_roles,
                    "tenant_id": tenant_id,
                },
                "expires_at": now + timedelta(seconds=int(settings.refresh_ttl_seconds)),
                "created_at": now,
                "updated_at": now,
            },
        )
        audit("token.issued", actor=user_id, result="ok", surface=surface)
        return {
            "access_token": access,
            "token_type": "bearer",
            "expires_in": expires_in,
            "refresh_token": refresh,
            "user": public_user(user),
        }

    async def login(
        self, username: str, password: str, *, provider: str = _DEFAULT_PROVIDER,
        surface: LoginSurface = "manager",
    ) -> dict[str, Any] | str:
        """成功返回 token 束 + user；失败返回 ``"bad_credentials"`` / ``"disabled"``。"""
        prov = get_provider(provider)
        if prov is None:
            return "bad_credentials"
        user_id = await prov.authenticate(self._h, username.strip(), password)
        if not user_id:
            _log.info("[Auth] login.fail", username=username.strip(), reason="bad_credentials")
            audit("auth.login", actor=username.strip(), result="bad_credentials", surface=surface)
            return "bad_credentials"
        user = await self._h.get(_IDENTITY_USER, {"user_id": user_id})
        if user is None:
            return "bad_credentials"
        if str(getattr(user, "status", "")) != "active":
            audit("auth.login", actor=user_id, result="disabled", surface=surface)
            return "disabled"
        _log.info("[Auth] login.ok", user_id=user_id, provider=provider)
        audit("auth.login", actor=user_id, result="ok", surface=surface)
        return await self._issue_for(user, surface)

    async def issue_for_user_id(
        self,
        user_id: str,
        *,
        surface: LoginSurface = "manager",
        roles: list[str] | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any] | str:
        """Issue the normal local token bundle for an already authenticated user.

        ``roles``/``tenant_id`` 用于联邦登录场景：由已解析的 ``LocalPrincipal``
        （federation store）注入，保证 JWT 与当次联邦验证结果一致。
        """
        user = await self._h.get(_IDENTITY_USER, {"user_id": user_id})
        if user is None:
            return "bad_credentials"
        if str(getattr(user, "status", "")) != "active":
            return "disabled"
        return await self._issue_for(user, surface, roles=roles, tenant_id=tenant_id)

    async def refresh(
        self, refresh_token: str, *, surface: LoginSurface | None = None
    ) -> dict[str, Any] | str:
        """用 refresh 换新 access（并轮换 refresh）。失败返回 ``"invalid_refresh"``。"""
        if not refresh_token:
            audit("auth.refresh", result="invalid_refresh")
            return "invalid_refresh"
        sess = await self._h.get(_AUTH_SESSION, {"refresh_token": refresh_token})
        if sess is None:
            audit("auth.refresh", result="invalid_refresh")
            return "invalid_refresh"
        data = getattr(sess, "data", None)
        bound_surface = data.get("surface") if isinstance(data, dict) else None
        actor = str(getattr(sess, "user_id", "") or "") or None
        if bound_surface not in ("manager", "user") or (surface and surface != bound_surface):
            audit("auth.refresh", actor=actor, result="invalid_refresh")
            return "invalid_refresh"
        expires_at = getattr(sess, "expires_at", None)
        if expires_at is not None:
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if utc_now() > expires_at:
                await self._h.delete(_AUTH_SESSION, {"refresh_token": refresh_token})
                audit("auth.refresh", actor=actor, result="invalid_refresh")
                return "invalid_refresh"
        user = await self._h.get(_IDENTITY_USER, {"user_id": getattr(sess, "user_id", None)})
        if user is None or str(getattr(user, "status", "")) != "active":
            await self._h.delete(_AUTH_SESSION, {"refresh_token": refresh_token})
            audit("auth.refresh", actor=actor, result="invalid_refresh")
            return "invalid_refresh"
        # 轮换：撤销旧 refresh，签发新束。roles/tenant 不再沿用会话旧值：
        # 联邦用户按最新外部属性 + role_mappings 重算 roles，租户按当前成员关系
        # 重算（降权/调组后 refresh 即生效；Keycloak 侧组变更下次登录生效）。
        await self._h.delete(_AUTH_SESSION, {"refresh_token": refresh_token})
        user_id = str(getattr(user, "user_id", "") or "")
        refreshed_roles = await self._federated_roles(user_id)
        audit("auth.refresh", actor=actor, result="ok", surface=bound_surface)
        return await self._issue_for(
            user, bound_surface, roles=refreshed_roles, tenant_id=None
        )

    async def logout(self, refresh_token: str) -> None:
        actor = None
        if refresh_token:
            sess = await self._h.get(_AUTH_SESSION, {"refresh_token": refresh_token})
            if sess is not None:
                actor = str(getattr(sess, "user_id", "") or "") or None
            await self._h.delete(_AUTH_SESSION, {"refresh_token": refresh_token})
        audit("auth.logout", actor=actor, result="ok")

    async def get_user(self, user_id: str) -> Any | None:
        return await self._h.get(_IDENTITY_USER, {"user_id": user_id})

    async def list_my_orgs(self, user_id: str) -> list[dict[str, Any]]:
        """自己所属真实组织；仅当不属于任何真实组织时,才附"无组织"入口。"""
        gids = await self._load_groups(user_id)
        out: list[dict[str, Any]] = []
        for gid in gids:
            org = await self._h.get(_IDENTITY_ORG, {"group_id": gid})
            if org is not None and str(getattr(org, "status", "")) == "active":
                out.append({"group_id": gid, "display_name": getattr(org, "display_name", None)})
        if not out:
            none_org = await self._h.get(_IDENTITY_ORG, {"group_id": NO_ORG_GROUP_ID})
            if none_org is not None:
                out.append({
                    "group_id": NO_ORG_GROUP_ID,
                    "display_name": getattr(none_org, "display_name", None),
                })
        return out


# ----------------------- 播种 -----------------------
async def _ensure_org(handler: DBHandler, group_id: str, display_name: str) -> None:
    if await handler.get(_IDENTITY_ORG, {"group_id": group_id}) is not None:
        return
    now = utc_now()
    await handler.create(
        _IDENTITY_ORG,
        {
            "group_id": group_id,
            "display_name": display_name,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
    )


async def _ensure_local_user(
    handler: DBHandler, *, user_id: str, display_name: str, is_admin: bool,
    username: str, password: str | None,
) -> None:
    if await handler.get(_IDENTITY_USER, {"user_id": user_id}) is not None:
        return
    if not password:
        raise RuntimeError(f"Set IDENTITY_{user_id.upper()}_PASSWORD before seeding {user_id}")
    now = utc_now()
    await handler.create(
        _IDENTITY_USER,
        {"user_id": user_id, "display_name": display_name, "is_admin": is_admin,
         "status": "active", "created_at": now, "updated_at": now},
    )
    await handler.create(
        _AUTH_IDENTITY,
        {"user_id": user_id, "provider": _DEFAULT_PROVIDER, "external_subject": username,
         "credential": hash_password(password), "created_at": now, "updated_at": now},
    )
    _log.info("[auth] seeded user", user_id=user_id, is_admin=is_admin)


async def seed_defaults(handler: DBHandler) -> None:
    """幂等播种：无组织保留行 + 引导 admin（可选 user1）。不播种任何业务/演示数据。"""
    await _ensure_org(handler, NO_ORG_GROUP_ID, "无组织")
    if settings.seed_admin:
        await _ensure_local_user(
            handler, user_id="admin", display_name="Administrator", is_admin=True,
            username="admin", password=settings.admin_password,
        )
    if settings.seed_user1:
        await _ensure_local_user(
            handler, user_id="user1", display_name="User One", is_admin=False,
            username="user1", password=settings.user1_password,
        )
