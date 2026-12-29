"""租户隔离：工作目录、历史、检查点和会话表都按租户分开。

验收的是 ``ARCHITECTURE.md`` 第 9 节点名的两条后果：用户 B 不能列出、读出、删掉用户 A
的会话；B 带着和 A 相同的会话 id 发消息，接不到 A 正在跑的那个厂商进程上。

每个场景都从真实的 HTTP 入口进，身份头像 gateway 那样放在请求头里。文件系统、会话表
和历史都是独立读出来的，不看模型或接口自己怎么说。
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from ..app.server import build_app
from ..app.tenancy import MissingIdentity, Tenant, tenant_from_headers
from ..contract.state import HarnessState
from ..host.journal import InMemoryJournal
from ..providers import register
from ..providers.claudecode.options import derive_session_id
from ..wire import PUSH_READY
from .asgi_client import DEFAULT_IDENTITY, open_request, request
from .fake_harness import FakeHarness, FakeProvider

SSE = {"Accept": "text/event-stream"}

#: 假 harness 的默认回答（三段增量拼起来），与 fake_harness 的默认 deltas 一致。
ANSWER = "看一下差异……"

#: 应用的智能体标识。fixture 里清掉了对应的环境变量，所以是默认值。
AGENT = "multi-harness"

register("t-tenant", lambda: FakeProvider(tool_name=None), replace=True)
register("t-tenant-gated", lambda: FakeProvider(tool_name=None, gate=True), replace=True)
register(
    "t-tenant-pseudo", lambda: FakeProvider(tool_name=None, gate=True, steer_merged=False),
    replace=True,
)


def tenant_of(**identity: str) -> Tenant:
    """按一组身份头算租户；没给的头取默认身份。"""
    return tenant_from_headers({**DEFAULT_IDENTITY, **identity}, agent_id=AGENT)


#: 用户 A：默认身份（没有组织）。
ALICE = tenant_of()
#: 用户 B：同一个机器人下的另一个用户，也没有组织。
BOB = tenant_of(**{"X-User-Id": "user2"})
BOB_HEADERS = {"X-User-Id": "user2"}


def chat(
    session_id: str,
    text: str,
    *,
    request_id: str = "r-1",
    headers: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "headers": {
            "X-Request-Id": request_id, "X-Channel-Id": "web", "X-Session-Id": session_id,
            **SSE, **(headers or {}),
        },
        "json_body": {"query": text, **(extra or {})},
    }


async def history(app: Any, session_id: str, **headers: str) -> list[tuple[str, str]]:
    response = await request(app, "GET", f"/api/v1/sessions/{session_id}/history", headers=headers)
    assert response.json()["ok"] is True
    return [(m["role"], m["content"]) for m in response.json()["data"]["messages"]]


async def wait_for_harness(app: Any, session_id: str, tenant: Tenant) -> FakeHarness:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        entry = app.state.registry.get(session_id, scope=tenant)
        if entry is not None:
            assert isinstance(entry.harness, FakeHarness)
            return entry.harness
        await asyncio.sleep(0.01)
    raise AssertionError(f"session {session_id} was never created for tenant {tenant.key}")


async def wait_until(predicate: Any, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met in time")


def kinds(response: Any) -> list[str]:
    return [f["payload"]["event_type"] for f in response.sse()]


@pytest.fixture
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """建应用，并给出工作目录根的位置。"""
    for name in (
        "GATEWAY_DB_HOST", "MULTI_HARNESS_PROVIDER_OPTIONS", "MULTI_HARNESS_AGENT_ID", "DEMO_API_TOKEN"
    ):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "ws"
    monkeypatch.setenv("MULTI_HARNESS_WORKSPACE", str(root))
    apps: list[Any] = []

    def make(provider: str) -> Any:
        monkeypatch.setenv("MULTI_HARNESS_PROVIDER", provider)
        app = build_app()
        apps.append(app)
        return app

    yield SimpleNamespace(make=make, root=root)
    for app in apps:
        await app.state.registry.close()


# --------------------------------------------------------------------------
# 租户键
# --------------------------------------------------------------------------

def test_the_tenant_key_is_the_gateway_algorithm() -> None:
    """键的算法必须和 gateway 的 ``build_tenant_key`` 一样，否则和原生 agent server 对不上。"""
    tenant = tenant_of(**{"X-Group-Id": "g1", "X-Bot-Id": "b1", "X-User-Id": "u1"})
    digest = hashlib.md5(b"g1::b1::u1").hexdigest()
    assert tenant.key == digest
    assert tenant.agent_id == f"{AGENT}:{digest}"
    assert "u1" not in repr(tenant), "三元组原文不能留在租户对象里"


def test_the_tenant_key_of_the_demo_user() -> None:
    """ns multi-harness 里演示用户的真实三元组：没有组织，机器人是 Claude Code Agent。"""
    tenant = tenant_of(
        **{"X-Bot-Id": "8b1252db-5196-436b-ad4f-11f78438b1f6", "X-User-Id": "user1"}
    )
    assert tenant.key == "10be2b03ad9f2d8adc17ec1fd530ac70"


def test_the_tenant_is_the_whole_triple() -> None:
    """同一个用户换一个机器人（或组织）就是另一个租户。"""
    base = {"X-Group-Id": "g1", "X-Bot-Id": "b1", "X-User-Id": "u1"}
    key = tenant_of(**base).key
    assert tenant_of(**{**base, "X-Bot-Id": "b2"}).key != key
    assert tenant_of(**{**base, "X-Group-Id": "g2"}).key != key
    assert tenant_of(**{**base, "X-User-Id": "u2"}).key != key
    # 前后的空白不算身份的一部分。
    assert tenant_of(**{**base, "X-User-Id": " u1 "}).key == key


def test_a_missing_group_is_the_default_group() -> None:
    """gateway 只在组织非空时才发 ``X-Group-Id``。不带、带空值、带 ``default`` 是同一个租户。"""
    explicit = tenant_of(**{"X-Group-Id": "default"})
    assert tenant_of().key == explicit.key
    assert tenant_of(**{"X-Group-Id": ""}).key == explicit.key
    assert tenant_of(**{"X-Group-Id": "org-1"}).key != explicit.key


def test_a_missing_user_or_bot_cannot_be_placed_in_a_tenant() -> None:
    """用户和机器人缺了就定不了租户。报错只说缺哪个头，不带任何身份原文。"""
    with pytest.raises(MissingIdentity, match="X-User-Id"):
        tenant_from_headers({"X-Bot-Id": "b1"}, agent_id=AGENT)
    with pytest.raises(MissingIdentity, match="X-Bot-Id"):
        tenant_from_headers({"X-User-Id": "u1"}, agent_id=AGENT)
    with pytest.raises(MissingIdentity) as excinfo:
        tenant_from_headers({"X-User-Id": " ", "X-Bot-Id": ""}, agent_id=AGENT)
    assert "X-User-Id and X-Bot-Id" in str(excinfo.value)


# --------------------------------------------------------------------------
# 入口：缺身份就拒绝，探针和推送通道不要身份
# --------------------------------------------------------------------------

SESSION_ENDPOINTS = [
    ("POST", "/api/v1/sessions", {"json_body": {}}),
    ("GET", "/api/v1/sessions", {}),
    ("GET", "/api/v1/sessions/s-1", {}),
    ("DELETE", "/api/v1/sessions/s-1", {}),
    ("POST", "/api/v1/sessions/s-1/actions/switch", {"json_body": {"mode": "work"}}),
    ("GET", "/api/v1/sessions/s-1/history", {}),
    ("GET", "/api/v1/projects", {}),
    ("GET", "/api/v1/projects/pinned-sessions", {}),
    ("GET", "/api/v1/projects/default/sessions", {}),
    ("GET", "/api/v1/projects/default/cron-sessions", {}),
    ("POST", "/api/v1/mcp/servers", {"json_body": {}}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [{"X-User-Id": ""}, {"X-Bot-Id": ""}])
async def test_session_requests_without_identity_are_rejected(env: Any, missing: dict) -> None:
    """每个涉及会话的端点都要先认出租户。拒绝走失败信封，不回 5xx。"""
    app = env.make("t-tenant")
    for method, path, kwargs in SESSION_ENDPOINTS:
        response = await request(app, method, path, headers=missing, **kwargs)
        assert response.status == 200, (method, path)
        body = response.json()
        assert body["ok"] is False and body["error"]["code"] == "UNAUTHORIZED", (method, path)

    # 流式的三个端点：回一帧带 is_complete 的错误，不让流开起来。
    streamed = [
        ("POST", "/api/v1/chat/completions", {"X-Session-Id": "s-1"}, {"query": "你好"}),
        ("POST", "/api/v1/chat/s-1/actions/interrupt", {}, {"session_id": "s-1"}),
        ("GET", "/api/v1/sessions/s-1/history/stream", {}, None),
    ]
    for method, path, extra, body in streamed:
        response = await request(
            app, method, path, headers={**SSE, **extra, **missing}, json_body=body
        )
        assert response.status == 200, (method, path)
        frames = response.sse()
        assert len(frames) == 1, (method, path)
        assert frames[0]["payload"]["event_type"] == "chat.error"
        assert frames[0]["payload"]["category"] == "UNAUTHORIZED"
        assert frames[0]["is_complete"] is True

    assert len(app.state.registry) == 0, "被拒的请求不能留下会话"


@pytest.mark.asyncio
async def test_the_health_probe_and_the_push_channel_need_no_identity(env: Any) -> None:
    """gateway 连接时先打健康检查、再开推送通道，这两步不带租户身份。"""
    app = env.make("t-tenant")
    anonymous = {"X-User-Id": "", "X-Bot-Id": ""}

    health = await request(app, "GET", "/api/v1/health", headers=anonymous)
    assert health.status == 200 and health.json()["ok"] is True

    push = open_request(app, "GET", "/api/v1/events/stream", headers=anonymous)
    await wait_until(lambda: len(push.sse()) >= 1)
    assert push.sse()[0] == PUSH_READY
    push.disconnect()
    await asyncio.wait_for(push.done.wait(), timeout=3)


# --------------------------------------------------------------------------
# 工作目录
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_each_tenant_works_in_its_own_directory(env: Any) -> None:
    """工作目录是 ``<根>/<租户键>/``，一个租户的所有会话共用，路径里不再有会话 id。"""
    app = env.make("t-tenant")
    for session_id in ("s-1", "s-2"):
        await request(app, "POST", "/api/v1/chat/completions", **chat(session_id, "你好"))
    await request(
        app, "POST", "/api/v1/chat/completions", **chat("s-1", "你好", headers=BOB_HEADERS)
    )

    assert sorted(p.name for p in env.root.iterdir()) == sorted([ALICE.key, BOB.key])
    assert all(p.is_dir() for p in env.root.iterdir())

    alice_entry = app.state.registry.get("s-1", scope=ALICE)
    bob_entry = app.state.registry.get("s-1", scope=BOB)
    assert alice_entry is not None and bob_entry is not None
    assert alice_entry.harness.context is not None and bob_entry.harness.context is not None
    assert alice_entry.harness.context.cwd == str(env.root / ALICE.key)
    assert bob_entry.harness.context.cwd == str(env.root / BOB.key)
    # 上下文里的智能体标识带租户键，历史、检查点和 CLI 会话 id 都跟着它分开。
    assert alice_entry.harness.context.agent_id == ALICE.agent_id
    assert bob_entry.harness.context.agent_id == BOB.agent_id


@pytest.mark.asyncio
async def test_a_hostile_session_id_never_becomes_a_path(env: Any) -> None:
    """会话 id 来自请求。它只用来认会话，不再进路径，带 ``..`` 也走不出租户目录。"""
    app = env.make("t-tenant")
    hostile = "../../etc"
    response = await request(
        app, "POST", "/api/v1/chat/completions", **chat(hostile, "你好")
    )
    assert kinds(response)[-1] == "chat.final"

    assert [p.name for p in env.root.iterdir()] == [ALICE.key]
    entry = app.state.registry.get(hostile, scope=ALICE)
    assert entry is not None and entry.harness.context is not None
    assert entry.harness.context.cwd == str(env.root / ALICE.key)


# --------------------------------------------------------------------------
# 同一个会话 id，两个租户
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_same_session_id_under_two_tenants_is_two_sessions(env: Any) -> None:
    """B 带着和 A 相同的会话 id 发消息，起的是 B 自己的厂商进程，A 的那一轮不受影响。"""
    app = env.make("t-tenant-gated")
    alice_turn = open_request(
        app, "POST", "/api/v1/chat/completions", **chat("s-1", "A 的第一问", request_id="a")
    )
    alice_harness = await wait_for_harness(app, "s-1", ALICE)
    await asyncio.wait_for(alice_harness.turn_started.wait(), timeout=3)

    bob_turn = open_request(
        app, "POST", "/api/v1/chat/completions",
        **chat("s-1", "B 的问题", request_id="b", headers=BOB_HEADERS),
    )
    bob_harness = await wait_for_harness(app, "s-1", BOB)
    assert bob_harness is not alice_harness
    assert len(app.state.registry) == 2

    bob_harness.gate.set()
    await asyncio.wait_for(bob_turn.done.wait(), timeout=3)
    assert bob_turn.sse()[-1]["payload"]["event_type"] == "chat.final"
    assert not alice_turn.done.is_set(), "B 的消息不能接到 A 正在跑的那一轮上"

    alice_harness.gate.set()
    await asyncio.wait_for(alice_turn.done.wait(), timeout=3)
    assert alice_turn.sse()[-1]["payload"]["content"] == ANSWER

    assert await history(app, "s-1") == [("user", "A 的第一问"), ("assistant", ANSWER)]
    assert await history(app, "s-1", **BOB_HEADERS) == [("user", "B 的问题"), ("assistant", ANSWER)]


@pytest.mark.asyncio
async def test_a_tenant_only_lists_reads_and_deletes_its_own_sessions(env: Any) -> None:
    app = env.make("t-tenant")
    await request(app, "POST", "/api/v1/chat/completions", **chat("s-a", "A 的问题"))
    await request(
        app, "POST", "/api/v1/chat/completions",
        **chat("s-b", "B 的问题", headers=BOB_HEADERS),
    )

    def listed(response: Any) -> list[str]:
        assert response.json()["ok"] is True
        assert response.json()["data"]["total"] == 1
        return [s["session_id"] for s in response.json()["data"]["sessions"]]

    alice_list = await request(app, "GET", "/api/v1/sessions")
    bob_list = await request(app, "GET", "/api/v1/sessions", headers=BOB_HEADERS)
    assert listed(alice_list) == ["s-a"]
    assert listed(bob_list) == ["s-b"]

    # B 拿着 A 的会话 id：读不到历史，元数据里没有标题，也看不到 A 的会话还在内存里。
    assert await history(app, "s-a", **BOB_HEADERS) == []
    meta = await request(app, "GET", "/api/v1/sessions/s-a", headers=BOB_HEADERS)
    assert meta.json()["data"] == {
        "session_id": "s-a", "work_mode": "work", "persist_session": True,
        "agent_id": AGENT, "in_memory": False,
    }

    # B 删不掉 A 的会话：删完之后 A 的历史、厂商进程都还在，还能接着聊。
    deleted = await request(app, "DELETE", "/api/v1/sessions/s-a", headers=BOB_HEADERS)
    assert deleted.json()["data"] == {"session_id": "s-a", "deleted": True}
    assert app.state.registry.get("s-a", scope=ALICE) is not None
    assert await history(app, "s-a") == [("user", "A 的问题"), ("assistant", ANSWER)]
    follow_up = await request(app, "POST", "/api/v1/chat/completions", **chat("s-a", "A 的第二问"))
    assert follow_up.sse()[-1]["payload"]["content"] == ANSWER
    assert listed(await request(app, "GET", "/api/v1/sessions")) == ["s-a"]


# --------------------------------------------------------------------------
# 停止、插话
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_tenant_cannot_stop_another_tenants_turn(env: Any) -> None:
    app = env.make("t-tenant-gated")
    alice_turn = open_request(
        app, "POST", "/api/v1/chat/completions", **chat("s-1", "A 的长任务", request_id="a")
    )
    alice_harness = await wait_for_harness(app, "s-1", ALICE)
    await asyncio.wait_for(alice_harness.turn_started.wait(), timeout=3)

    stopped = await request(
        app, "POST", "/api/v1/chat/s-1/actions/interrupt",
        headers={"X-Request-Id": "stop-b", **SSE, **BOB_HEADERS}, json_body={"session_id": "s-1"},
    )
    assert stopped.sse()[0]["payload"]["success"] is True
    assert alice_harness.state is HarnessState.RUNNING, "B 的停止键停掉了 A 的那一轮"

    alice_harness.gate.set()
    await asyncio.wait_for(alice_turn.done.wait(), timeout=3)
    last = alice_turn.sse()[-1]
    assert last["payload"]["event_type"] == "chat.final"
    assert last["payload"]["content"] == ANSWER
    assert not last["payload"].get("interrupted")


@pytest.mark.asyncio
async def test_a_tenant_cannot_cancel_another_tenants_queued_steer(env: Any) -> None:
    """A 插的话还在等接棒，B 按停止键：A 的插话不能被作废，A 的那一轮也不能被停掉。"""
    app = env.make("t-tenant-pseudo")
    parent = open_request(
        app, "POST", "/api/v1/chat/completions", **chat("s-1", "先做A", request_id="a")
    )
    harness = await wait_for_harness(app, "s-1", ALICE)
    await asyncio.wait_for(harness.turn_started.wait(), timeout=3)
    steer = open_request(
        app, "POST", "/api/v1/chat/completions",
        **chat("s-1", "改做B", request_id="b", extra={"input_mode": "steer"}),
    )
    await asyncio.wait_for(steer.done.wait(), timeout=3)
    assert steer.sse()[0]["payload"]["event_type"] == "runtime.accepted"

    stopped = await request(
        app, "POST", "/api/v1/chat/s-1/actions/interrupt",
        headers={"X-Request-Id": "stop-b", **SSE, **BOB_HEADERS}, json_body={"session_id": "s-1"},
    )
    assert stopped.sse()[0]["payload"]["success"] is True

    await wait_until(lambda: "chat.input_received" in kinds(parent))
    harness.gate.set()
    await asyncio.wait_for(parent.done.wait(), timeout=3)
    frames = parent.sse()
    assert frames[-1]["payload"]["event_type"] == "chat.final"
    assert frames[-1]["payload"]["content"] == ANSWER
    assert not any(f["payload"].get("interrupted") for f in frames)
    assert await history(app, "s-1") == [
        ("user", "先做A"), ("assistant", "看一下"), ("user", "改做B"), ("assistant", ANSWER),
    ]


# --------------------------------------------------------------------------
# 检查点
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_tenant_cannot_resume_another_tenants_checkpoint(env: Any) -> None:
    """检查点按租户分开存。B 用同一个会话 id，续不上 A 的厂商会话。"""
    app = env.make("t-tenant")
    await request(app, "POST", "/api/v1/chat/completions", **chat("s-1", "A 的第一问"))
    first = app.state.registry.get("s-1", scope=ALICE).harness.provider_session_id

    # 会话被回收（空闲到期或换副本）之后再发消息，靠检查点续回原来的厂商会话。
    await app.state.registry.release("s-1", scope=ALICE)
    await request(app, "POST", "/api/v1/chat/completions", **chat("s-1", "A 的第二问"))
    resumed = app.state.registry.get("s-1", scope=ALICE).harness.provider_session_id
    assert resumed == first

    await request(
        app, "POST", "/api/v1/chat/completions", **chat("s-1", "B 的问题", headers=BOB_HEADERS)
    )
    bob = app.state.registry.get("s-1", scope=BOB).harness.provider_session_id
    assert bob != first


def test_the_cli_session_id_differs_per_tenant() -> None:
    """Claude Code 的会话 id 由"宿主会话 id 加 agent_id"派生，所以各租户在 CLI 那边也不是同一个会话。"""
    assert derive_session_id(host_session_id="s-1", agent_id=ALICE.agent_id) != derive_session_id(
        host_session_id="s-1", agent_id=BOB.agent_id
    )


# --------------------------------------------------------------------------
# 存储
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_the_in_memory_timeline_is_scoped_by_agent() -> None:
    journal = InMemoryJournal()
    record = {"role": "user", "content": "A 的问题"}

    await journal.append("s-1", record, agent_id=ALICE.agent_id)
    await journal.append("s-2", record, agent_id=BOB.agent_id)

    assert [s["session_id"] for s in await journal.sessions(agent_id=ALICE.agent_id)] == ["s-1"]
    assert [s["session_id"] for s in await journal.sessions(agent_id=BOB.agent_id)] == ["s-2"]
    assert await journal.count(agent_id=ALICE.agent_id) == 1

    assert len(await journal.read("s-1", agent_id=ALICE.agent_id)) == 1
    assert await journal.read("s-1", agent_id=BOB.agent_id) == []
    assert await journal.summary("s-1", agent_id=BOB.agent_id) is None

    await journal.clear("s-1", agent_id=BOB.agent_id)
    assert len(await journal.read("s-1", agent_id=ALICE.agent_id)) == 1
