"""JWKS multi-key rotation: kid issuance/verification, the rotation overlap window, and retention-window trimming."""

from __future__ import annotations

from datetime import timedelta

import jwt
import pytest
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler

from identity_center.infrastructure.config import settings
from identity_center.infrastructure.utils import utc_now
from identity_center.models.table_init import init_all_tables
from identity_center.security.jwt_keys import (
    active_kid,
    jwk_set,
    load_signing_key,
    refresh_signing_keys,
)
from identity_center.security.tokens import decode_access_token, issue_access_token


async def _handler(tmp_path):
    handler = SQLiteHandler(str(tmp_path / "identity.db"))
    await handler.init_database()
    await handler.connect()
    await init_all_tables(handler)
    return handler


@pytest.mark.asyncio
async def test_mint_and_kid_roundtrip(tmp_path):
    handler = await _handler(tmp_path)
    try:
        await load_signing_key(handler)
        assert active_kid() == "k1"
        token, _ = issue_access_token("u1")
        assert jwt.get_unverified_header(token)["kid"] == "k1"
        keys = jwk_set()["keys"]
        assert [k["kid"] for k in keys] == ["k1"]
        assert keys[0]["kty"] == "RSA" and keys[0]["alg"] == "RS256"
        assert decode_access_token(token)["sub"] == "u1"
    finally:
        await handler.disconnect()


@pytest.mark.asyncio
async def test_rotation_keeps_overlap_window(tmp_path, monkeypatch):
    handler = await _handler(tmp_path)
    try:
        await load_signing_key(handler)  # k1
        old_token, _ = issue_access_token("u1")
        # Backdate k1 past the (tiny) rotation period → the next load rotates to k2
        monkeypatch.setattr(settings, "jwt_rotation_seconds", 1)
        stale = utc_now() - timedelta(seconds=2)
        await handler.update("auth_jwt_signing_key", {"key_id": "k1"}, {"created_at": stale})
        await load_signing_key(handler)
        assert active_kid() == "k2"
        # Overlap window: k1 and k2 are published together; old tokens still verify
        assert {k["kid"] for k in jwk_set()["keys"]} == {"k1", "k2"}
        assert decode_access_token(old_token)["sub"] == "u1"
        new_token, _ = issue_access_token("u1")
        assert jwt.get_unverified_header(new_token)["kid"] == "k2"
        assert decode_access_token(new_token)["sub"] == "u1"
    finally:
        await handler.disconnect()


@pytest.mark.asyncio
async def test_retention_window_drops_stale_key(tmp_path, monkeypatch):
    handler = await _handler(tmp_path)
    try:
        await load_signing_key(handler)  # k1
        old_token, _ = issue_access_token("u1")
        # Enable rotation and backdate k1 beyond the retention window (rotation + access TTL + margin)
        monkeypatch.setattr(settings, "jwt_rotation_seconds", 1)
        stale = utc_now() - timedelta(seconds=1 + settings.access_ttl_seconds + 3600)
        await handler.update("auth_jwt_signing_key", {"key_id": "k1"}, {"created_at": stale})
        await load_signing_key(handler)  # triggers rotation to k2; k1 is trimmed out of the window
        assert active_kid() == "k2"
        assert [k["kid"] for k in jwk_set()["keys"]] == ["k2"]
        # k1 is no longer published → the old token cannot verify (its exp has also long passed)
        with pytest.raises(jwt.PyJWTError):
            decode_access_token(old_token)
    finally:
        await handler.disconnect()


@pytest.mark.asyncio
async def test_unknown_kid_rejected(tmp_path):
    handler = await _handler(tmp_path)
    try:
        await load_signing_key(handler)
        # Sign with the k1 private key but forge the kid to an unknown value
        from identity_center.security.jwt_keys import private_pem

        payload = {
            "sub": "u1", "iss": settings.jwt_issuer, "aud": settings.jwt_audience,
            "iat": utc_now(), "exp": utc_now() + timedelta(minutes=5), "typ": "access",
        }
        forged = jwt.encode(payload, private_pem(), algorithm="RS256", headers={"kid": "nope"})
        with pytest.raises(jwt.PyJWTError):
            decode_access_token(forged)
    finally:
        await handler.disconnect()


@pytest.mark.asyncio
async def test_refresh_follows_peer_rotation(tmp_path, monkeypatch):
    """A long-running replica's periodic refresh follows a rotation by any peer."""
    handler = await _handler(tmp_path)
    try:
        await load_signing_key(handler)  # k1
        old_token, _ = issue_access_token("u1")
        # A peer replica rotates: backdate k1 past the rotation period and reload
        monkeypatch.setattr(settings, "jwt_rotation_seconds", 1)
        stale = utc_now() - timedelta(seconds=2)
        await handler.update("auth_jwt_signing_key", {"key_id": "k1"}, {"created_at": stale})
        await refresh_signing_keys(handler)
        assert active_kid() == "k2"
        # Overlap window: k1 and k2 stay published; old tokens still verify
        assert {k["kid"] for k in jwk_set()["keys"]} == {"k1", "k2"}
        assert decode_access_token(old_token)["sub"] == "u1"
        new_token, _ = issue_access_token("u1")
        assert jwt.get_unverified_header(new_token)["kid"] == "k2"
        assert decode_access_token(new_token)["sub"] == "u1"
    finally:
        await handler.disconnect()


@pytest.mark.asyncio
async def test_refresh_noop_when_rotation_disabled(tmp_path):
    """With rotation off the periodic refresh is a no-op (same key stays active)."""
    handler = await _handler(tmp_path)
    try:
        await load_signing_key(handler)  # k1
        await refresh_signing_keys(handler)
        assert active_kid() == "k1"
        assert [k["kid"] for k in jwk_set()["keys"]] == ["k1"]
    finally:
        await handler.disconnect()
