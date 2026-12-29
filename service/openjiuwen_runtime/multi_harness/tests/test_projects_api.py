"""前端任务列表用的 project.* 端点。

前端「任务」列表走的是 gateway 转发的 project.list / project.get_sessions /
project.pinned_sessions / project.get_cron_sessions，不是 session.list。这组用例锁的是
返回形状与 agentserver 对齐、租户隔离、cron 会话不混入普通会话列表。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ..app.server import build_app
from ..providers import register
from .asgi_client import DEFAULT_IDENTITY, request
from .fake_harness import FakeProvider

SSE = {"Accept": "text/event-stream"}

register("t-projects", lambda: FakeProvider(tool_name=None), replace=True)


@pytest.fixture
async def make_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in (
        "GATEWAY_DB_HOST", "MULTI_HARNESS_PROVIDER_OPTIONS", "MULTI_HARNESS_AGENT_ID", "DEMO_API_TOKEN"
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MULTI_HARNESS_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("MULTI_HARNESS_PROVIDER", "t-projects")
    app = build_app()
    yield app
    await app.state.registry.close()


def chat(session_id: str, text: str, *, headers: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "headers": {
            "X-Request-Id": f"r-{session_id}",
            "X-Channel-Id": "web",
            "X-Session-Id": session_id,
            **SSE,
            **(headers or {}),
        },
        "json_body": {"query": text},
    }


async def _create_session(app: Any, session_id: str, text: str, **kwargs: Any) -> None:
    await request(app, "POST", "/api/v1/chat/completions", **chat(session_id, text, **kwargs))
    await asyncio.sleep(0.002)


@pytest.mark.asyncio
async def test_project_list_returns_default_projects_for_work_and_code(make_app: Any) -> None:
    app = make_app
    await _create_session(app, "web_s1", "帮我看看这个改动")

    response = await request(app, "GET", "/api/v1/projects?filter=all&work_mode=work")
    assert response.status == 200
    body = response.json()
    assert body["ok"] is True
    projects = body["data"]["projects"]
    assert [p["project_id"] for p in projects] == ["default"]
    project = projects[0]
    assert project["is_default"] is True
    assert project["name"] == "默认项目"
    assert project["work_mode"] == "work"
    assert project["session_count"] == 1
    assert isinstance(project["last_message_at"], (int, float))
    assert isinstance(project["last_user_message_at"], (int, float))
    assert project["project_dir"] == ""
    assert project["git"]["status"] == "disabled"
    assert project["git"]["enabled"] is False

    code = await request(app, "GET", "/api/v1/projects?filter=all&work_mode=code")
    assert code.json()["ok"] is True
    code_projects = code.json()["data"]["projects"]
    assert [p["project_id"] for p in code_projects] == ["default_code"]
    assert code_projects[0]["work_mode"] == "code"
    assert code_projects[0]["session_count"] == 0

    # 不带 work_mode 时两个虚拟默认项目都返回（与 agentserver 一致）。
    both = await request(app, "GET", "/api/v1/projects")
    assert [p["project_id"] for p in both.json()["data"]["projects"]] == [
        "default", "default_code",
    ]

    # multi-harness 没有 design 会话：design 模式返回空项目列表，与 project_sessions 一致。
    design = await request(app, "GET", "/api/v1/projects?work_mode=design")
    assert design.json()["ok"] is True
    assert design.json()["data"] == {"projects": []}

    pinned_only = await request(app, "GET", "/api/v1/projects?filter=pinned")
    assert pinned_only.json()["data"] == {"projects": []}

    unpinned = await request(app, "GET", "/api/v1/projects?filter=unpinned&work_mode=work")
    assert [p["project_id"] for p in unpinned.json()["data"]["projects"]] == ["default"]

    bad = await request(app, "GET", "/api/v1/projects?work_mode=bogus")
    assert bad.status == 200
    assert bad.json()["ok"] is False
    assert bad.json()["error"]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_project_sessions_lists_journal_sessions_sorted_and_paginated(make_app: Any) -> None:
    app = make_app
    await _create_session(app, "web_s1", "第一个问题")
    await _create_session(app, "web_s2", "第二个问题")
    await _create_session(app, "web_s3", "第三个问题")

    response = await request(
        app, "GET", "/api/v1/projects/default/sessions?work_mode=work&limit=10"
    )
    assert response.status == 200
    body = response.json()
    assert body["ok"] is True
    data = body["data"]
    assert data["total"] == 3
    assert [s["session_id"] for s in data["sessions"]] == ["web_s3", "web_s2", "web_s1"]

    first = data["sessions"][-1]
    assert first["title"] == "第一个问题"
    assert first["project_id"] == "default"
    assert first["work_mode"] == "work"
    assert first["mode"] == "agent"
    assert first["type"] == "chat"
    assert first["pinned"] is False
    assert first["message_count"] >= 2
    assert isinstance(first["created_at"], str) and first["created_at"]
    assert isinstance(first["updated_at"], str) and first["updated_at"]
    assert isinstance(first["last_message_at"], (int, float))
    assert isinstance(first["last_user_message_at"], (int, float))
    assert not first["cron_id"]

    page = await request(
        app, "GET", "/api/v1/projects/default/sessions?limit=2&offset=1"
    )
    page_data = page.json()["data"]
    assert page_data["total"] == 3
    assert [s["session_id"] for s in page_data["sessions"]] == ["web_s2", "web_s1"]

    code = await request(app, "GET", "/api/v1/projects/default/sessions?work_mode=code")
    assert code.json()["data"] == {"sessions": [], "total": 0}

    design = await request(app, "GET", "/api/v1/projects/default/sessions?work_mode=design")
    assert design.json()["data"] == {"sessions": [], "total": 0}

    bad_mode = await request(app, "GET", "/api/v1/projects/default/sessions?work_mode=bogus")
    assert bad_mode.status == 200
    assert bad_mode.json()["ok"] is False
    assert bad_mode.json()["error"]["code"] == "BAD_REQUEST"

    code_project = await request(app, "GET", "/api/v1/projects/default_code/sessions")
    assert code_project.json()["data"] == {"sessions": [], "total": 0}

    missing = await request(app, "GET", "/api/v1/projects/not-a-project/sessions")
    assert missing.status == 200
    assert missing.json()["ok"] is False
    assert missing.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_pinned_sessions_and_cron_sessions(make_app: Any) -> None:
    app = make_app
    created = await request(
        app,
        "POST",
        "/api/v1/sessions",
        headers={"X-Request-Id": "r-cron", "X-Session-Id": "web_cron1"},
        json_body={"cron_id": "job-1"},
    )
    assert created.json()["data"]["cron_id"] == "job-1"
    await _create_session(app, "web_cron1", "定时任务触发")
    await _create_session(app, "web_normal", "普通会话")

    pinned = await request(app, "GET", "/api/v1/projects/pinned-sessions")
    assert pinned.status == 200
    assert pinned.json()["ok"] is True
    assert pinned.json()["data"] == {"sessions": []}

    # cron 会话不混进普通会话列表，也不计入默认项目会话数。
    sessions = await request(app, "GET", "/api/v1/projects/default/sessions")
    data = sessions.json()["data"]
    assert data["total"] == 1
    assert [s["session_id"] for s in data["sessions"]] == ["web_normal"]

    projects = await request(app, "GET", "/api/v1/projects?work_mode=work")
    assert projects.json()["data"]["projects"][0]["session_count"] == 1

    cron = await request(
        app, "GET", "/api/v1/projects/default/cron-sessions?cron_id=job-1"
    )
    cron_data = cron.json()["data"]
    assert cron_data["total"] == 1
    assert [s["session_id"] for s in cron_data["sessions"]] == ["web_cron1"]
    assert cron_data["sessions"][0]["cron_id"] == "job-1"

    other = await request(
        app, "GET", "/api/v1/projects/default/cron-sessions?cron_id=job-other"
    )
    assert other.json()["data"] == {"sessions": [], "total": 0}

    # code 默认项目下没有会话，cron 会话也不归属它。
    code_cron = await request(
        app, "GET", "/api/v1/projects/default_code/cron-sessions?cron_id=job-1"
    )
    assert code_cron.json()["data"] == {"sessions": [], "total": 0}

    missing = await request(app, "GET", "/api/v1/projects/other/cron-sessions")
    assert missing.json()["ok"] is False
    assert missing.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_project_endpoints_are_tenant_scoped(make_app: Any) -> None:
    app = make_app
    await _create_session(app, "s-a", "A 的问题")
    bob_headers = {"X-User-Id": "user2"}
    assert DEFAULT_IDENTITY["X-User-Id"] == "user1"

    projects = await request(
        app, "GET", "/api/v1/projects?work_mode=work", headers=bob_headers
    )
    assert projects.json()["data"]["projects"][0]["session_count"] == 0

    sessions = await request(
        app, "GET", "/api/v1/projects/default/sessions", headers=bob_headers
    )
    assert sessions.json()["data"] == {"sessions": [], "total": 0}

    alice = await request(app, "GET", "/api/v1/projects/default/sessions")
    assert [s["session_id"] for s in alice.json()["data"]["sessions"]] == ["s-a"]


@pytest.mark.asyncio
async def test_project_sessions_defaults_to_first_page(make_app: Any) -> None:
    app = make_app
    for index in range(21):
        await _create_session(app, f"web_{index:02d}", f"问题 {index}")

    response = await request(app, "GET", "/api/v1/projects/default/sessions")
    data = response.json()["data"]
    assert data["total"] == 21
    assert len(data["sessions"]) == 20
    assert data["sessions"][0]["session_id"] == "web_20"
    assert "web_00" not in [s["session_id"] for s in data["sessions"]]


@pytest.mark.asyncio
async def test_cron_sessions_survives_concurrent_cron_id_changes(
    make_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app
    service = app.state.service
    created = await request(
        app,
        "POST",
        "/api/v1/sessions",
        headers={"X-Request-Id": "r-cron-1", "X-Session-Id": "web_cron1"},
        json_body={"cron_id": "job-1"},
    )
    assert created.json()["data"]["cron_id"] == "job-1"
    await _create_session(app, "web_cron1", "定时任务一")
    created = await request(
        app,
        "POST",
        "/api/v1/sessions",
        headers={"X-Request-Id": "r-cron-2", "X-Session-Id": "web_cron2"},
        json_body={"cron_id": "job-1"},
    )
    assert created.json()["data"]["cron_id"] == "job-1"
    await _create_session(app, "web_cron2", "定时任务二")

    journal = service._journal  # noqa: SLF001 - 模拟查询期间并发写入 cron 归属
    tenant = next(iter(service._cron_ids)).tenant  # noqa: SLF001
    mutated = False
    original_summary = journal.summary
    original_sessions = journal.sessions

    async def mutate_once() -> None:
        nonlocal mutated
        if not mutated:
            mutated = True
            service.remember_cron_id("web_cron_new", "job-2", tenant=tenant)

    async def summary_with_mutation(session_id: str, *, agent_id: str) -> Any:
        await mutate_once()
        return await original_summary(session_id, agent_id=agent_id)

    async def sessions_with_mutation(*, agent_id: str, limit: int = 20, offset: int = 0) -> Any:
        await mutate_once()
        return await original_sessions(agent_id=agent_id, limit=limit, offset=offset)

    monkeypatch.setattr(journal, "summary", summary_with_mutation)
    monkeypatch.setattr(journal, "sessions", sessions_with_mutation)

    response = await request(
        app, "GET", "/api/v1/projects/default/cron-sessions?cron_id=job-1"
    )
    assert response.json()["ok"] is True
    data = response.json()["data"]
    assert data["total"] == 2
    assert [s["session_id"] for s in data["sessions"]] == ["web_cron2", "web_cron1"]
