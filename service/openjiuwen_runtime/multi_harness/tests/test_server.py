"""服务入口的 HTTP 契约。

这组用例锁的是**gateway 怎么调我、怎么读我**，不是自己的设计选择。依据逐条对照
过 gateway 的路由表、一元响应解析和流式等待逻辑，改动前必须先回去核对。

三条总规矩，每个用例都在其中一条上：

- 一元响应是 ``{request_id, ok, data|error}`` 信封，``ok`` 缺省算失败
- 任何情况下都不回 5xx / 429（gateway 见到就换副本重试），出错也回 200 加失败信封
- 流式请求一定以一个 ``is_complete`` 的帧收尾
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from ..app.server import build_app, provider_options_from_env
from ..app.tenancy import Tenant, tenant_from_headers
from ..contract.state import HarnessState
from ..kit.turn_runtime import PendingTurn
from ..providers import UnknownProviderError, get_provider, register
from .asgi_client import DEFAULT_IDENTITY, open_request, request
from .fake_harness import FakeHarness, FakeProvider

SSE = {"Accept": "text/event-stream"}

#: 默认身份对应的租户。智能体标识是默认值 ``multi-harness``（fixture 里清掉了环境变量）。
TENANT: Tenant = tenant_from_headers(DEFAULT_IDENTITY, agent_id="multi-harness")

#: 假 harness 的默认回答（三段增量拼起来）。
ANSWER = "看一下差异……"

#: 一个长得像凭据的值，用来验证脱敏。
LEAK = "sk-live-0123456789abcdef"


class LeakyHarness(FakeHarness):
    """执行中抛出一个带凭据的异常——模拟子进程把环境变量回显进了报错。"""

    async def _execute_turn(self, turn: PendingTurn) -> Any:
        raise RuntimeError(f"connect failed; Authorization: Bearer {LEAK}")


def _register(name: str, **kwargs: Any) -> None:
    register(name, lambda: FakeProvider(**kwargs), replace=True)


_register("t-plain", tool_name=None)
_register("t-gated", tool_name=None, gate=True)
_register("t-pseudo", tool_name=None, gate=True, steer_merged=False)
_register("t-leaky", harness_cls=LeakyHarness)


@pytest.fixture
async def make_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """按给定的测试大厨建应用；用完把会话都收掉。"""
    for name in (
        "GATEWAY_DB_HOST", "MULTI_HARNESS_PROVIDER_OPTIONS", "MULTI_HARNESS_AGENT_ID", "DEMO_API_TOKEN"
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MULTI_HARNESS_WORKSPACE", str(tmp_path / "ws"))
    apps: list[Any] = []

    def _make(provider: str) -> Any:
        monkeypatch.setenv("MULTI_HARNESS_PROVIDER", provider)
        app = build_app()
        apps.append(app)
        return app

    yield _make
    for app in apps:
        await app.state.registry.close()


def chat(session_id: str, text: str, request_id: str = "r-1") -> dict[str, Any]:
    return {
        "headers": {"X-Request-Id": request_id, "X-Channel-Id": "web", "X-Session-Id": session_id, **SSE},
        "json_body": {"query": text},
    }


async def wait_for_harness(app: Any, session_id: str, timeout: float = 3.0) -> FakeHarness:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        entry = app.state.registry.get(session_id, scope=TENANT)
        if entry is not None:
            assert isinstance(entry.harness, FakeHarness)
            return entry.harness
        await asyncio.sleep(0.01)
    raise AssertionError(f"session {session_id} was never created")


async def wait_until(predicate: Any, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met in time")


# --------------------------------------------------------------------------
# 健康
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_health_is_what_the_gateway_connection_check_expects(make_app: Any) -> None:
    """gateway 连接时就看 ``ok``：不为真它会认为这个副本起不来。"""
    response = await request(make_app("t-plain"), "GET", "/api/v1/health")
    assert response.status == 200
    body = response.json()
    assert body["ok"] is True
    assert {"sessions", "max_sessions", "subprocesses", "max_subprocesses"} <= set(body["capacity"])


# --------------------------------------------------------------------------
# 一元信封
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_session_create_returns_the_envelope(make_app: Any) -> None:
    """gateway 在第一次对话之前先调这个。裸的业务对象会被它判成"失败且没有原因"。"""
    response = await request(
        make_app("t-plain"), "POST", "/api/v1/sessions",
        headers={"X-Request-Id": "r-9", "X-Session-Id": "web_s1"}, json_body={},
    )
    assert response.status == 200
    body = response.json()
    assert body["request_id"] == "r-9" and body["ok"] is True
    assert body["data"]["sessionId"] == body["data"]["session_id"] == "web_s1"


@pytest.mark.asyncio
async def test_business_rejection_is_a_failure_envelope_not_a_400(make_app: Any) -> None:
    response = await request(make_app("t-plain"), "GET", "/api/v1/sessions?limit=abc")
    assert response.status == 200
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_unimplemented_endpoints_say_so_instead_of_failing(make_app: Any) -> None:
    """gateway 可能调的端点有两百多个。没实现的要明说"不支持"。

    回 404 会被当成路由配错；回 500 会让 gateway 换一个副本重试，重试多少次都一样。
    """
    app = make_app("t-plain")
    response = await request(app, "POST", "/api/v1/mcp/servers", json_body={})
    assert response.status == 200
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "METHOD_NOT_SUPPORTED"

    missing = await request(app, "GET", "/api/v1/no/such/path")
    assert missing.status == 200 and missing.json()["ok"] is False


@pytest.mark.asyncio
async def test_unimplemented_endpoint_requested_as_a_stream_still_ends_the_stream(make_app: Any) -> None:
    """按流式调进来的请求，回信封是读不懂的；要回一帧带 ``is_complete`` 的错误。"""
    response = await request(
        make_app("t-plain"), "POST", "/api/v1/chat/web_s1/actions/answer",
        headers={"X-Request-Id": "r-2", **SSE}, json_body={},
    )
    assert response.status == 200
    frames = response.sse()
    assert len(frames) == 1
    assert frames[0]["request_id"] == "r-2"
    assert frames[0]["payload"]["event_type"] == "chat.error"
    assert frames[0]["is_complete"] is True


@pytest.mark.asyncio
async def test_a_crashing_handler_is_a_failure_envelope_not_a_500(make_app: Any) -> None:
    app = make_app("t-plain")

    class BrokenJournal:
        async def summary(self, session_id: str, *, agent_id: str) -> Any:
            raise RuntimeError("db exploded")

    app.state.service._journal = BrokenJournal()  # noqa: SLF001 - 制造故障
    response = await request(app, "GET", "/api/v1/sessions/web_s1")
    assert response.status == 200
    body = response.json()
    assert body["ok"] is False and body["error"]["code"] == "INTERNAL_ERROR"


# --------------------------------------------------------------------------
# 对话
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_chat_stream_shape(make_app: Any) -> None:
    response = await request(make_app("t-plain"), "POST", "/api/v1/chat/completions", **chat("web_s1", "你好"))
    assert response.status == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = response.sse()

    kinds = [f["payload"]["event_type"] for f in frames]
    assert kinds[0] == "chat.output_phase"
    assert kinds[1] == "chat.processing_status" and frames[1]["payload"]["is_processing"] is True
    assert "chat.delta" in kinds
    # 收尾帧带整轮的完整回答：前端会拿它整体替换正在流式显示的气泡。
    assert kinds[-1] == "chat.final" and frames[-1]["is_complete"] is True
    assert frames[-1]["payload"]["content"] == ANSWER
    assert [f["sequence"] for f in frames] == list(range(1, len(frames) + 1))
    assert {f["request_id"] for f in frames} == {"r-1"}


@pytest.mark.asyncio
async def test_chat_without_the_stream_header_is_refused_as_a_normal_error(make_app: Any) -> None:
    response = await request(
        make_app("t-plain"), "POST", "/api/v1/chat/completions",
        headers={"X-Session-Id": "web_s1"}, json_body={"query": "你好"},
    )
    assert response.status == 200
    assert response.json()["error"]["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_missing_session_id_still_closes_the_stream(make_app: Any) -> None:
    response = await request(
        make_app("t-plain"), "POST", "/api/v1/chat/completions", headers=SSE, json_body={"query": "你好"}
    )
    frames = response.sse()
    assert len(frames) == 1 and frames[0]["is_complete"] is True
    assert frames[0]["payload"]["event_type"] == "chat.error"


# --------------------------------------------------------------------------
# 停止
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_interrupt_returns_a_result_frame_and_stops_the_turn(make_app: Any) -> None:
    """gateway 开着一条流等 ``chat.interrupt_result``，且用 payload 里的 session_id 核对归属。"""
    app = make_app("t-gated")
    turn = open_request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "等等我"))
    harness = await wait_for_harness(app, "web_s1")
    await asyncio.wait_for(harness.turn_started.wait(), timeout=3)

    response = await request(
        app, "POST", "/api/v1/chat/web_s1/actions/interrupt",
        headers={"X-Request-Id": "stop-1", **SSE}, json_body={"session_id": "web_s1"},
    )
    frames = response.sse()
    assert len(frames) == 1 and frames[0]["is_complete"] is True
    assert frames[0]["request_id"] == "stop-1"
    assert frames[0]["payload"]["event_type"] == "chat.interrupt_result"
    assert frames[0]["payload"]["session_id"] == "web_s1"
    assert frames[0]["payload"]["success"] is True

    await asyncio.wait_for(turn.done.wait(), timeout=3)
    last = turn.sse()[-1]
    assert last["payload"]["event_type"] == "chat.final" and last["payload"]["interrupted"] is True


@pytest.mark.asyncio
async def test_interrupting_an_idle_session_is_a_successful_no_op(make_app: Any) -> None:
    app = make_app("t-plain")
    response = await request(
        app, "POST", "/api/v1/chat/never_seen/actions/interrupt", headers=SSE, json_body={}
    )
    frames = response.sse()
    assert frames[0]["payload"]["success"] is True and frames[0]["is_complete"] is True


# --------------------------------------------------------------------------
# 排队
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_second_message_on_a_busy_session_queues_instead_of_interleaving(make_app: Any) -> None:
    app = make_app("t-gated")
    first = open_request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "一", "a"))
    harness = await wait_for_harness(app, "web_s1")
    await asyncio.wait_for(harness.turn_started.wait(), timeout=3)

    second = open_request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "二", "b"))
    # 第二条请求不能干等：中间层对"多久没收到数据"有上限，所以要立刻说一声"已排队"。
    await wait_until(lambda: len(second.sse()) >= 1)
    assert second.sse()[0]["payload"]["current_task"] == "queued"
    assert len(first.sse()) == 3  # 输出阶段 + 状态 + 第一段增量，然后卡住

    assert harness.gate is not None
    harness.gate.set()
    await asyncio.wait_for(asyncio.gather(first.done.wait(), second.done.wait()), timeout=3)

    for stream, request_id in ((first, "a"), (second, "b")):
        frames = stream.sse()
        assert frames[-1]["payload"]["event_type"] == "chat.final" and frames[-1]["is_complete"] is True
        assert frames[-1]["payload"]["content"] == ANSWER
        assert {f["request_id"] for f in frames} == {request_id}


@pytest.mark.asyncio
async def test_a_steer_request_on_a_busy_session_is_merged_into_the_running_turn(make_app: Any) -> None:
    """带 ``input_mode: "steer"`` 的请求并进正在跑的那一轮，不排队。

    回执必须是 ``runtime.accepted`` 且 ``input_boundary`` 为 ``"stream"``，还要带**它自己
    的**请求号（gateway 不会替这一事件补）；"已并入"的通知则走正在跑的那条流。这两
    个形状都是前端写死的，错一个页面上的"消息队列"就点不动。
    """
    app = make_app("t-gated")
    first = open_request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "一", "a"))
    harness = await wait_for_harness(app, "web_s1")
    await asyncio.wait_for(harness.turn_started.wait(), timeout=3)

    steer = open_request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers={"X-Request-Id": "b", "X-Channel-Id": "web", "X-Session-Id": "web_s1", **SSE},
        json_body={"query": "插一句", "input_mode": "steer"},
    )
    await asyncio.wait_for(steer.done.wait(), timeout=3)
    assert len(steer.sse()) == 1
    receipt = steer.sse()[0]
    assert receipt["payload"]["event_type"] == "runtime.accepted"
    assert receipt["payload"]["request_id"] == "b"
    assert receipt["payload"]["input_boundary"] == "stream"
    assert receipt["is_complete"] is True
    assert receipt["request_id"] == "b"

    # 正在跑的那条流不等这一轮结束就通知出去：前端据此把消息从队列里拿掉、画成气泡。
    await wait_until(lambda: "chat.input_received" in [f["payload"]["event_type"] for f in first.sse()])
    notice = next(f["payload"] for f in first.sse() if f["payload"]["event_type"] == "chat.input_received")
    assert notice["session_id"] == "web_s1"
    assert notice["input_request_id"] == "b"
    assert notice["content"] == "插一句"
    assert isinstance(notice["timestamp"], int)

    assert harness.gate is not None
    harness.gate.set()
    await asyncio.wait_for(first.done.wait(), timeout=3)
    frames = first.sse()
    kinds = [f["payload"]["event_type"] for f in frames]
    assert kinds.index("chat.input_received") < kinds.index("chat.final")
    assert "插一句" in frames[-1]["payload"]["content"]
    assert {f["request_id"] for f in frames} == {"a"}


@pytest.mark.asyncio
async def test_a_pseudo_steer_falls_back_to_a_new_turn_on_the_parent_stream(make_app: Any) -> None:
    """伪插话（provider 打断当前轮、不收下插话）的回复必须出在**父流**上。

    线上缺陷的回归锁：回落轮曾跑在插话请求自己的流上，而前端只渲染父流——用户
    完全看不到任何输出。正确形状：插话请求只回一帧 ``runtime.accepted``；父请求
    吞掉被打断轮的 interrupted 终态，接着把插话提交成新轮，以它的 ``chat.final``
    收尾。
    """
    app = make_app("t-pseudo")
    first = open_request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "先做A", "a"))
    harness = await wait_for_harness(app, "web_s1")
    await asyncio.wait_for(harness.turn_started.wait(), timeout=3)

    steer = open_request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers={"X-Request-Id": "b", "X-Channel-Id": "web", "X-Session-Id": "web_s1", **SSE},
        json_body={"query": "改做B", "input_mode": "steer"},
    )
    await asyncio.wait_for(steer.done.wait(), timeout=3)
    # 与真插话同形：插话请求的流到回执为止。
    assert len(steer.sse()) == 1
    receipt = steer.sse()[0]
    assert receipt["payload"]["event_type"] == "runtime.accepted"
    assert receipt["payload"]["request_id"] == "b"
    assert receipt["is_complete"] is True

    # 插话的通知出在父流，前端据此把消息画成气泡。
    await wait_until(lambda: "chat.input_received" in [f["payload"]["event_type"] for f in first.sse()])

    harness.gate.set()
    await asyncio.wait_for(first.done.wait(), timeout=3)
    frames = first.sse()
    kinds = [f["payload"]["event_type"] for f in frames]
    assert kinds.index("chat.input_received") < kinds.index("chat.final")
    # 被打断轮的 interrupted 终态被吞掉，不外发；父流以回落轮的终态收尾。
    assert not any(f["payload"].get("interrupted") for f in frames)
    assert frames[-1]["payload"]["event_type"] == "chat.final"
    assert frames[-1]["is_complete"] is True
    assert frames[-1]["payload"]["content"] == ANSWER
    assert {f["request_id"] for f in frames} == {"a"}

    boundary = kinds.index("chat.input_received")
    old_phase = next(f["payload"]["output_phase_id"] for f in frames[:boundary]
                     if f["payload"]["event_type"] == "chat.output_phase")
    continuation = frames[boundary + 1:]
    final_phase = frames[-1]["payload"]["output_phase_id"]
    assert final_phase != old_phase
    marker = next(i for i, f in enumerate(continuation)
                  if f["payload"]["event_type"] == "chat.output_phase"
                  and f["payload"]["output_phase_id"] == final_phase)
    outputs = [f["payload"] for f in continuation[marker + 1:]
               if f["payload"]["event_type"] in ("chat.delta", "chat.reasoning", "chat.final")]
    assert outputs and all(p["output_phase_id"] == final_phase for p in outputs)
    notice_order = frames[boundary]["payload"]["output_order"]
    final_order = frames[-1]["payload"]["output_order"]
    assert notice_order["request_id"] == final_order["request_id"] == "a"
    assert notice_order["sequence"] < final_order["sequence"]
    orders = [f["payload"]["output_order"]["sequence"] for f in frames
              if f["payload"]["event_type"].startswith("chat.")]
    assert orders == sorted(set(orders))

    # 历史按真实顺序落账：第一轮的半截回答、插话那句、回落轮的完整回答。
    history = await request(app, "GET", "/api/v1/sessions/web_s1/history")
    assert [(m["role"], m["content"]) for m in history.json()["data"]["messages"]] == [
        ("user", "先做A"), ("assistant", "看一下"), ("user", "改做B"), ("assistant", ANSWER),
    ]


@pytest.mark.asyncio
async def test_a_client_that_disconnects_mid_turn_does_not_poison_the_next_request(make_app: Any) -> None:
    """中途断开的那一轮要被停掉，它的残留事件不能出现在下一轮的流里。

    残留事件里有一条终态帧。下一轮的流要是先读到它，会瞬间"结束"，还给用户看一条
    上一轮的半截回答。
    """
    app = make_app("t-gated")
    abandoned = open_request(
        app, "POST", "/api/v1/chat/completions", **chat("web_s1", "不要这轮了", "a")
    )
    harness = await wait_for_harness(app, "web_s1")
    await asyncio.wait_for(harness.turn_started.wait(), timeout=3)

    abandoned.disconnect()
    await asyncio.wait_for(abandoned.done.wait(), timeout=3)
    await wait_until(lambda: harness.state is HarnessState.IDLE)

    second = open_request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "重新来", "b"))
    await wait_until(lambda: harness.state is HarnessState.RUNNING)
    assert harness.gate is not None
    harness.gate.set()
    await asyncio.wait_for(second.done.wait(), timeout=3)

    frames = second.sse()
    assert frames[-1]["payload"]["event_type"] == "chat.final" and frames[-1]["is_complete"] is True
    assert frames[-1]["payload"]["content"] == ANSWER
    assert "不要这轮了" not in second.body.decode("utf-8")
    assert not any(f["payload"].get("interrupted") for f in frames)

    history = await request(app, "GET", "/api/v1/sessions/web_s1/history")
    assert [(m["role"], m["content"]) for m in history.json()["data"]["messages"]] == [
        ("user", "不要这轮了"), ("user", "重新来"), ("assistant", ANSWER),
    ]


# --------------------------------------------------------------------------
# 历史
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_history_replays_what_was_shown(make_app: Any) -> None:
    app = make_app("t-plain")
    for text in ("第一问", "第二问"):
        await request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", text))

    as_json = await request(app, "GET", "/api/v1/sessions/web_s1/history")
    assert as_json.status == 200 and as_json.json()["ok"] is True
    messages = as_json.json()["data"]["messages"]
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "第一问"), ("assistant", ANSWER), ("user", "第二问"), ("assistant", ANSWER),
    ]
    # 前端历史恢复认的形状：助手记录带 event_type，时间戳是能被 Date.parse 解析的 ISO 串
    assert messages[1]["event_type"] == "chat.final" and "T" in messages[1]["timestamp"]
    assert "event_type" not in messages[0]

    as_stream = await request(
        app, "GET", "/api/v1/sessions/web_s1/history/stream",
        headers={"X-Request-Id": "h-1", **SSE},
    )
    frames = as_stream.sse()
    assert [f["payload"]["message"] for f in frames[:-1]] == messages
    assert frames[-1]["payload"]["status"] == "done" and frames[-1]["is_complete"] is True
    assert frames[-1]["payload"]["session_id"] == "web_s1"
    assert all(f["payload"]["event_type"] == "history.message" for f in frames)
    # Web 前端按游标过滤帧，并靠 done 帧上的分页元数据收尾；缺了会一直等到 30 秒超时。
    for frame in frames:
        payload = frame["payload"]
        assert payload["cursor"] is None
        assert payload["next_cursor"] is None
        assert payload["has_more"] is False
        assert payload["snapshot_id"] is None
        assert payload["snapshot_end"] == 0
        assert payload["subagent_id"] == ""
        assert (payload["page_idx"], payload["total_pages"]) == (1, 1)

    with_cursor = await request(
        app, "GET", "/api/v1/sessions/web_s1/history/stream?cursor=c-2",
        headers={"X-Request-Id": "h-2", **SSE},
    )
    assert [f["payload"]["cursor"] for f in with_cursor.sse()] == ["c-2"] * 5


@pytest.mark.asyncio
async def test_history_of_an_unknown_session_is_empty_not_an_error(make_app: Any) -> None:
    app = make_app("t-plain")
    as_json = await request(app, "GET", "/api/v1/sessions/never_seen/history")
    assert as_json.json()["data"]["messages"] == []
    as_stream = await request(app, "GET", "/api/v1/sessions/never_seen/history/stream", headers=SSE)
    assert len(as_stream.sse()) == 1 and as_stream.sse()[0]["payload"]["status"] == "done"


@pytest.mark.asyncio
async def test_a_failed_turn_leaves_the_question_in_history_without_an_answer(make_app: Any) -> None:
    app = make_app("t-leaky")
    await request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "会失败的一问"))
    history = await request(app, "GET", "/api/v1/sessions/web_s1/history")
    assert [(m["role"], m["content"]) for m in history.json()["data"]["messages"]] == [("user", "会失败的一问")]


# --------------------------------------------------------------------------
# 会话管理
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_session_list_metadata_switch_and_delete(make_app: Any) -> None:
    app = make_app("t-plain")
    await request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "帮我看看这个改动"))

    listed = await request(app, "GET", "/api/v1/sessions?limit=5&offset=0")
    assert listed.json()["ok"] is True
    data = listed.json()["data"]
    assert [s["session_id"] for s in data["sessions"]] == ["web_s1"]
    assert data["sessions"][0]["title"] == "帮我看看这个改动"
    assert (data["total"], data["limit"], data["offset"]) == (1, 5, 0)

    meta = await request(app, "GET", "/api/v1/sessions/web_s1")
    assert meta.json()["data"]["session_id"] == "web_s1"
    assert meta.json()["data"]["title"] == "帮我看看这个改动"

    switched = await request(
        app, "POST", "/api/v1/sessions/web_s1/actions/switch", json_body={"mode": "work"}
    )
    assert switched.json()["data"] == {
        "session_id": "web_s1", "mode": "work", "switched": True, "moa_enabled": False,
    }

    deleted = await request(app, "DELETE", "/api/v1/sessions/web_s1")
    assert deleted.json()["data"] == {"session_id": "web_s1", "deleted": True}
    assert app.state.registry.get("web_s1", scope=TENANT) is None
    history = await request(app, "GET", "/api/v1/sessions/web_s1/history")
    assert history.json()["data"]["messages"] == []


@pytest.mark.asyncio
async def test_cron_id_echoed_in_create_metadata_and_list(make_app: Any) -> None:
    """cron_id 必须在 session.create / get_metadata / session.list 三处回显。

    网关 ``/sessions/{id}/live`` 靠 ``data.cron_id`` 判定是否走 cron_live_bus；
    前端靠 ``session.cron_id`` 决定是否订阅实时流。任何一处缺失 → 看不到实时输出。
    """
    app = make_app("t-plain")
    created = await request(
        app, "POST", "/api/v1/sessions",
        headers={"X-Request-Id": "r-cron", "X-Session-Id": "web_cron1"},
        json_body={"cron_id": "job-cron-test"},
    )
    assert created.json()["data"]["cron_id"] == "job-cron-test"

    # 发一条消息让 journal 有记录（session.list 只列有消息的会话）
    await request(app, "POST", "/api/v1/chat/completions", **chat("web_cron1", "搜索AI资讯"))

    meta = await request(app, "GET", "/api/v1/sessions/web_cron1")
    assert meta.json()["data"]["cron_id"] == "job-cron-test"

    listed = await request(app, "GET", "/api/v1/sessions?limit=10")
    cron_sessions = [
        s for s in listed.json()["data"]["sessions"]
        if s["session_id"] == "web_cron1"
    ]
    assert cron_sessions and cron_sessions[0]["cron_id"] == "job-cron-test"

    # 删除后 cron_id 也清掉
    await request(app, "DELETE", "/api/v1/sessions/web_cron1")
    meta_after = await request(app, "GET", "/api/v1/sessions/web_cron1")
    assert "cron_id" not in (meta_after.json().get("data") or {})


# --------------------------------------------------------------------------
# 脱敏
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_secrets_from_the_environment_never_reach_the_browser(
    make_app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """报错文本可能来自子进程 stderr，那里会回显环境变量里的凭据。"""
    monkeypatch.setenv("DEMO_API_TOKEN", LEAK)
    app = make_app("t-leaky")
    response = await request(app, "POST", "/api/v1/chat/completions", **chat("web_s1", "你好"))
    last = response.sse()[-1]
    assert last["payload"]["event_type"] == "chat.error" and last["is_complete"] is True
    assert LEAK not in response.body.decode("utf-8")
    assert "***" in last["payload"]["error"]
    assert "connect failed" in last["payload"]["error"]


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------

def test_provider_options_must_be_valid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """一段解析不了的 JSON 如果被当成空配置，表现为"明明配了却没生效"。"""
    monkeypatch.setenv("MULTI_HARNESS_PROVIDER_OPTIONS", '{"permission_mode": ')
    with pytest.raises(RuntimeError):
        provider_options_from_env()
    monkeypatch.setenv("MULTI_HARNESS_PROVIDER_OPTIONS", '["not", "an", "object"]')
    with pytest.raises(RuntimeError):
        provider_options_from_env()
    monkeypatch.setenv("MULTI_HARNESS_PROVIDER_OPTIONS", '{"permission_mode": "default"}')
    assert provider_options_from_env() == {"permission_mode": "default"}
    monkeypatch.delenv("MULTI_HARNESS_PROVIDER_OPTIONS")
    assert provider_options_from_env() == {}


def test_an_unusable_workspace_fails_startup_with_a_clear_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """工作目录建不出来，启动就该失败并说清原因。

    "健康但每个会话都起不来"是最难排查的一种故障。真机上撞到过：新挂的卷根目录归
    root，非 root 的进程在上面建不了子目录。
    """
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("MULTI_HARNESS_WORKSPACE", str(blocker / "ws"))
    with pytest.raises(RuntimeError, match="workspace root .* is not writable .*uid 1000"):
        build_app()


def test_provider_registry_rejects_unknown_and_silent_overrides() -> None:
    with pytest.raises(UnknownProviderError):
        get_provider("no-such-provider")
    with pytest.raises(ValueError):
        register("t-plain", lambda: FakeProvider(), replace=False)
    assert get_provider("claudecode").card.name == "claudecode"
