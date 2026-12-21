from fastapi import FastAPI
import httpx
import pytest

from manager_server.infrastructure.config import settings
from manager_server.routers.identity_proxy import identity_router


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "location", "expected_location"), [
    (200, None, None),
    (303, "https://login.example.org/authorize", "https://login.example.org/authorize"),
    (307, "http://identity:8770/v1/users/", "/idp/v1/users/"),
    (307, "http://identity:8770/v1/auth/?next=a%2Fb&origin=http://identity:8770#state",
     "/idp/v1/auth/?next=a%2Fb&origin=http://identity:8770#state"),
    (401, None, None),
])
async def test_manager_relays_identity_request_and_preserves_response(
    monkeypatch, status, location, expected_location,
):
    app = FastAPI()
    app.include_router(identity_router)
    base = "http://identity:8770"
    monkeypatch.setattr(settings, "manager_web_idp_target", base)
    original = httpx.AsyncClient
    path = "v1/auth/federation/example/callback?state=a%2Bb&code=x%2Fy"

    def identity(req: httpx.Request):
        assert req.url == httpx.URL(base).join(path)
        assert req.method == "POST"
        assert req.headers["host"] == "manager"
        assert "x-jiuwen-web-surface" not in req.headers
        assert req.headers["authorization"] == "Bearer test-token"
        assert req.headers["cookie"] == "state=example"
        assert req.content == b"code=a%2Bb"
        headers = [("Set-Cookie", "one=a; Path=/idp"), ("Set-Cookie", "two=b; HttpOnly")]
        if location:
            headers.append(("Location", location))
        return httpx.Response(status, headers=headers)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: original(transport=httpx.MockTransport(identity)))
    async with original(transport=httpx.ASGITransport(app), base_url="http://manager/idp/") as client:
        response = await client.post(path, content=b"code=a%2Bb", headers={
            "Authorization": "Bearer test-token", "Cookie": "state=example",
            "Content-Type": "application/x-www-form-urlencoded",
        })
    assert response.status_code == status
    assert response.headers.get_list("set-cookie") == ["one=a; Path=/idp", "two=b; HttpOnly"]
    assert response.headers.get("location") == expected_location
