"""Final-route coverage and real signed JWT / local role boundary tests.

Only the database and Identity public-key transport are supplied by this fixture;
authentication and authorization dependencies are never overridden.
"""

from __future__ import annotations

import re
import time
from datetime import timedelta

import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient, Response
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler

from manager_server.core.authz import AuthzService
from manager_server.infrastructure.config import Settings, settings
from manager_server.infrastructure.db import get_db_handler
from manager_server.infrastructure.utils import utc_now
from manager_server.models.authz_models import AUTHZ_ROLE_USER_TABLE_DEF
from manager_server.models.table_init import init_all_tables
from manager_server.routers.auth_guards import get_current_user, require_admin, require_user_surface
from manager_server.routers.register import router_register
from manager_server.security import jwt_verify

PUBLIC = {
    ("GET", "/"),
    ("GET", "/api/health"),
    ("GET", "/api/dev-mode"),
    ("GET", "/api/manager-ws/status"),
    ("DELETE", "/api/v1/user-console/active-cluster"),
}
# Identity enforces the policy of each relayed endpoint (login, session or directory).
IDENTITY_DELEGATED = {
    (method, "/idp/v1/{path:path}")
    for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
}
# Each exception needs an explicit ownership/admission regression test. New
# token-only management routes must not silently pass the coverage assertion.
USER_SCOPED = {
    ("GET", "/api/v1/authz/me"),
    ("GET", "/api/v1/user-console/agent-contexts"),
    ("POST", "/api/v1/user-console/active-cluster"),
    ("GET", "/api/v1/user-console/user-face-upstream"),
    ("POST", "/api/v1/user-console/workspace/expand-requests"),
    ("GET", "/api/v1/user-console/approvals/candidates"),
    ("GET", "/api/v1/user-console/approvals/mine"),
    ("POST", "/api/v1/user-console/approvals/{order_num}/cancel"),
    ("GET", "/api/v1/user-console/skills/upload-requests"),
    ("POST", "/api/v1/user-console/skills/upload-requests"),
    ("GET", "/api/v1/user-console/skills/upload-requests/active"),
    ("GET", "/api/v1/user-console/skills/upload-requests/{order_num}"),
    ("POST", "/api/v1/user-console/skills/upload-requests/{order_num}/install-result"),
}
LEGACY_MODULES = {
    "template_routers",
    "import_export_routers",
    "instance_resource_routers",
    "instance_routers",
    "application_config_routers",
    "instance_access_routers",
}


def make_app():
    app = FastAPI()
    router_register(app)
    return app


def calls(dependant):
    yield dependant.call
    for child in dependant.dependencies:
        yield from calls(child)


def routes(app):
    return [route for route in app.routes if isinstance(route, APIRoute)]


def assert_route_policy(app):
    observed = set()
    for route in routes(app):
        dependencies = set(calls(route.dependant))
        permissions = {getattr(call, "required_permission", None) for call in dependencies} - {None}
        for method in route.methods:
            key = (method, route.path)
            assert key not in observed, f"duplicate route: {key}"
            observed.add(key)
            if key in PUBLIC or key in IDENTITY_DELEGATED:
                assert get_current_user not in dependencies, key
                assert require_admin not in dependencies and not permissions, key
                continue
            assert get_current_user in dependencies, f"missing authentication: {key}"
            if key in USER_SCOPED:
                assert require_admin not in dependencies and not permissions, key
                if route.path.startswith("/api/v1/user-console/"):
                    assert require_user_surface in dependencies, key
            elif route.endpoint.__module__.rsplit(".", 1)[-1] in LEGACY_MODULES:
                assert require_admin in dependencies, f"missing legacy admin guard: {key}"
            else:
                assert permissions or require_admin in dependencies, (
                    f"missing authorization policy: {key}"
                )
                if permissions:
                    assert require_admin not in dependencies, (
                        f"permission API under admin subtree: {key}"
                    )
                    module = route.endpoint.__module__.rsplit(".", 1)[-1]
                    expected = {
                        "authz_routers": "iam:role:read" if method == "GET" else "iam:role:write",
                        "quota_routers": "quota:read" if method == "GET" else "quota:write",
                        "approval_routers": "approval:read" if method == "GET" else "approval:act",
                    }.get(module)
                    if expected:
                        assert permissions == {expected}, f"wrong permission for method: {key}"
    assert PUBLIC | USER_SCOPED | IDENTITY_DELEGATED <= observed


def test_final_route_authentication_and_authorization_coverage():
    assert_route_policy(make_app())


def test_application_factories_do_not_accumulate_routes():
    first, second = make_app(), make_app()
    assert [(r.path, r.methods) for r in routes(first)] == [
        (r.path, r.methods) for r in routes(second)
    ]
    assert_route_policy(second)


def test_coverage_rejects_future_unclassified_routes():
    app = make_app()

    @app.get("/api/v1/future")
    async def future():
        return {}

    with pytest.raises(AssertionError, match="missing authentication"):
        assert_route_policy(app)

    app.routes.pop()
    app.add_api_route(
        "/api/v1/future", future, methods=["GET"], dependencies=[Depends(get_current_user)]
    )
    with pytest.raises(AssertionError, match="missing authorization policy"):
        assert_route_policy(app)


def test_identity_jwks_url_is_derived_from_public_key_url(monkeypatch):
    monkeypatch.setenv(
        "IDENTITY_PUBLIC_KEY_URL",
        "https://identity.example/v1/auth/public_key",
    )
    monkeypatch.delenv("IDENTITY_JWKS_URL", raising=False)

    config = Settings(_env_file=None)

    assert config.identity_jwks_url == "https://identity.example/v1/auth/jwks"


@pytest.fixture(name="signing_key", scope="module")
def signing_key_fixture():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(key, subject="regular", **changes):
    now = int(time.time())
    claims = {
        "sub": subject,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "exp": now + 600,
        "iat": now,
        "typ": "access",
        "surface": "manager",
        "groups": [],
        "is_admin": False,
    }
    claims.update(changes)
    return jwt.encode(claims, key, algorithm="RS256")


@pytest_asyncio.fixture(name="secure_api")
async def secure_api_fixture(tmp_path, monkeypatch, signing_key):
    handler = SQLiteHandler(str(tmp_path / "security.db"))
    await handler.init_database()
    await handler.connect()
    await init_all_tables(handler)
    app = make_app()

    def current_db_handler():
        return handler

    app.dependency_overrides[get_db_handler] = current_db_handler
    pem = signing_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setattr(jwt_verify, "_public_pem", pem)
    # The signing key is "already fetched": the TTL check needs _public_pem_at,
    # otherwise every request refetches from the (absent) identity_center.
    monkeypatch.setattr(jwt_verify, "_public_pem_at", time.monotonic())
    monkeypatch.setattr(settings, "workspace_quota_enabled", True)

    async def unexpected_push(*args, **kwargs):
        pytest.fail("denied requests must not reach Gateway/Runtime transport")

    monkeypatch.setattr("manager_server.manager_config_push.client.http_request", unexpected_push)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        yield client, handler
    await handler.disconnect()


def protected_route_cases():
    cases = []
    for route in routes(make_app()):
        is_legacy = require_admin in set(calls(route.dependant))
        for method in route.methods:
            if (method, route.path) not in PUBLIC | IDENTITY_DELEGATED:
                cases.append((method, route.path, is_legacy))
    return cases


PROTECTED_ROUTES = protected_route_cases()


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,is_legacy", PROTECTED_ROUTES)
async def test_all_business_routes_reject_missing_and_invalid_tokens(
    secure_api, method, path, is_legacy
):
    client, _ = secure_api
    url = re.sub(r"\{[^}]+\}", "security-missing", path)
    # Even an invalid business body must not run a handler before authentication.
    for headers in ({}, {"Authorization": "Bearer invalid"}):
        response = await client.request(method, url, headers=headers, json={})
        assert response.status_code == 401, (method, url, response.text)
        assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", [(m, p) for m, p, legacy in PROTECTED_ROUTES if legacy])
async def test_all_legacy_routes_reject_identity_admin_without_manager_role(
    secure_api, signing_key, method, path
):
    client, _ = secure_api
    response = await client.request(
        method,
        re.sub(r"\{[^}]+\}", "security-missing", path),
        json={},
        headers={"Authorization": "Bearer " + token(signing_key, is_admin=True)},
    )
    assert response.status_code == 403, (method, path, response.text)


@pytest.mark.asyncio
async def test_local_roles_not_identity_admin_and_permission_boundaries(secure_api, signing_key):
    client, handler = secure_api
    service = AuthzService(handler)
    await service.create_role(
        role_id="reader",
        name="Reader",
        description=None,
        scope="admin",
        permission_ids=["quota:read"],
        operator_id="admin",
    )
    await service.assign_role_users("reader", ["regular"], "admin")
    headers = {"Authorization": "Bearer " + token(signing_key)}
    # Preserve current contract: any enabled admin-scope role allows legacy APIs,
    # but does NOT automatically acquire the fine-grained write/IAM permissions.
    assert (await client.get("/api/v1/instances/", headers=headers)).status_code == 200
    assert (
        await client.get("/api/v1/instances/missing/workspace-quota/policies", headers=headers)
    ).status_code == 200
    for method, path in (
        ("POST", "/api/v1/instances/missing/workspace-quota/policies"),
        ("GET", "/api/v1/authz/roles"),
        ("GET", "/api/v1/approvals"),
    ):
        assert (await client.request(method, path, json={}, headers=headers)).status_code == 403
    assert (
        await client.post(
            "/api/v1/user-console/active-cluster",
            json={"cluster_id": "missing"},
            headers=headers,
        )
    ).status_code == 403
    await service.update_role(
        "reader",
        name=None,
        description=None,
        scope=None,
        enabled=False,
        permission_ids=None,
        operator_id="admin",
    )
    assert (await client.get("/api/v1/instances/", headers=headers)).status_code == 403
    await service.update_role(
        "reader",
        name=None,
        description=None,
        scope=None,
        enabled=True,
        permission_ids=None,
        operator_id="admin",
    )
    await handler.update(
        AUTHZ_ROLE_USER_TABLE_DEF.table_name,
        {"role_id": "reader", "user_id": "regular"},
        {"expires_at": utc_now() - timedelta(seconds=1)},
    )
    assert (await client.get("/api/v1/instances/", headers=headers)).status_code == 403
    await service.replace_role_users("reader", [], "admin")
    assert (await client.get("/api/v1/instances/", headers=headers)).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", ["exp", "iat", "sub", "iss", "aud", "typ", "surface"])
async def test_required_access_claims(secure_api, signing_key, claim):
    client, _ = secure_api
    claims = jwt.decode(token(signing_key), options={"verify_signature": False})
    claims.pop(claim)
    invalid = jwt.encode(claims, signing_key, algorithm="RS256")
    assert (
        await client.get("/api/v1/authz/me", headers={"Authorization": "Bearer " + invalid})
    ).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"exp": 1},
        {"iat": int(time.time()) + 86400},
        {"iss": "wrong"},
        {"aud": "wrong"},
        {"sub": ""},
        {"sub": "  "},
        {"sub": 1},
        {"typ": "refresh"},
        {"groups": "admin"},
        {"groups": [1]},
        {"exp": None},
        {"iat": []},
        {"exp": True},
        {"exp": "12345678900"},
    ],
)
async def test_invalid_claims(secure_api, signing_key, changes):
    client, _ = secure_api
    response = await client.get(
        "/api/v1/authz/me", headers={"Authorization": "Bearer " + token(signing_key, **changes)}
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_signature_rotation_and_public_key_outage(secure_api, monkeypatch):
    client, _ = secure_api
    rotated = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rotated_pem = rotated.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    fetches = []

    async def fetch(url):
        fetches.append(url)
        return Response(200, content=rotated_pem)

    monkeypatch.setattr(jwt_verify, "_get_with_retry", fetch)
    headers = {"Authorization": "Bearer " + token(rotated)}
    assert (await client.get("/api/v1/authz/me", headers=headers)).status_code == 200
    assert len(fetches) == 1

    async def unavailable(url):
        raise jwt_verify.PublicKeyUnavailableError("test outage")

    monkeypatch.setattr(jwt_verify, "_public_pem", None)
    monkeypatch.setattr(jwt_verify, "_get_with_retry", unavailable)
    assert (await client.get("/api/v1/instances/", headers=headers)).status_code == 503


@pytest.mark.asyncio
async def test_public_logout_cleanup_works_with_expired_token(secure_api, signing_key):
    client, _ = secure_api
    headers = {"Authorization": "Bearer " + token(signing_key, exp=1)}
    response = await client.delete("/api/v1/user-console/active-cluster", headers=headers)
    assert response.status_code == 200
    set_cookie = response.headers["set-cookie"]
    assert "cluster_id=" in set_cookie
    assert "Max-Age=0" in set_cookie
    assert (await client.get("/api/health", headers=headers)).status_code == 200


@pytest.mark.asyncio
async def test_forged_signature_and_wrong_algorithm_are_rejected(
    secure_api, signing_key, monkeypatch
):
    client, _ = secure_api
    original = await jwt_verify.get_public_pem()

    async def unchanged_key(url):
        return Response(200, content=original)

    monkeypatch.setattr(jwt_verify, "_get_with_retry", unchanged_key)
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = jwt.decode(token(signing_key), options={"verify_signature": False})
    for invalid in (
        token(other_key),
        jwt.encode(claims, "not-an-rsa-key", algorithm="HS256"),
        jwt.encode(claims, None, algorithm="none"),
    ):
        assert (
            await client.get("/api/v1/instances/", headers={"Authorization": "Bearer " + invalid})
        ).status_code == 401


@pytest.mark.asyncio
async def test_cookie_or_identity_header_cannot_replace_bearer(secure_api, signing_key):
    client, _ = secure_api
    client.cookies.set("openjiuwen_access_token", token(signing_key, "admin"))
    response = await client.get(
        "/api/v1/instances/", headers={"X-User-Id": "admin", "X-Is-Admin": "true"}
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_same_admin_identity_requires_the_correct_session_surface(secure_api, signing_key):
    client, _ = secure_api
    management = {"Authorization": "Bearer " + token(signing_key, "admin", surface="manager")}
    user = {"Authorization": "Bearer " + token(signing_key, "admin", surface="user")}
    assert (await client.get("/api/v1/instances/", headers=management)).status_code == 200
    assert (await client.get("/api/v1/instances/", headers=user)).status_code == 403
    assert (await client.get("/api/v1/user-console/agent-contexts", headers=management)).status_code == 403
    assert (await client.get("/api/v1/user-console/agent-contexts", headers=user)).status_code == 200


def _b64url_int(value: int) -> str:
    import base64

    raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _jwk(public_pem: bytes, kid: str) -> dict:
    numbers = serialization.load_pem_public_key(public_pem).public_numbers()
    return {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS256",
        "n": _b64url_int(numbers.n),
        "e": _b64url_int(numbers.e),
    }


def kid_token(key, kid: str, **changes) -> str:
    """Same claims as ``token``, signed with an explicit kid header (JWKS selection)."""
    claims = jwt.decode(token(key, **changes), options={"verify_signature": False})
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


class TestJwks:
    """JWKS per-kid key selection + single-PEM fallback (rotation overlap window)."""

    @staticmethod
    def _reset_jwks_cache(monkeypatch):
        monkeypatch.setattr(jwt_verify, "_jwks_cache", None)
        monkeypatch.setattr(jwt_verify, "_jwks_at", 0.0)

    @pytest.mark.asyncio
    async def test_verifies_by_kid(self, secure_api, signing_key, monkeypatch):
        client, _ = secure_api
        self._reset_jwks_cache(monkeypatch)
        k1 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        k2 = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        def pem(key):
            return key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )

        jwks = {"keys": [_jwk(pem(k1), "k1"), _jwk(pem(k2), "k2")]}

        async def serve_jwks(url):
            return Response(200, json=jwks)

        monkeypatch.setattr(jwt_verify, "_get_with_retry", serve_jwks)
        for key, kid in ((k1, "k1"), (k2, "k2")):
            response = await client.get(
                "/api/v1/authz/me",
                headers={"Authorization": "Bearer " + kid_token(key, kid)},
            )
            assert response.status_code == 200, response.text

    @pytest.mark.asyncio
    async def test_unknown_kid_rejected_when_jwks_available(
        self, secure_api, signing_key, monkeypatch
    ):
        """Contract vector K2: a JWKS reachable but without the kid rejects the token.

        The single-PEM fallback is reserved for a JWKS that is unavailable
        (network/404/invalid shape), never for a kid miss.
        """
        client, _ = secure_api
        self._reset_jwks_cache(monkeypatch)
        k1 = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwks = {
            "keys": [
                _jwk(
                    k1.public_key().public_bytes(
                        serialization.Encoding.PEM,
                        serialization.PublicFormat.SubjectPublicKeyInfo,
                    ),
                    "k1",
                )
            ]
        }
        fallback_pem = signing_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )

        async def serve(url):
            if "/jwks" in url:
                return Response(200, json=jwks)
            return Response(200, content=fallback_pem)

        monkeypatch.setattr(jwt_verify, "_get_with_retry", serve)
        response = await client.get(
            "/api/v1/authz/me",
            headers={"Authorization": "Bearer " + kid_token(signing_key, "unknown")},
        )
        assert response.status_code == 401, response.text

    @pytest.mark.asyncio
    async def test_known_kid_does_not_fallback_to_single_pem(
        self, secure_api, signing_key, monkeypatch
    ):
        """A JWKS-selected kid must never be replaced by the unrelated active PEM."""
        client, _ = secure_api
        self._reset_jwks_cache(monkeypatch)
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwks = {
            "keys": [
                _jwk(
                    other.public_key().public_bytes(
                        serialization.Encoding.PEM,
                        serialization.PublicFormat.SubjectPublicKeyInfo,
                    ),
                    "k2",
                )
            ]
        }
        active_pem = signing_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )

        async def serve(url):
            if "/jwks" in url:
                return Response(200, json=jwks)
            return Response(200, content=active_pem)

        monkeypatch.setattr(jwt_verify, "_get_with_retry", serve)
        response = await client.get(
            "/api/v1/authz/me",
            headers={"Authorization": "Bearer " + kid_token(signing_key, "k2")},
        )
        assert response.status_code == 401, response.text

    @staticmethod
    @pytest.mark.asyncio
    async def test_jwks_404_does_not_retry(monkeypatch):
        calls = 0

        class Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def get(self, url):
                nonlocal calls
                calls += 1
                return Response(404, request=jwt_verify.httpx.Request("GET", url))

        monkeypatch.setattr(jwt_verify.httpx, "AsyncClient", lambda **kwargs: Client())
        with pytest.raises(jwt_verify.PublicKeyUnavailableError):
            await jwt_verify._get_with_retry("http://identity.test/v1/auth/jwks")
        assert calls == 1

    @pytest.mark.asyncio
    async def test_jwks_unavailable_falls_back_to_single_pem(self, secure_api, signing_key, monkeypatch):
        """JWKS endpoint outage must not break verification — the single PEM fallback still verifies."""
        client, _ = secure_api
        self._reset_jwks_cache(monkeypatch)
        fallback_pem = signing_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )

        async def serve(url):
            if "/jwks" in url:
                raise jwt_verify.PublicKeyUnavailableError("jwks outage")
            return Response(200, content=fallback_pem)

        monkeypatch.setattr(jwt_verify, "_get_with_retry", serve)
        response = await client.get(
            "/api/v1/authz/me",
            headers={"Authorization": "Bearer " + kid_token(signing_key, "k1")},
        )
        assert response.status_code == 200, response.text
