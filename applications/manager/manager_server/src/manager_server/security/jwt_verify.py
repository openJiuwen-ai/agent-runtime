"""资源服务器侧 JWT 验签：从认证服务拉 RS256 公钥(缓存),本地校验 access JWT。

Manager 只验证 Identity 签发的 access JWT 并读取身份 claims（sub / groups / name），
产品权限由 Manager 本地角色决定。公钥首次使用时拉取并缓存；拉取走 httpx trust_env=False，
不读环境代理（与本仓库其它本机调用一致）。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from typing import Any
from urllib.parse import urlsplit

import httpx
import jwt

from manager_server.infrastructure.config import settings
from manager_server.infrastructure.logger import get_logger

_log = get_logger(__name__)
_ALG = "RS256"

_public_pem: bytes | None = None
_lock = asyncio.Lock()


class PublicKeyUnavailableError(RuntimeError):
    """Identity public key cannot be obtained; never bypass authentication."""


def _normalized_fingerprint(value: str) -> str:
    return "".join(ch for ch in (value or "").strip().lower() if ch not in ":- ")


def validate_public_key_source() -> None:
    """Validate the configured public-key URL transport before startup/use."""
    url = (settings.identity_public_key_url or "").strip()
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("IDENTITY_PUBLIC_KEY_URL must be an http(s) URL")
    fingerprint = _normalized_fingerprint(settings.identity_public_key_sha256)
    if fingerprint and (
        len(fingerprint) != 64 or any(ch not in "0123456789abcdef" for ch in fingerprint)
    ):
        raise ValueError("IDENTITY_PUBLIC_KEY_SHA256 must be a 64-character hex digest")
    if parsed.scheme != "https" and not fingerprint and not settings.identity_public_key_allow_insecure_http:
        raise ValueError(
            "IDENTITY_PUBLIC_KEY_URL must use https://; plain HTTP requires "
            "IDENTITY_PUBLIC_KEY_SHA256 pinning or explicit "
            "IDENTITY_PUBLIC_KEY_ALLOW_INSECURE_HTTP=true"
        )


def _verify_public_key_fingerprint(content: bytes) -> None:
    expected = _normalized_fingerprint(settings.identity_public_key_sha256)
    if not expected:
        return
    actual = hashlib.sha256(content).hexdigest()
    if not hmac.compare_digest(actual, expected):
        raise PublicKeyUnavailableError("identity public key fingerprint mismatch")


async def _fetch_public_pem() -> bytes:
    validate_public_key_source()
    if not settings.identity_public_key_url.strip().lower().startswith("https://"):
        _log.warning(
            "[jwt] fetching identity public key over insecure HTTP",
            url=settings.identity_public_key_url,
            pinned=bool(_normalized_fingerprint(settings.identity_public_key_sha256)),
        )
    verify: bool | str = settings.identity_public_key_ca_file.strip() or True
    last_exc: Exception | None = None
    async with httpx.AsyncClient(trust_env=False, timeout=5.0, verify=verify) as client:
        for attempt in range(1, 6):
            try:
                resp = await client.get(settings.identity_public_key_url)
                resp.raise_for_status()
                content = resp.content
                _verify_public_key_fingerprint(content)
                return content
            except PublicKeyUnavailableError:
                raise
            except Exception as e:  # noqa: BLE001
                last_exc = e
                _log.warning("[jwt] fetch public key failed", attempt=attempt, err=str(e))
                if attempt < 5:
                    await asyncio.sleep(min(2 ** (attempt - 1), 8))
    raise PublicKeyUnavailableError("cannot fetch identity public key") from last_exc


async def get_public_pem(force: bool = False) -> bytes:
    global _public_pem
    if _public_pem is not None and not force:
        return _public_pem
    async with _lock:
        if _public_pem is None or force:
            _public_pem = await _fetch_public_pem()
            _log.info("[jwt] loaded identity public key", url=settings.identity_public_key_url)
    return _public_pem


async def decode_token(token: str) -> dict[str, Any]:
    """验签 + 校验 iss/aud/exp；失败抛 jwt.PyJWTError。返回 claims。

    若用 缓存公钥 解码失败（可能认证服务轮换了密钥），强制刷新一次再试。
    """

    def decode(pem: bytes) -> dict[str, Any]:
        try:
            claims = jwt.decode(
                token,
                pem,
                algorithms=[_ALG],
                audience=settings.jwt_audience,
                issuer=settings.jwt_issuer,
                options={"require": ["exp", "iat", "sub", "iss", "aud", "typ"]},
            )
        except (TypeError, ValueError) as exc:
            raise jwt.InvalidTokenError("malformed claims") from exc
        if any(type(claims[field]) is not int for field in ("exp", "iat")):
            raise jwt.InvalidTokenError("integer timestamps required")
        if claims["typ"] != "access":
            raise jwt.InvalidTokenError("access token required")
        if not isinstance(claims["sub"], str) or not claims["sub"].strip():
            raise jwt.InvalidTokenError("non-empty subject required")
        groups = claims.get("groups", [])
        if not isinstance(groups, list) or any(not isinstance(group, str) for group in groups):
            raise jwt.InvalidTokenError("invalid groups claim")
        return claims

    pem = await get_public_pem()
    try:
        return decode(pem)
    except jwt.InvalidSignatureError:
        pem = await get_public_pem(force=True)
        return decode(pem)
