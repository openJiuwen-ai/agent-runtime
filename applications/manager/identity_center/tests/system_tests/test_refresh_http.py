"""Cross-entry rotation of platform refresh tokens over real Identity HTTP routes."""

import asyncio
from datetime import timedelta

import httpx
import pytest
import pytest_asyncio

from identity_center.app import create_app
from identity_center.infrastructure.config import settings
from identity_center.infrastructure.utils import utc_now
from identity_center.security.tokens import decode_access_token


@pytest_asyncio.fixture(name="refresh_session")
async def refresh_session_fixture(tmp_path, monkeypatch):
    password = "refresh-test-password"
    monkeypatch.setattr(settings, "db_type", "sqlite")
    monkeypatch.setattr(settings, "sqlite_path", str(tmp_path / "refresh.db"))
    monkeypatch.setattr(settings, "seed_admin", False)
    monkeypatch.setattr(settings, "seed_user1", True)
    monkeypatch.setattr(settings, "user1_password", password)
    app = create_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/v1/auth/",
        ) as client:
            login = await client.post("token", data={"username": "user1", "password": password})
            assert login.status_code == 200
            yield client, app.state.db_handler, login.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("first,second", [("manager", "user"), ("user", "manager")])
async def test_direct_login_rotates_through_both_entries(refresh_session, first, second):
    client, handler, bundle = refresh_session
    for entry in (first, second):
        body = {"refresh_token": bundle["refresh_token"]}
        stored = await handler.get("auth_session", body)
        response = await client.post(
            "refresh", headers={"Host": entry + ".example.test"}, json=body,
        )
        assert response.status_code == 200
        assert "surface" not in (stored.data or {})
        rotated = response.json()
        assert rotated["refresh_token"] != bundle["refresh_token"]
        assert rotated["access_token"] != bundle["access_token"]
        claims = decode_access_token(rotated["access_token"])
        assert claims["sub"] == "user1" and "surface" not in claims
        assert (await client.post("refresh", json=body)).status_code == 401
        bundle = rotated


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["manager", "user"])
async def test_concurrent_refresh_has_one_winner(refresh_session, monkeypatch, second):
    client, handler, bundle = refresh_session
    body = {"refresh_token": bundle["refresh_token"]}
    get = handler.get
    readers = asyncio.Barrier(2)

    async def simultaneous_read(table, filters):
        record = await get(table, filters)
        if table == "auth_session" and filters == body and record is not None:
            await asyncio.wait_for(readers.wait(), timeout=5)
        return record

    monkeypatch.setattr(handler, "get", simultaneous_read)
    responses = await asyncio.gather(
        client.post("refresh", headers={"Host": "manager.example.test"}, json=body),
        client.post("refresh", headers={"Host": second + ".example.test"}, json=body),
    )
    assert sorted(response.status_code for response in responses) == [200, 401]
    winner = next(response.json() for response in responses if response.status_code == 200)
    assert (await client.post("refresh", json=body)).status_code == 401
    valid = await client.post("refresh", json={"refresh_token": winner["refresh_token"]})
    assert valid.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("condition", ["expired", "disabled", "logout"])
async def test_invalid_session_cannot_refresh_at_either_entry(refresh_session, condition):
    client, handler, bundle = refresh_session
    body = {"refresh_token": bundle["refresh_token"]}
    if condition == "expired":
        await handler.update("auth_session", body, {"expires_at": utc_now() - timedelta(minutes=1)})
    elif condition == "disabled":
        await handler.update("identity_user", {"user_id": "user1"}, {"status": "disabled"})
    else:
        assert (await client.post("logout", json=body)).status_code == 200
    for entry in ("manager", "user"):
        response = await client.post("refresh", headers={"Host": entry + ".example.test"}, json=body)
        assert response.status_code == 401
        assert response.json()["detail"] == "auth_invalid_refresh"
