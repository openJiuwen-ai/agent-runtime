"""资源服务器侧 JWT 验签：从认证服务拉 RS256 公钥（缓存），本地校验 access JWT。

Manager 只验证 Identity 签发的 access JWT 并读取身份 claims（sub / groups / name），
产品权限由 Manager 本地角色决定。验签 JWKS 优先（按 JWT header 的 kid 选钥，支持
密钥轮换重叠窗口）；JWKS 可用但没有该 kid → 拒绝；仅 JWKS 不可用时单 PEM 兜底
（旧版认证服务）。公钥首次使用时拉取并缓存；拉取走 httpx trust_env=False，
不读环境代理（与本仓库其它本机调用一致）。
"""

from __future__ import annotations

import asyncio
import time as _time
from typing import Any

import httpx
import jwt

from manager_server.infrastructure.config import settings
from manager_server.infrastructure.logger import get_logger

_log = get_logger(__name__)
_ALG = "RS256"
_CACHE_TTL_SECONDS = 300.0

_public_pem: bytes | None = None
_public_pem_at: float = 0.0
_jwks_cache: dict[str, Any] | None = None
_jwks_at: float = 0.0
_lock = asyncio.Lock()


class PublicKeyUnavailableError(RuntimeError):
    """Identity public key cannot be obtained; never bypass authentication."""


async def _get_with_retry(url: str) -> httpx.Response:
    """GET 一个 URL，5 次退避重试；最终失败抛 PublicKeyUnavailableError。"""
    last_exc: Exception | None = None
    async with httpx.AsyncClient(trust_env=False, timeout=5.0) as client:
        for attempt in range(1, 6):
            try:
                resp = await client.get(url)
                if resp.status_code in (404, 405):
                    raise PublicKeyUnavailableError(
                        f"identity key endpoint is unavailable: HTTP {resp.status_code}"
                    )
                resp.raise_for_status()
                return resp
            except PublicKeyUnavailableError:
                raise
            except Exception as e:  # noqa: BLE001
                last_exc = e
                _log.warning(
                    "[jwt] fetch identity key failed",
                    url=url,
                    attempt=attempt,
                    err=str(e),
                )
                if attempt < 5:
                    await asyncio.sleep(min(2 ** (attempt - 1), 8))
    raise PublicKeyUnavailableError("cannot fetch identity public key") from last_exc


async def get_public_pem(force: bool = False) -> bytes:
    """兼容入口：active 单 PEM（TTL 缓存）；force 强制刷新。"""
    global _public_pem, _public_pem_at
    now = _time.monotonic()
    if _public_pem is not None and not force and now - _public_pem_at < _CACHE_TTL_SECONDS:
        return _public_pem
    async with _lock:
        now = _time.monotonic()
        if _public_pem is not None and not force and now - _public_pem_at < _CACHE_TTL_SECONDS:
            return _public_pem
        _public_pem = (await _get_with_retry(settings.identity_public_key_url)).content
        _public_pem_at = _time.monotonic()
        _log.info("[jwt] loaded identity public key", url=settings.identity_public_key_url)
    return _public_pem


async def _fetch_jwks() -> dict[str, Any]:
    resp = await _get_with_retry(settings.identity_jwks_url)
    data = resp.json()
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list) or not keys or any(
        not isinstance(key, dict) or key.get("kty") != "RSA" for key in keys
    ):
        raise PublicKeyUnavailableError("identity JWKS is invalid")
    return data


async def _signing_pem_for(kid: str, force: bool = False) -> bytes:
    """JWKS 按 kid 取公钥 PEM；kid 缺失/未命中抛 PyJWTError。"""
    global _jwks_cache, _jwks_at
    now = _time.monotonic()
    if _jwks_cache is None or force or now - _jwks_at >= _CACHE_TTL_SECONDS:
        async with _lock:
            now = _time.monotonic()
            if _jwks_cache is None or force or now - _jwks_at >= _CACHE_TTL_SECONDS:
                _jwks_cache = await _fetch_jwks()
                _jwks_at = _time.monotonic()
    for key in _jwks_cache.get("keys", []):
        if key.get("kid") == kid:
            try:
                jwk_key = jwt.PyJWK.from_dict(key, algorithm=_ALG).key
            except (jwt.PyJWTError, ValueError, KeyError, TypeError):
                continue
            from cryptography.hazmat.primitives import serialization

            return jwk_key.public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
    raise jwt.InvalidKeyError(f"identity signing key not found: {kid!r}")


async def _resolve_signing_pem(token: str) -> tuple[bytes, bool]:
    """按 JWT header 的 kid 从 JWKS 选钥；返回 (公钥, 是否来自 JWKS)。

    契约（docs/DBS-Jiuwen-JWT契约测试向量.md K2）：JWKS 可用但没有该 kid →
    拒绝（清缓存重取一次仍无即抛 InvalidKeyError，不回落单 PEM）；仅 JWKS
    不可用（网络/非法响应）→ 单 PEM 兜底。
    """
    header = jwt.get_unverified_header(token)
    kid = header.get("kid") if isinstance(header, dict) else None
    if not kid:
        return await get_public_pem(), False
    try:
        return await _signing_pem_for(kid), True
    except jwt.InvalidKeyError:
        # 轮换：清 JWKS 缓存重取一次；仍无该 kid → 拒绝（抛 InvalidKeyError）。
        return await _signing_pem_for(kid, force=True), True
    except PublicKeyUnavailableError:
        # JWKS 不可用 → 单 PEM 兜底（旧版 identity_center）。
        return await get_public_pem(force=True), False


async def decode_token(token: str) -> dict[str, Any]:
    """验签 + 校验 iss/aud/exp；失败抛 jwt.PyJWTError。返回 claims。

    只有签名/解码失败（可能是认证服务轮换了密钥）才强制刷新一次公钥重试；
    exp/iss/aud/typ 等声明错误直接拒绝，不触发网络重取。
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

    from_jwks = False
    try:
        pem, from_jwks = await _resolve_signing_pem(token)
        return decode(pem)
    except (jwt.InvalidSignatureError, jwt.DecodeError):
        # 密钥轮换：仅签名/解码失败时强制刷新后重试一次。
        header = jwt.get_unverified_header(token)
        kid = header.get("kid") if isinstance(header, dict) else None
        if kid and from_jwks:
            # A token that already selected a JWKS key must not fall back to the
            # unrelated single-PEM endpoint after a signature mismatch.
            return decode(await _signing_pem_for(kid, force=True))
        return decode(await get_public_pem(force=True))
