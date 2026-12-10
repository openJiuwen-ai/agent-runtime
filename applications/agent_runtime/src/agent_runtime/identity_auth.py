"""identity_center JWT strict verification (active when ``GATEWAY_IDENTITY_CENTER_URL`` is set).

Same contract as agent-gateway: fetch/cache the public key from
``{GATEWAY_IDENTITY_CENTER_URL}/v1/auth/jwks`` (per-kid, with a single-PEM fallback at
``{GATEWAY_IDENTITY_CENTER_URL}/v1/auth/public_key``) and verify the RS256 internal JWT
(iss/aud/exp/sub/typ), producing ``LocalPrincipal``: ``user_id←sub``,
``organization_id←tenant_id``, ``roles←roles``. Configured URL = enabled; unset URL keeps
the middleware a no-op so behavior is unchanged.

Configuration (environment variables):
- ``GATEWAY_IDENTITY_CENTER_URL``: identity_center base URL (set = strict verification on)
Issuer/audience are fixed to the identity_center defaults (``openjiuwen-identity`` /
``openjiuwen``) and are not configurable per consumer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

import httpx
import jwt
from fastapi import Request
from fastapi.responses import JSONResponse
from openjiuwen_runtime.service import LocalPrincipal

logger = logging.getLogger("agent_runtime.identity_auth")

_CENTER_URL_ENV = "GATEWAY_IDENTITY_CENTER_URL"

_DEFAULT_ISSUER = "openjiuwen-identity"
_DEFAULT_AUDIENCE = "openjiuwen"
_PUBLIC_KEY_PATH = "/v1/auth/public_key"
_JWKS_PATH = "/v1/auth/jwks"
_KEY_CACHE_TTL_SECONDS = 300.0
_FETCH_TIMEOUT_SECONDS = 3.0
_LEEWAY_SECONDS = 30.0

# LocalPrincipal.organization_id must be non-empty; v1 is single-tenant, so this placeholder is used without a tenant.
_NO_TENANT = "no-tenant"
_DENIED_BODY = {"ok": False, "error_code": "UNAUTHORIZED", "error_message": "unauthorized"}
_UNAVAILABLE_BODY = {
    "ok": False,
    "error_code": "IDENTITY_CENTER_UNAVAILABLE",
    "error_message": "identity center unavailable",
}


def identity_center_url() -> str:
    return os.getenv(_CENTER_URL_ENV, "").strip().rstrip("/")


# Endpoints called by internal control planes (agent-gateway Runtime client and
# the Manager config-push client) without a user JWT; they are authenticated by
# service credentials (link binding / mTLS). This is the complete /api/session
# control surface — gateway calls route/touch/rebind, Manager calls
# config_sync/config_refresh/cleanup/register_pods/deregister_pods. These are
# exact paths, not a prefix, so a future user-facing endpoint under /api/session
# is not silently exempted.
_INTERNAL_CONTROL_PATHS = frozenset(
    {
        "/api/session/route",
        "/api/session/touch",
        "/api/session/rebind",
        "/api/session/config_sync",
        "/api/session/config_refresh",
        "/api/session/cleanup",
        "/api/session/register_pods",
        "/api/session/deregister_pods",
    }
)


def is_internal_control_path(path: str) -> bool:
    """Whether the path is a gateway control-plane endpoint exempt from user JWT."""
    return path in _INTERNAL_CONTROL_PATHS


class IdentityCenterJwtVerifier:
    """Verify identity_center-signed RS256 JWTs locally (cached keys + one rotation refetch)."""

    def __init__(
        self,
        base_url: str,
        *,
        issuer: str = _DEFAULT_ISSUER,
        audience: str = _DEFAULT_AUDIENCE,
        fetch_timeout_seconds: float = _FETCH_TIMEOUT_SECONDS,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._issuer = issuer
        self._audience = audience
        self._http = httpx.AsyncClient(
            timeout=max(0.5, float(fetch_timeout_seconds)),
            trust_env=False,
            follow_redirects=False,
        )
        self._public_pem: bytes | None = None
        self._key_fetched_at = 0.0
        self._jwks_cache: dict[str, Any] | None = None
        self._jwks_at = 0.0
        self._key_lock = asyncio.Lock()

    async def close(self) -> None:
        await self._http.aclose()

    async def _legacy_public_key(self) -> bytes:
        """Single-PEM fallback (compatible with older identity_center without /jwks)."""
        now = time.monotonic()
        if self._public_pem is not None and now - self._key_fetched_at < _KEY_CACHE_TTL_SECONDS:
            return self._public_pem
        async with self._key_lock:
            now = time.monotonic()
            if self._public_pem is not None and now - self._key_fetched_at < _KEY_CACHE_TTL_SECONDS:
                return self._public_pem
            response = await self._http.get(self._base_url + _PUBLIC_KEY_PATH)
            response.raise_for_status()
            pem = response.content
            # Only a parseable RSA public key may enter the cache (guard against caching an error page).
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import rsa

            key = serialization.load_pem_public_key(pem)
            if not isinstance(key, rsa.RSAPublicKey):
                raise TypeError("identity_center public key is not an RSA key")
            self._public_pem = pem
            self._key_fetched_at = time.monotonic()
            return pem

    async def _jwks(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._jwks_cache is not None and now - self._jwks_at < _KEY_CACHE_TTL_SECONDS:
            return self._jwks_cache
        async with self._key_lock:
            now = time.monotonic()
            if self._jwks_cache is not None and now - self._jwks_at < _KEY_CACHE_TTL_SECONDS:
                return self._jwks_cache
            response = await self._http.get(self._base_url + _JWKS_PATH)
            response.raise_for_status()
            data = response.json()
            keys = data.get("keys") if isinstance(data, dict) else None
            if not isinstance(keys, list) or not keys or any(
                not isinstance(key, dict) or key.get("kty") != "RSA" for key in keys
            ):
                raise ValueError("identity_center JWKS is invalid")
            self._jwks_cache = data
            self._jwks_at = time.monotonic()
            return data

    async def _signing_key_pem(self, kid: str) -> bytes:
        jwks = await self._jwks()
        for key in jwks.get("keys", []):
            if key.get("kid") == kid:
                try:
                    jwk_key = jwt.PyJWK.from_dict(key, algorithm="RS256").key
                except (jwt.PyJWTError, ValueError, KeyError, TypeError):
                    continue
                from cryptography.hazmat.primitives import serialization

                return jwk_key.public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
        raise jwt.InvalidKeyError(f"JWT signing key not found: {kid!r}")

    async def _verify_with_legacy_pem(self, token: str) -> dict[str, Any]:
        pem = await self._legacy_public_key()
        try:
            return _decode_token(token, pem, self._issuer, self._audience)
        except (jwt.InvalidSignatureError, jwt.DecodeError):
            # Only signature/decode failures may be a key rotation: refetch once.
            # Claims errors reject directly and never clear the shared key cache,
            # so a flood of bad kid-less tokens cannot amplify fetches to the IdP.
            self._public_pem = None
            pem = await self._legacy_public_key()
            return _decode_token(token, pem, self._issuer, self._audience)

    async def verify(self, token: str) -> dict[str, Any]:
        """Verify the signature and iss/aud/exp/sub/typ.

        JWKS first (per-kid key selection, supports the rotation overlap window);
        single-PEM fallback when the kid is absent or the JWKS is unavailable.
        The cache is refreshed once on key rotation.
        """
        header = jwt.get_unverified_header(token)
        kid = header.get("kid") if isinstance(header, dict) else None
        if not kid:
            return await self._verify_with_legacy_pem(token)
        try:
            pem = await self._signing_key_pem(kid)
            return _decode_token(token, pem, self._issuer, self._audience)
        except jwt.InvalidKeyError:
            self._jwks_cache = None
            pem = await self._signing_key_pem(kid)
            return _decode_token(token, pem, self._issuer, self._audience)
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return await self._verify_with_legacy_pem(token)


def _decode_token(
    token: str,
    public_pem: bytes,
    issuer: str,
    audience: str,
) -> dict[str, Any]:
    claims = jwt.decode(
        token,
        public_pem,
        algorithms=["RS256"],
        issuer=issuer,
        audience=audience,
        leeway=_LEEWAY_SECONDS,
        options={"require": ["exp", "iat", "sub"]},
    )
    if claims.get("typ", "Bearer") != "access":
        raise jwt.InvalidTokenError("JWT typ must be access")
    groups = claims.get("groups", [])
    if not isinstance(groups, list) or any(not isinstance(group, str) for group in groups):
        raise jwt.InvalidTokenError("invalid groups claim")
    return claims


def principal_from_claims(claims: dict[str, Any]) -> LocalPrincipal:
    """JWT claims → LocalPrincipal（tenant_id→organization_id、roles→roles）。"""
    user_id = str(claims.get("sub") or "").strip()
    tenant_id = str(claims.get("tenant_id") or "").strip()
    display_name = str(claims.get("name") or user_id).strip() or user_id
    roles = tuple(
        str(role) for role in (claims.get("roles") or []) if str(role).strip()
    )
    return LocalPrincipal(
        user_id=user_id,
        organization_id=tenant_id or _NO_TENANT,
        display_name=display_name,
        roles=roles,
        auth_source="identity_center",
    )


def _extract_token(request: Request) -> str:
    authorization = str(request.headers.get("authorization") or "").strip()
    if authorization.startswith("Bearer "):
        return authorization[7:].strip()
    user_token = str(request.headers.get("x-user-token") or "").strip()
    if user_token.startswith("Bearer "):
        return user_token[7:].strip()
    return user_token


_shared_verifier: IdentityCenterJwtVerifier | None = None


def get_identity_center_verifier() -> IdentityCenterJwtVerifier:
    """Process-wide singleton; fails at startup when configuration is missing — no silent fallback."""
    global _shared_verifier
    if _shared_verifier is None:
        base_url = identity_center_url()
        if not base_url:
            raise RuntimeError(
                "identity_center verification requires GATEWAY_IDENTITY_CENTER_URL"
            )
        _shared_verifier = IdentityCenterJwtVerifier(base_url)
    return _shared_verifier


def build_identity_auth_middleware(*, verifier: IdentityCenterJwtVerifier | None = None):
    """Build the http middleware: strictly verify the identity_center JWT, 401 on failure (fail-closed).

    No-op when ``GATEWAY_IDENTITY_CENTER_URL`` is unset (behavior unchanged). On success
    the ``LocalPrincipal`` is attached to ``request.state.principal`` for handlers /
    downstream tenant isolation.
    """

    async def middleware(request: Request, call_next):
        if not identity_center_url():
            return await call_next(request)
        active = verifier if verifier is not None else get_identity_center_verifier()
        token = _extract_token(request)
        if not token:
            return JSONResponse(status_code=401, content=_DENIED_BODY)
        try:
            claims = await active.verify(token)
        except (httpx.HTTPError, TimeoutError):
            # identity_center unreachable / key fetch failed: this is an upstream
            # outage, not an invalid credential — 503 so clients do not treat the
            # request as logged out and clear their session.
            logger.warning(
                "identity auth unavailable: remote=%s path=%s",
                request.client.host if request.client else "",
                request.url.path,
            )
            return JSONResponse(status_code=503, content=_UNAVAILABLE_BODY)
        except Exception:  # noqa: BLE001 — invalid signature/claims → reject as unauthorized
            logger.warning(
                "identity auth rejected: remote=%s path=%s",
                request.client.host if request.client else "",
                request.url.path,
            )
            return JSONResponse(status_code=401, content=_DENIED_BODY)
        # User plane: manager-surface tokens must not reach runtime business APIs.
        if str(claims.get("surface") or "").strip() != "user":
            logger.warning(
                "identity auth rejected (surface): remote=%s path=%s",
                request.client.host if request.client else "",
                request.url.path,
            )
            return JSONResponse(status_code=401, content=_DENIED_BODY)
        principal = principal_from_claims(claims)
        request.state.principal = principal
        # Overwrite the client-declared identity with the verified principal so the
        # business layer cannot be tricked into routing another user's resources.
        # bot_id/gateway_id remain client-declared (resource context) for later checks.
        # group_id is always taken from the verified principal (a tenantless user
        # gets the no-tenant placeholder) — a client-supplied group is never kept.
        body = await request.body()
        if body:
            try:
                payload = json.loads(body)
            except (ValueError, TypeError):
                return JSONResponse(status_code=401, content=_DENIED_BODY)
            if isinstance(payload, dict):
                metadata = payload.get("metadata")
                if not isinstance(metadata, dict):
                    metadata = {}
                metadata["user_id"] = principal.user_id
                extra = metadata.get("extra")
                if not isinstance(extra, dict):
                    extra = {}
                extra["group_id"] = principal.organization_id
                metadata["extra"] = extra
                payload["metadata"] = metadata
                request._body = json.dumps(payload).encode("utf-8")
        return await call_next(request)

    return middleware


__all__ = [
    "IdentityCenterJwtVerifier",
    "build_identity_auth_middleware",
    "get_identity_center_verifier",
    "identity_center_url",
    "is_internal_control_path",
    "principal_from_claims",
]
