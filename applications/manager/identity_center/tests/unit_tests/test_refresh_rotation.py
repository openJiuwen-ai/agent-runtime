"""Concurrent refresh-token rotation must issue at most one new token bundle."""

import asyncio

import pytest

from identity_center.core.auth.password import hash_password
from identity_center.core.auth.service import IdentityAuthService
from identity_center.infrastructure.utils import utc_now
from identity_center.models.table_init import init_all_tables
from identity_center.security.jwt_keys import load_signing_key
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler


@pytest.mark.asyncio
async def test_concurrent_refresh_rotates_refresh_token_once(tmp_path):
    handler = SQLiteHandler(str(tmp_path / "identity.db"))
    await handler.init_database()
    await handler.connect()
    try:
        await init_all_tables(handler)
        await load_signing_key(handler)
        now = utc_now()
        await handler.create(
            "identity_user",
            {
                "user_id": "alice",
                "display_name": "Alice",
                "is_admin": False,
                "status": "active",
                "created_at": now,
                "updated_at": now,
            },
        )
        await handler.create(
            "auth_identity",
            {
                "user_id": "alice",
                "provider": "local",
                "external_subject": "alice",
                "credential": hash_password("secret"),
                "created_at": now,
                "updated_at": now,
            },
        )
        service = IdentityAuthService(handler)
        issued = await service.login("alice", "secret")
        assert isinstance(issued, dict)
        old_refresh = issued["refresh_token"]

        results = await asyncio.gather(
            service.refresh(old_refresh),
            service.refresh(old_refresh),
        )

        successes = [item for item in results if isinstance(item, dict)]
        failures = [item for item in results if item == "invalid_refresh"]
        assert len(successes) == 1
        assert len(failures) == 1
        assert successes[0]["refresh_token"] != old_refresh

        sessions = await handler.list_records("auth_session", {}, limit=10, offset=0)
        assert len(sessions) == 1
        assert sessions[0].refresh_token == successes[0]["refresh_token"]
        assert await service.refresh(old_refresh) == "invalid_refresh"
    finally:
        await handler.disconnect()
