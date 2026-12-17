"""Access JWT 的签发与校验（RS256）。

claims：``sub``(user_id)、``name``、``is_admin``、``groups``(组织 id 列表)、
``roles``(本地角色列表)、``tenant_id``(租户标识，可为 null)、
``iss``/``aud``/``iat``/``exp``/``jti``/``typ=access``。资源服务器用公钥验签即可，
无需回调本服务。

``roles``/``tenant_id`` 由认证服务在签发时注入：联邦用户来自 role mappings 与连接
组织（见 ``core.federation.store``），本地用户为 ``is_admin ? ["admin"] : []`` 且
``tenant_id`` 取首个真实组织。JSON 契约始终包含这两个字段（roles 为数组，tenant_id
可为 null），消费方据此判断，无需区分来源。
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, Literal

import jwt

from identity_center.infrastructure.config import settings
from identity_center.infrastructure.utils import utc_now
from identity_center.security.jwt_keys import (
    active_kid,
    private_pem,
    public_pem,
    public_pem_for,
)

_ALG = "RS256"
LoginSurface = Literal["manager", "user"]


def issue_access_token(
    user_id: str,
    *,
    display_name: str | None = None,
    is_admin: bool = False,
    groups: list[str] | None = None,
    roles: list[str] | None = None,
    tenant_id: str | None = None,
    preferred_username: str | None = None,
    surface: LoginSurface = "manager",
) -> tuple[str, int]:
    """返回 (access_token, expires_in_seconds)。"""
    now = utc_now()
    ttl = int(settings.access_ttl_seconds)
    payload: dict[str, Any] = {
        "sub": user_id,
        "name": display_name or user_id,
        "is_admin": bool(is_admin),
        "groups": groups or [],
        "roles": roles or [],
        "tenant_id": tenant_id,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
        "jti": str(uuid.uuid4()),
        "typ": "access",
        "surface": surface,
    }
    # Stable upstream username for correlating legacy data (only when known).
    if preferred_username:
        payload["preferred_username"] = preferred_username
    token = jwt.encode(
        payload, private_pem(), algorithm=_ALG, headers={"kid": active_kid()}
    )
    return token, ttl


def decode_access_token(token: str) -> dict[str, Any]:
    """验签 + 校验 iss/aud/exp；按 JWT header 的 kid 选窗口内密钥。失败抛 jwt 异常。"""
    header = jwt.get_unverified_header(token)
    kid = header.get("kid") if isinstance(header, dict) else None
    key = public_pem_for(kid) if kid else public_pem()
    return jwt.decode(
        token,
        key,
        algorithms=[_ALG],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": ["exp", "iat", "sub"]},
    )
