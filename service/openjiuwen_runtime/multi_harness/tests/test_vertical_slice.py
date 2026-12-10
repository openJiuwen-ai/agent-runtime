"""竖切测试：会话层 + 事件投影 + 对外服务面。

验收的是"web 上能说话"这条最窄链路，所以断言集中在三件事：

1. 对外帧的形状与既有 AgentServer 一致（gateway 不用改）
2. 任何路径都以一个 ``is_complete`` 的帧收尾（否则浏览器一直转圈）
3. 资源闸门按子进程数而不是会话数计量
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from ..app import API_PREFIX, ChatService, sse_frame
from ..contract import (
    Checkpoint,
    CheckpointReason,
    DiagnosticEvent,
    DiagnosticLevel,
    HarnessContext,
    HarnessEvent,
    HarnessState,
    OutputChannel,
    OutputEvent,
    OutputOperation,
    TurnEvent,
    TurnPhase,
    build_completed,
    build_failed,
)
from ..contract.results import TurnError
from ..host import (
    InMemoryCheckpointSink,
    SessionCapacityError,
    SessionLimits,
    SessionRegistry,
)
from ..wire import PUSH_READY, project_event
from .fake_harness import FakeHarness


# --------------------------------------------------------------------------
# 事件投影
# --------------------------------------------------------------------------

def envelope(payload: Any, *, turn_id: str | None = "t1") -> HarnessEvent:
    return HarnessEvent(sequence=1, payload=payload, turn_id=turn_id)


def test_text_delta_becomes_chat_delta() -> None:
    frame = project_event(envelope(OutputEvent(output_id="o", text="你好")))
    assert frame is not None
    assert frame.event_type == "chat.delta"
    assert frame.payload["content"] == "你好"
    assert not frame.is_complete


def test_reasoning_goes_to_its_own_channel() -> None:
    frame = project_event(
        envelope(OutputEvent(output_id="o", text="想一下", channel=OutputChannel.REASONING))
    )
    assert frame is not None and frame.event_type == "chat.reasoning"


def test_turn_completion_is_the_only_thing_that_closes_the_stream() -> None:
    """一轮的结束由轮次事件决定，不是某个输出块的结束。

    否则多块输出的场景下，第一块一结束就会把流关掉。
    """
    final_output = project_event(
        envelope(OutputEvent(output_id="o", text="全文", operation=OutputOperation.FINAL))
    )
    assert final_output is not None and not final_output.is_complete

    done = project_event(
        envelope(TurnEvent(phase=TurnPhase.FINISHED, result=build_completed("t1")))
    )
    assert done is not None and done.is_complete and done.event_type == "chat.final"


def test_failed_turn_becomes_chat_error() -> None:
    result = build_failed("t1", TurnError(message="boom", category="provider_crash"))
    frame = project_event(envelope(TurnEvent(phase=TurnPhase.FAILED, result=result)))
    assert frame is not None
    assert frame.event_type == "chat.error" and frame.is_complete
    assert frame.payload["category"] == "provider_crash"


def test_debug_diagnostics_are_not_pushed_to_users() -> None:
    """调试诊断是给运维看的，推给浏览器只会制造噪音。"""
    assert project_event(envelope(DiagnosticEvent(level=DiagnosticLevel.DEBUG, message="x"))) is None
    warning = project_event(envelope(DiagnosticEvent(level=DiagnosticLevel.WARNING, message="x")))
    assert warning is not None and warning.event_type == "chat.processing_status"


def test_wire_shape_matches_the_existing_agentserver() -> None:
    """帧的键名必须与既有实现一致，否则 gateway 侧要改代码。"""
    frame = project_event(envelope(OutputEvent(output_id="o", text="hi")))
    assert frame is not None
    wire = frame.to_wire(request_id="r1", channel_id="web", sequence=7)
    assert set(wire) == {
        "request_id", "channel_id", "payload", "is_complete", "metadata", "sequence"
    }
    assert wire["payload"]["event_type"] == "chat.delta"
    assert wire["sequence"] == 7


def test_sse_encoding() -> None:
    assert sse_frame({"a": 1}) == b'data: {"a": 1}\n\n'


# --------------------------------------------------------------------------
# 会话层
# --------------------------------------------------------------------------

def make_factory(**harness_kwargs: Any):
    async def factory(session_id: str):
        harness = FakeHarness(**harness_kwargs)
        context = HarnessContext(
            agent_id="demo", host_session_id=session_id, host_capabilities=frozenset()
        )
        return harness, context

    return factory


@pytest.mark.asyncio
async def test_registry_reuses_a_live_session() -> None:
    registry = SessionRegistry(make_factory(tool_name=None))
    first = await registry.acquire("s-1")
    second = await registry.acquire("s-1")
    assert first is second
    assert len(registry) == 1
    await registry.close()


@pytest.mark.asyncio
async def test_registry_isolates_sessions() -> None:
    registry = SessionRegistry(make_factory(tool_name=None))
    a = await registry.acquire("s-1")
    b = await registry.acquire("s-2")
    assert a.harness is not b.harness
    assert len(registry) == 2
    await registry.close()


@pytest.mark.asyncio
async def test_capacity_gate_counts_subprocesses_not_sessions() -> None:
    """闸门必须按资源算。

    假 harness 申报每会话 1 个子进程。会话数上限给得很宽，子进程上限给 2——
    第三个会话必须被拦住，证明拦它的是子进程预算而不是会话数。
    """
    limits = SessionLimits(max_sessions=100, max_subprocesses=2, max_rss_mb=10_000)
    registry = SessionRegistry(make_factory(tool_name=None), limits=limits)

    await registry.acquire("s-1")
    await registry.acquire("s-2")
    with pytest.raises(SessionCapacityError) as excinfo:
        await registry.acquire("s-3")
    assert "subprocess limit" in str(excinfo.value)

    capacity = registry.capacity()
    assert capacity["subprocesses"] == 2
    assert capacity["sessions"] == 2
    await registry.close()


@pytest.mark.asyncio
async def test_memory_budget_also_gates() -> None:
    limits = SessionLimits(max_sessions=100, max_subprocesses=100, max_rss_mb=200)
    registry = SessionRegistry(make_factory(tool_name=None), limits=limits)
    await registry.acquire("s-1")  # 120 MiB
    with pytest.raises(SessionCapacityError) as excinfo:
        await registry.acquire("s-2")  # 再 120 超过 200
    assert "memory budget" in str(excinfo.value)
    await registry.close()


def test_idle_reclamation_cannot_be_disabled() -> None:
    """一次失误配置不该让回收整个失效——那会表现为内存只涨不落。"""
    with pytest.raises(ValueError):
        SessionLimits(idle_ttl_seconds=0)
    with pytest.raises(ValueError):
        SessionLimits(idle_ttl_seconds=5)


@pytest.mark.asyncio
async def test_idle_sessions_are_reclaimed() -> None:
    registry = SessionRegistry(
        make_factory(tool_name=None), limits=SessionLimits(idle_ttl_seconds=60.0)
    )
    entry = await registry.acquire("s-1")
    entry.last_used_at -= 120  # 假装闲置了两分钟
    assert await registry.reclaim_idle() == 1
    assert len(registry) == 0
    assert entry.harness.state is HarnessState.TERMINATED
    await registry.close()


@pytest.mark.asyncio
async def test_terminated_session_is_replaced_not_reused() -> None:
    """已终止的实例是吸收态，不能复用——必须新建。"""
    registry = SessionRegistry(make_factory(tool_name=None))
    first = await registry.acquire("s-1")
    await first.harness.stop()
    second = await registry.acquire("s-1")
    assert second.harness is not first.harness
    assert second.harness.state is HarnessState.IDLE
    await registry.close()


# --------------------------------------------------------------------------
# 服务面
# --------------------------------------------------------------------------

def decode(frames: list[bytes]) -> list[dict[str, Any]]:
    out = []
    for raw in frames:
        text = raw.decode()
        if text.startswith(":"):  # keepalive 注释
            continue
        out.append(json.loads(text[len("data: ") : -2]))
    return out


async def collect(service: ChatService, body: dict[str, Any]) -> list[dict[str, Any]]:
    return decode([chunk async for chunk in service.chat_stream(body)])


@pytest.mark.asyncio
async def test_chat_round_trip() -> None:
    registry = SessionRegistry(make_factory(tool_name=None))
    service = ChatService(registry)

    frames = await collect(
        service, {"request_id": "r1", "channel_id": "web", "session_id": "s-1",
                  "params": {"query": "你好"}}
    )

    kinds = [f["payload"]["event_type"] for f in frames]
    assert "chat.delta" in kinds
    assert kinds[-1] == "chat.final"
    assert frames[-1]["is_complete"] is True
    # 序号连续，前端据此排序与去重
    assert [f["sequence"] for f in frames] == list(range(1, len(frames) + 1))
    await registry.close()


@pytest.mark.asyncio
async def test_missing_session_id_still_closes_the_stream() -> None:
    """任何失败路径都必须收尾，否则浏览器一直转圈、输入框解不开。"""
    service = ChatService(SessionRegistry(make_factory(tool_name=None)))
    frames = await collect(service, {"request_id": "r1"})
    assert len(frames) == 1
    assert frames[0]["payload"]["event_type"] == "chat.error"
    assert frames[0]["is_complete"] is True


@pytest.mark.asyncio
async def test_capacity_rejection_is_retryable() -> None:
    """容量拒绝要标成可重试，上层编排才会换一个副本。"""
    limits = SessionLimits(max_sessions=1, max_subprocesses=100, max_rss_mb=100_000)
    registry = SessionRegistry(make_factory(tool_name=None), limits=limits)
    service = ChatService(registry)

    await collect(service, {"session_id": "s-1", "params": {"query": "一"}})
    frames = await collect(service, {"session_id": "s-2", "params": {"query": "二"}})

    assert frames[-1]["payload"]["event_type"] == "chat.error"
    assert frames[-1]["payload"]["category"] == "rate_limited"
    await registry.close()


@pytest.mark.asyncio
async def test_same_session_requests_are_serialised() -> None:
    """同一会话两条输入不能交错——否则轮次会抢同一个 harness。"""
    registry = SessionRegistry(make_factory(tool_name=None))
    service = ChatService(registry)

    first, second = await asyncio.gather(
        collect(service, {"session_id": "s-1", "request_id": "a", "params": {"query": "一"}}),
        collect(service, {"session_id": "s-1", "request_id": "b", "params": {"query": "二"}}),
    )
    for frames in (first, second):
        assert frames[-1]["is_complete"] is True
        assert frames[-1]["payload"]["event_type"] == "chat.final"
    await registry.close()


@pytest.mark.asyncio
async def test_push_stream_starts_with_push_ready() -> None:
    """不发这一帧，gateway 会一直卡在等待通道就绪。"""
    service = ChatService(SessionRegistry(make_factory(tool_name=None)))
    stream = service.events_stream()
    first = await stream.__anext__()
    assert json.loads(first.decode()[len("data: ") : -2]) == PUSH_READY
    await stream.aclose()


def test_health_reports_capacity() -> None:
    registry = SessionRegistry(make_factory(tool_name=None))
    body = ChatService(registry).health()
    assert body["ok"] is True
    assert "subprocesses" in body["capacity"]


def test_api_prefix_matches_the_existing_server() -> None:
    assert API_PREFIX == "/api/v1"


# --------------------------------------------------------------------------
# 检查点存储
# --------------------------------------------------------------------------

def checkpoint(sequence: int, cid: str, data: dict[str, Any] | None = None) -> Checkpoint:
    return Checkpoint(
        provider="fake", agent_id="demo", host_session_id="s-1",
        checkpoint_id=cid, sequence=sequence, data=data or {"provider_session_id": "p-1"},
    )


@pytest.mark.asyncio
async def test_checkpoint_replay_is_idempotent() -> None:
    sink = InMemoryCheckpointSink()
    first = await sink.save(checkpoint(1, "cp-1"), reason=CheckpointReason.TURN_COMPLETED)
    again = await sink.save(checkpoint(1, "cp-1"), reason=CheckpointReason.TURN_COMPLETED)
    assert first == again


@pytest.mark.asyncio
async def test_checkpoint_sequence_cannot_go_backwards() -> None:
    from ..contract import CheckpointConflict

    sink = InMemoryCheckpointSink()
    await sink.save(checkpoint(5, "cp-5"), reason=CheckpointReason.TURN_COMPLETED)
    with pytest.raises(CheckpointConflict):
        await sink.save(checkpoint(4, "cp-4"), reason=CheckpointReason.TURN_COMPLETED)


@pytest.mark.asyncio
async def test_checkpoint_round_trip() -> None:
    sink = InMemoryCheckpointSink()
    await sink.save(checkpoint(1, "cp-1"), reason=CheckpointReason.SESSION_STARTED)
    loaded = await sink.load(provider="fake", agent_id="demo", host_session_id="s-1")
    assert loaded is not None
    assert loaded.data["provider_session_id"] == "p-1"


def test_memory_sink_reports_itself_as_non_durable() -> None:
    """退化必须是可报告的——多副本下续跑失效很难从现象反推。"""
    assert InMemoryCheckpointSink.durable is False


@pytest.mark.asyncio
async def test_configured_database_without_driver_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """数据库配了却建不起来，必须在启动时就失败。

    悄悄退化成进程内存储的话，现象是"重启之后历史和续跑没了"，而启动日志还在提示
    "请设置数据库地址"——地址明明设了。真机上撞到过：镜像里的 SQLAlchemy 比开发机新，
    异步支持成了可选安装项。
    """
    import sys

    from ..host.checkpoint_store import build_checkpoint_sink, build_gateway_engine

    monkeypatch.delenv("GATEWAY_DB_HOST", raising=False)
    assert build_gateway_engine() is None
    assert build_checkpoint_sink(build_gateway_engine()).durable is False

    monkeypatch.setenv("GATEWAY_DB_HOST", "db.example")
    monkeypatch.setitem(sys.modules, "sqlalchemy.ext.asyncio", None)
    with pytest.raises(RuntimeError, match="GATEWAY_DB_HOST is set"):
        build_checkpoint_sink(build_gateway_engine())


# --------------------------------------------------------------------------
# gateway 契约（对照其组装器与解析器源码核实后锁定）
#
# 这组用例锁的是"对方怎么调我、怎么读我"，不是我自己的设计选择。改动这里之前
# 必须先去核对 gateway 侧的 pod_rest_map / wire_codec，否则就是单方面毁约。
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_identity_comes_from_headers_not_body() -> None:
    """gateway 的约定：body 只放业务 params，身份走 X-* 头。

    来源：其组装器自述"信封 → REST/SSE；body 保持纯 params，上下文通过内部
    header 映射"。头名已核对为 X-Request-Id / X-Channel-Id / X-Session-Id。
    """
    registry = SessionRegistry(make_factory(tool_name=None))
    service = ChatService(registry)

    frames = decode([
        chunk
        async for chunk in service.chat_stream(
            {"query": "你好"},  # 纯业务参数，没有任何身份字段
            headers={
                "X-Request-Id": "r-gw",
                "X-Channel-Id": "web",
                "X-Session-Id": "s-gw",
            },
        )
    ])

    assert frames, "应当有事件"
    assert all(f["request_id"] == "r-gw" for f in frames)
    assert all(f["channel_id"] == "web" for f in frames)
    assert frames[-1]["metadata"]["session_id"] == "s-gw"
    assert frames[-1]["is_complete"] is True
    await registry.close()


@pytest.mark.asyncio
async def test_headers_win_over_body_fields() -> None:
    """两边都给时以头为准——头是 gateway 的正式通道。"""
    registry = SessionRegistry(make_factory(tool_name=None))
    service = ChatService(registry)
    frames = decode([
        chunk
        async for chunk in service.chat_stream(
            {"query": "hi", "session_id": "from-body", "request_id": "from-body"},
            headers={"X-Session-Id": "from-header", "X-Request-Id": "from-header"},
        )
    ])
    assert frames[-1]["request_id"] == "from-header"
    assert frames[-1]["metadata"]["session_id"] == "from-header"
    await registry.close()


@pytest.mark.asyncio
async def test_body_fallback_keeps_curl_debuggable() -> None:
    """没有头时回落到请求体同名键，否则 curl 调试无从下手。"""
    registry = SessionRegistry(make_factory(tool_name=None))
    service = ChatService(registry)
    frames = await collect(
        service,
        {"request_id": "r-curl", "session_id": "s-curl", "params": {"query": "hi"}},
    )
    assert frames[-1]["request_id"] == "r-curl"
    assert frames[-1]["is_complete"] is True
    await registry.close()


def test_frame_shape_is_what_the_gateway_parser_accepts() -> None:
    """gateway 的裸帧解析器只读这四个键，缺一就炸。

    来源：其 wire_codec 的 _raw_dict_to_agent_chunk 直接索引 request_id，
    其余三个用 get。所以 request_id 必须在。
    """
    frame = project_event(envelope(OutputEvent(output_id="o", text="hi")))
    assert frame is not None
    wire = frame.to_wire(request_id="r1", channel_id="web", sequence=1)

    assert wire["request_id"]          # 解析器直接索引，不能缺
    assert "channel_id" in wire
    assert "payload" in wire
    assert isinstance(wire["is_complete"], bool)

    # 不能被误判成 E2A 响应形：那条路要求 protocol_version + 非空 response_kind。
    assert "response_kind" not in wire
    assert "protocol_version" not in wire
