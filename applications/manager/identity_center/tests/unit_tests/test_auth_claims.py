"""P1 contract: issued JWTs carry roles/tenant_id with iss/aud unchanged; refresh recomputes claims."""

import pytest
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler

from identity_center.core.auth.service import IdentityAuthService, seed_defaults
from identity_center.infrastructure.config import settings
from identity_center.models.table_init import init_all_tables
from identity_center.security.jwt_keys import load_signing_key
from identity_center.security.tokens import decode_access_token


@pytest.mark.asyncio
async def test_jwt_claims_carry_roles_and_tenant_id_across_refresh(tmp_path, monkeypatch):
    handler = SQLiteHandler(str(tmp_path / "identity.db"))
    await handler.init_database()
    await handler.connect()
    try:
        await init_all_tables(handler)
        # Point the in-process public-key cache at this test's key so decode verifies with the same key.
        await load_signing_key(handler)
        monkeypatch.setattr(settings, "seed_admin", True)
        monkeypatch.setattr(settings, "seed_user1", False)
        monkeypatch.setattr(settings, "admin_password", "admin-password")
        await seed_defaults(handler)

        svc = IdentityAuthService(handler)

        # Local admin: roles default to ["admin"], tenant_id is the primary org (None when absent)
        local = await svc.issue_for_user_id("admin", surface="manager")
        assert isinstance(local, dict)
        claims = decode_access_token(local["access_token"])
        assert claims["roles"] == ["admin"]
        assert claims["tenant_id"] is None
        assert claims["iss"] == settings.jwt_issuer
        assert claims["aud"] == settings.jwt_audience
        assert claims["typ"] == "access"

        # Federated injection: explicit roles/tenant_id (simulating login_service from LocalPrincipal)
        federated = await svc.issue_for_user_id(
            "admin",
            surface="user",
            roles=["member", "admin", "publisher"],
            tenant_id="jiuwen-finance",
        )
        assert isinstance(federated, dict)
        claims = decode_access_token(federated["access_token"])
        assert claims["roles"] == ["member", "admin", "publisher"]
        assert claims["tenant_id"] == "jiuwen-finance"
        assert claims["surface"] == "user"
        sessions = await handler.list_records(
            "auth_session",
            {"refresh_token": federated["refresh_token"]},
            limit=1,
            offset=0,
        )
        assert sessions[0].data == {"surface": "user"}

        # Refresh recomputes roles from is_admin and tenant from memberships.
        rotated = await svc.refresh(federated["refresh_token"], surface="user")
        assert isinstance(rotated, dict)
        claims = decode_access_token(rotated["access_token"])
        assert claims["roles"] == ["admin"]  # local users fall back to the is_admin default
        assert claims["tenant_id"] is None

        # The old refresh token is invalid after logout
        await svc.logout(rotated["refresh_token"])
        assert (
            await svc.refresh(rotated["refresh_token"], surface="user")
            == "invalid_refresh"
        )
    finally:
        await handler.disconnect()
