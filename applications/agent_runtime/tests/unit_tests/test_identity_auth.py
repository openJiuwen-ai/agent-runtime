"""identity_auth: GATEWAY_IDENTITY_CENTER_URL-gated verification + LocalPrincipal mapping."""

from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import jwt
import pytest
from agent_runtime.identity_auth import (
    IdentityCenterJwtVerifier,
    build_identity_auth_middleware,
    identity_center_url,
    is_internal_control_path,
    principal_from_claims,
)
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "openjiuwen-identity"
AUDIENCE = "openjiuwen"
CENTER_URL = "http://identity-center:8770"


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def _token(private_pem, **changes):
    now = int(time.time())
    claims = {
        "sub": "fuser_abc123",
        "name": "Alice Chen",
        "is_admin": False,
        "groups": ["federated-keycloak"],
        "roles": ["member", "admin"],
        "tenant_id": "jiuwen-finance",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 300,
        "jti": "jti",
        "typ": "access",
        "surface": "user",
    }
    claims.update(changes)
    return jwt.encode(claims, private_pem, algorithm="RS256")


@asynccontextmanager
async def _verifier_with_transport(handler):
    verifier = IdentityCenterJwtVerifier(CENTER_URL)
    await verifier._http.aclose()
    verifier._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        yield verifier
    finally:
        await verifier._http.aclose()


def _key_handler(public_pem):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        assert request.url.path == "/v1/auth/public_key"
        return httpx.Response(200, content=public_pem)

    return handler, calls


class _FakeRequest:
    def __init__(self, headers=None, path="/api/session/route", body=b""):
        self.headers = headers or {}
        self.client = None
        self.url = SimpleNamespace(path=path)
        self.state = SimpleNamespace()
        self._body = body

    async def body(self):
        return self._body


class TestSwitch:

    def test_default_off(self, monkeypatch):
        monkeypatch.delenv("GATEWAY_IDENTITY_CENTER_URL", raising=False)
        assert identity_center_url() == ""

    def test_enabled_when_url_set(self, monkeypatch):
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", CENTER_URL)
        assert identity_center_url() == CENTER_URL

    def test_url_trimmed(self, monkeypatch):
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "http://identity-center:8770/")
        assert identity_center_url() == CENTER_URL

    def test_blank_url_treated_as_off(self, monkeypatch):
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "   ")
        assert identity_center_url() == ""


class TestInternalControlPaths:

    def test_full_internal_control_surface_is_exempt(self):
        # gateway Runtime client + Manager config-push: the complete /api/session
        # control plane is service-authenticated (link binding/mTLS), not user JWT.
        for path in (
            "/api/session/route",
            "/api/session/touch",
            "/api/session/rebind",
            "/api/session/config_sync",
            "/api/session/config_refresh",
            "/api/session/cleanup",
            "/api/session/register_pods",
            "/api/session/deregister_pods",
        ):
            assert is_internal_control_path(path) is True

    def test_non_control_paths_stay_protected(self):
        # Exact paths only — a prefix match must not exempt future endpoints.
        for path in (
            "/api/session/route/extra",
            "/api/session/other",
            "/api/session",
            "/healthz",
            "/visualization/stats",
            "/api/other",
        ):
            assert is_internal_control_path(path) is False


class TestPrincipalMapping:

    def test_maps_claims(self):
        principal = principal_from_claims(
            {
                "sub": "u1",
                "name": "Alice",
                "tenant_id": "jiuwen-finance",
                "roles": ["member", "admin"],
            }
        )
        assert principal.user_id == "u1"
        assert principal.organization_id == "jiuwen-finance"
        assert principal.display_name == "Alice"
        assert principal.roles == ("member", "admin")
        assert principal.auth_source == "identity_center"

    def test_missing_tenant_falls_back(self):
        principal = principal_from_claims({"sub": "u1", "name": "Alice"})
        assert principal.organization_id == "no-tenant"
        assert principal.roles == ()

    def test_missing_name_falls_back_to_sub(self):
        principal = principal_from_claims({"sub": "u1"})
        assert principal.display_name == "u1"


class TestVerifier:

    @pytest.mark.asyncio
    async def test_valid_token(self):
        private_pem, public_pem = _keypair()
        handler, calls = _key_handler(public_pem)
        async with _verifier_with_transport(handler) as verifier:
            claims = await verifier.verify(_token(private_pem))
        assert claims["sub"] == "fuser_abc123"
        assert calls["n"] == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "changes",
        [
            {"iss": "https://untrusted.example"},
            {"aud": "wrong"},
            {"exp": int(time.time()) - 120},
            {"typ": "ID"},
            {"groups": "admin"},
            {"groups": [1]},
        ],
    )
    async def test_invalid_claims(self, changes):
        private_pem, public_pem = _keypair()
        handler, _ = _key_handler(public_pem)
        async with _verifier_with_transport(handler) as verifier:
            with pytest.raises(jwt.PyJWTError):
                await verifier.verify(_token(private_pem, **changes))

    @pytest.mark.asyncio
    async def test_forged_signature(self):
        _, public_pem = _keypair()
        other_private, _ = _keypair()
        handler, _ = _key_handler(public_pem)
        async with _verifier_with_transport(handler) as verifier:
            with pytest.raises(jwt.PyJWTError):
                await verifier.verify(_token(other_private))

    @pytest.mark.asyncio
    async def test_key_rotation_refetches(self):
        _, pub1 = _keypair()
        priv2, pub2 = _keypair()
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, content=pub1 if calls["n"] == 1 else pub2)

        async with _verifier_with_transport(handler) as verifier:
            claims = await verifier.verify(_token(priv2))
        assert claims["sub"] == "fuser_abc123"
        assert calls["n"] == 2


class TestMiddleware:

    @pytest.mark.asyncio
    async def test_disabled_is_noop(self, monkeypatch):
        monkeypatch.delenv("GATEWAY_IDENTITY_CENTER_URL", raising=False)
        called = {"n": 0}

        async def call_next(request):
            called["n"] += 1
            return "next"

        request = _FakeRequest()
        response = await build_identity_auth_middleware()(request, call_next)
        assert response == "next"
        assert called["n"] == 1
        assert not hasattr(request.state, "principal")

    @pytest.mark.asyncio
    async def test_enabled_missing_token_401(self, monkeypatch):
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", CENTER_URL)
        _, public_pem = _keypair()
        handler, _ = _key_handler(public_pem)

        async def call_next(request):
            raise AssertionError("must not reach handler")

        async with _verifier_with_transport(handler) as verifier:
            response = await build_identity_auth_middleware(verifier=verifier)(
                _FakeRequest(), call_next
            )
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_enabled_identity_center_unavailable_503(self, monkeypatch):
        """An unreachable identity_center is an upstream outage (503), not a logged-out client."""
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", CENTER_URL)
        private_pem, _ = _keypair()
        token = _token(private_pem)  # valid JWT shape (no kid) → triggers a key fetch

        def dead_handler(request):
            raise httpx.ConnectError("connection refused", request=request)

        async def call_next(request):
            raise AssertionError("must not reach handler")

        async with _verifier_with_transport(dead_handler) as verifier:
            response = await build_identity_auth_middleware(verifier=verifier)(
                _FakeRequest(headers={"authorization": f"Bearer {token}"}),
                call_next,
            )
        assert response.status_code == 503

    @pytest.mark.asyncio
    async def test_enabled_valid_token_sets_principal(self, monkeypatch):
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", CENTER_URL)
        private_pem, public_pem = _keypair()
        handler, _ = _key_handler(public_pem)
        outcome = {}

        async def call_next(request):
            outcome["principal"] = request.state.principal
            return "ok"

        request = _FakeRequest(
            headers={"authorization": f"Bearer {_token(private_pem)}"},
            body=json.dumps(
                {
                    "type": "req",
                    "metadata": {
                        "request_id": "r1",
                        "user_id": "spoofed-user",
                        "bot_id": "bot-1",
                        "extra": {"group_id": "spoofed-group"},
                    },
                }
            ).encode("utf-8"),
        )
        async with _verifier_with_transport(handler) as verifier:
            response = await build_identity_auth_middleware(verifier=verifier)(
                request, call_next
            )
        assert response == "ok"
        principal = outcome["principal"]
        assert principal.user_id == "fuser_abc123"
        assert principal.organization_id == "jiuwen-finance"
        # The client-declared identity is overwritten by the verified principal;
        # bot_id (resource context) is preserved.
        rewritten = json.loads(request._body)
        assert rewritten["metadata"]["user_id"] == "fuser_abc123"
        assert rewritten["metadata"]["extra"]["group_id"] == "jiuwen-finance"
        assert rewritten["metadata"]["bot_id"] == "bot-1"

    @pytest.mark.asyncio
    async def test_enabled_invalid_token_401(self, monkeypatch):
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", CENTER_URL)
        _, public_pem = _keypair()
        other_private, _ = _keypair()
        handler, _ = _key_handler(public_pem)

        async def call_next(request):
            raise AssertionError("must not reach handler")

        request = _FakeRequest(
            headers={"authorization": f"Bearer {_token(other_private)}"}
        )
        async with _verifier_with_transport(handler) as verifier:
            response = await build_identity_auth_middleware(verifier=verifier)(
                request, call_next
            )
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_enabled_manager_surface_401(self, monkeypatch):
        """Manager-surface tokens must not reach the user business plane (surface contract)."""
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", CENTER_URL)
        private_pem, public_pem = _keypair()
        handler, _ = _key_handler(public_pem)

        async def call_next(request):
            raise AssertionError("must not reach handler")

        request = _FakeRequest(
            headers={
                "authorization": f"Bearer {_token(private_pem, surface='manager')}"
            }
        )
        async with _verifier_with_transport(handler) as verifier:
            response = await build_identity_auth_middleware(verifier=verifier)(
                request, call_next
            )
        assert response.status_code == 401
        assert not hasattr(request.state, "principal")

    @pytest.mark.asyncio
    async def test_enabled_null_tenant_overwrites_client_group(self, monkeypatch):
        """A tenantless token must not let the client pick a group domain — group_id is overwritten."""
        monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", CENTER_URL)
        private_pem, public_pem = _keypair()
        handler, _ = _key_handler(public_pem)
        outcome = {}

        async def call_next(request):
            outcome["principal"] = request.state.principal
            return "ok"

        request = _FakeRequest(
            headers={"authorization": f"Bearer {_token(private_pem, tenant_id=None)}"},
            body=json.dumps(
                {
                    "type": "req",
                    "metadata": {
                        "request_id": "r1",
                        "user_id": "spoofed-user",
                        "extra": {"group_id": "spoofed-group"},
                    },
                }
            ).encode("utf-8"),
        )
        async with _verifier_with_transport(handler) as verifier:
            response = await build_identity_auth_middleware(verifier=verifier)(
                request, call_next
            )
        assert response == "ok"
        assert outcome["principal"].organization_id == "no-tenant"
        rewritten = json.loads(request._body)
        assert rewritten["metadata"]["extra"]["group_id"] == "no-tenant"


def _b64url_int(value: int) -> str:
    import base64

    raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _jwk(public_pem, kid):
    from cryptography.hazmat.primitives import serialization

    numbers = serialization.load_pem_public_key(public_pem).public_numbers()
    return {"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256",
            "n": _b64url_int(numbers.n), "e": _b64url_int(numbers.e)}


def _token_with_kid(private_pem, kid, **changes):
    now = int(time.time())
    claims = {"sub": "fuser_abc123", "name": "Alice Chen", "roles": ["member"],
              "tenant_id": "jiuwen-finance", "iss": ISSUER, "aud": AUDIENCE,
              "iat": now, "exp": now + 300, "jti": "jti", "typ": "access", "surface": "user"}
    claims.update(changes)
    return jwt.encode(claims, private_pem, algorithm="RS256", headers={"kid": kid})


class TestJwks:

    @pytest.mark.asyncio
    async def test_verifies_by_kid(self):
        priv1, pub1 = _keypair()
        priv2, pub2 = _keypair()

        def handler(request):
            assert request.url.path == "/v1/auth/jwks"
            return httpx.Response(200, json={"keys": [_jwk(pub1, "k1"), _jwk(pub2, "k2")]})

        async with _verifier_with_transport(handler) as verifier:
            assert (await verifier.verify(_token_with_kid(priv1, "k1")))["sub"] == "fuser_abc123"
            assert (await verifier.verify(_token_with_kid(priv2, "k2")))["sub"] == "fuser_abc123"

    @pytest.mark.asyncio
    async def test_unknown_kid_rejected(self):
        priv1, pub1 = _keypair()

        def handler(request):
            return httpx.Response(200, json={"keys": [_jwk(pub1, "k1")]})

        async with _verifier_with_transport(handler) as verifier:
            with pytest.raises(jwt.PyJWTError):
                await verifier.verify(_token_with_kid(priv1, "nope"))

    @pytest.mark.asyncio
    async def test_jwks_unavailable_falls_back_to_pem(self):
        priv1, pub1 = _keypair()

        def handler(request):
            if request.url.path == "/v1/auth/jwks":
                return httpx.Response(404)
            assert request.url.path == "/v1/auth/public_key"
            return httpx.Response(200, content=pub1)

        async with _verifier_with_transport(handler) as verifier:
            # A legacy token without a kid → single-PEM fallback
            assert (await verifier.verify(_token(priv1)))["sub"] == "fuser_abc123"
