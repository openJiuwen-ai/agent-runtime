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
from ..app.tenancy import Tenant
from ..contract import (
    Checkpoint,
    CheckpointReason,
    DiagnosticEvent,
    DiagnosticLevel,
    HarnessContext,
    HarnessEvent,
    HarnessState,
    InputEvent,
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
from ..wire import PUSH_READY, project_event, runtime_accepted_frame
from .fake_harness import FakeHarness, FakeNoSteerHarness

#: 假 harness 的默认回答（三段增量拼起来），与 fake_harness 的默认 deltas 一致。
ANSWER = "看一下差异……"

#: 这组用例里的会话都属于同一个租户。
TENANT = Tenant(key="demo-tenant", agent_id="demo")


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

def make_factory(*, harness_cls: type[FakeHarness] = FakeHarness, **harness_kwargs: Any):
    async def factory(scope: Tenant, session_id: str):
        harness = harness_cls(**harness_kwargs)
        context = HarnessContext(
            agent_id=scope.agent_id, host_session_id=session_id, host_capabilities=frozenset()
        )
        return harness, context

    return factory


@pytest.mark.asyncio
async def test_registry_reuses_a_live_session() -> None:
    registry = SessionRegistry(make_factory(tool_name=None))
    first = await registry.acquire("s-1", scope=TENANT)
    second = await registry.acquire("s-1", scope=TENANT)
    assert first is second
    assert len(registry) == 1
    await registry.close()


@pytest.mark.asyncio
async def test_the_same_session_id_under_two_scopes_is_two_sessions() -> None:
    """会话按"作用域加会话 id"认。换了租户，同一个会话 id 是另一个会话，各有各的 harness。"""
    other = Tenant(key="another-tenant", agent_id="demo:" + "another-tenant")
    registry = SessionRegistry(make_factory(tool_name=None))
    mine = await registry.acquire("s-1", scope=TENANT)
    theirs = await registry.acquire("s-1", scope=other)

    assert mine.harness is not theirs.harness
    assert len(registry) == 2
    assert registry.get("s-1", scope=TENANT) is mine
    assert registry.get("s-1", scope=other) is theirs

    await registry.release("s-1", scope=other)
    assert registry.get("s-1", scope=other) is None
    assert registry.get("s-1", scope=TENANT) is mine
    await registry.close()


@pytest.mark.asyncio
async def test_registry_isolates_sessions() -> None:
    registry = SessionRegistry(make_factory(tool_name=None))
    a = await registry.acquire("s-1", scope=TENANT)
    b = await registry.acquire("s-2", scope=TENANT)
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

    await registry.acquire("s-1", scope=TENANT)
    await registry.acquire("s-2", scope=TENANT)
    with pytest.raises(SessionCapacityError) as excinfo:
        await registry.acquire("s-3", scope=TENANT)
    assert "subprocess limit" in str(excinfo.value)

    capacity = registry.capacity()
    assert capacity["subprocesses"] == 2
    assert capacity["sessions"] == 2
    await registry.close()


@pytest.mark.asyncio
async def test_memory_budget_also_gates() -> None:
    limits = SessionLimits(max_sessions=100, max_subprocesses=100, max_rss_mb=200)
    registry = SessionRegistry(make_factory(tool_name=None), limits=limits)
    await registry.acquire("s-1", scope=TENANT)  # 120 MiB
    with pytest.raises(SessionCapacityError) as excinfo:
        await registry.acquire("s-2", scope=TENANT)  # 再 120 超过 200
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
    entry = await registry.acquire("s-1", scope=TENANT)
    entry.last_used_at -= 120  # 假装闲置了两分钟
    assert await registry.reclaim_idle() == 1
    assert len(registry) == 0
    assert entry.harness.state is HarnessState.TERMINATED
    await registry.close()


@pytest.mark.asyncio
async def test_terminated_session_is_replaced_not_reused() -> None:
    """已终止的实例是吸收态，不能复用——必须新建。"""
    registry = SessionRegistry(make_factory(tool_name=None))
    first = await registry.acquire("s-1", scope=TENANT)
    await first.harness.stop()
    second = await registry.acquire("s-1", scope=TENANT)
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
    return decode([chunk async for chunk in service.chat_stream(body, tenant=TENANT)])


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
            tenant=TENANT,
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
            tenant=TENANT,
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


# --------------------------------------------------------------------------
# 插话（"发消息，但不打断模型运行"）
#
# 这一组同样是对外契约，两头都要对上：gateway 把 ``input_mode: "steer"`` 原样放在请求
# 体里；前端只认 ``runtime.accepted{input_boundary: "stream"}`` 这一种回执，并且靠正在
# 跑的那条流里的 ``chat.input_received`` 把"消息队列"里的消息画成气泡。
# --------------------------------------------------------------------------


def test_input_event_becomes_chat_input_received() -> None:
    frame = project_event(
        envelope(InputEvent(input_request_id="req_1", content="顺便看下依赖")), session_id="s-1"
    )
    assert frame is not None and frame.event_type == "chat.input_received"
    assert not frame.is_complete  # 插话不结束这一轮
    assert frame.payload["session_id"] == "s-1"
    assert frame.payload["input_request_id"] == "req_1"
    assert frame.payload["content"] == "顺便看下依赖"
    # 前端直接拿它 new Date(...)：缺了、或者不是毫秒，这一帧就等于没发。
    assert isinstance(frame.payload["timestamp"], int)


def test_steer_receipt_is_the_frame_the_frontend_waits_for() -> None:
    frame = runtime_accepted_frame(request_id="req_1")
    assert frame.is_complete  # 插话请求的流到回执为止
    payload = frame.to_wire(request_id="req_1", channel_id="web", sequence=1)["payload"]
    assert payload["event_type"] == "runtime.accepted"
    assert payload["request_id"] == "req_1"  # gateway 不会替这一事件补 request_id
    assert payload["input_boundary"] == "stream"


async def _frames_of(
    service: ChatService, body: dict[str, Any], request_id: str
) -> list[dict[str, Any]]:
    return decode([
        chunk
        async for chunk in service.chat_stream(
            body, headers={"X-Session-Id": "s-1", "X-Request-Id": request_id}, tenant=TENANT
        )
    ])


async def _wait_until_running(registry: SessionRegistry) -> None:
    deadline = asyncio.get_running_loop().time() + 3
    while asyncio.get_running_loop().time() < deadline:
        entry = registry.get("s-1", scope=TENANT)
        if entry is not None and entry.harness.turn_started.is_set():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the first turn never started")


@pytest.mark.asyncio
async def test_steer_request_is_merged_into_the_running_turn() -> None:
    """插话请求自己只收回执；"已并入"的通知出现在正在跑的那条流里。"""
    gate = asyncio.Event()
    registry = SessionRegistry(make_factory(tool_name=None, gate=gate))
    service = ChatService(registry)

    first_task = asyncio.ensure_future(
        _frames_of(service, {"query": "原始任务"}, "req_first")
    )
    await _wait_until_running(registry)

    second = await asyncio.wait_for(
        _frames_of(service, {"query": "顺便看下依赖", "input_mode": "steer"}, "req_steer"),
        timeout=3,
    )
    assert [f["payload"]["event_type"] for f in second] == ["runtime.accepted"]
    assert second[0]["payload"]["request_id"] == "req_steer"
    assert second[0]["payload"]["input_boundary"] == "stream"
    assert second[0]["is_complete"] is True

    gate.set()
    first = await asyncio.wait_for(first_task, timeout=3)
    kinds = [f["payload"]["event_type"] for f in first]
    assert "chat.input_received" in kinds
    assert kinds.index("chat.input_received") < kinds.index("chat.final")
    notice = next(f["payload"] for f in first if f["payload"]["event_type"] == "chat.input_received")
    assert notice["session_id"] == "s-1"
    assert notice["input_request_id"] == "req_steer"
    assert notice["content"] == "顺便看下依赖"
    assert isinstance(notice["timestamp"], int)
    assert "顺便看下依赖" in first[-1]["payload"]["content"]

    # 历史里两句用户输入都在，插话那句排在助手回答之前。
    history = await service.history_data("s-1", tenant=TENANT)
    assert [m["role"] for m in history["messages"]] == ["user", "user", "assistant"]
    assert [m["content"] for m in history["messages"]][:2] == ["原始任务", "顺便看下依赖"]
    await registry.close()


@pytest.mark.asyncio
async def test_steer_request_on_an_idle_session_is_answered_as_a_new_message() -> None:
    """没有正在执行的轮次就插不进去：按普通消息照常回答，不报错（与 agentserver 一致）。"""
    registry = SessionRegistry(make_factory(tool_name=None))
    service = ChatService(registry)

    frames = await _frames_of(service, {"query": "插一句", "input_mode": "steer"}, "req_steer")

    kinds = [f["payload"]["event_type"] for f in frames]
    assert "runtime.accepted" not in kinds
    assert "chat.input_received" not in kinds
    assert kinds[-1] == "chat.final" and frames[-1]["is_complete"] is True
    await registry.close()


@pytest.mark.asyncio
async def test_pseudosteer_falls_back_on_the_parent_stream() -> None:
    """伪插话（回执 ``steer_merged=False``）：provider 打断了当前轮、没有收下这句
    插话。插话请求只回 ``runtime.accepted`` 收尾——**回落轮必须由父请求接棒**：
    父请求吞掉被打断轮的 interrupted 终态，接着把插话提交成新轮，回复从父请求
    那条流里出。线上缺陷的教训：回落轮跑在插话请求自己的流上时，前端只渲染
    父流，用户完全看不到任何输出。
    """
    gate = asyncio.Event()
    registry = SessionRegistry(make_factory(tool_name=None, gate=gate, steer_merged=False))
    service = ChatService(registry)

    first_task = asyncio.ensure_future(
        _frames_of(service, {"query": "原始任务"}, "req_first")
    )
    await _wait_until_running(registry)

    second = await asyncio.wait_for(
        _frames_of(service, {"query": "顺便看下依赖", "input_mode": "steer"}, "req_steer"),
        timeout=3,
    )
    # 与真插话同形：插话请求只等回执，正文不出在这条流上。
    assert [f["payload"]["event_type"] for f in second] == ["runtime.accepted"]
    assert second[0]["payload"]["request_id"] == "req_steer"
    assert second[0]["is_complete"] is True

    gate.set()
    first = await asyncio.wait_for(first_task, timeout=3)
    kinds = [f["payload"]["event_type"] for f in first]
    # 插话的通知出在父流；被打断轮的 interrupted 终态被吞掉，不外发。
    assert "chat.input_received" in kinds
    assert not any(f["payload"].get("interrupted") for f in first)
    # 父流以回落轮的终态收尾：is_complete 只发这一次。
    assert kinds[-1] == "chat.final" and first[-1]["is_complete"] is True
    assert first[-1]["payload"]["content"] == ANSWER
    assert {f["request_id"] for f in first} == {"req_first"}
    assert kinds.index("chat.input_received") < kinds.index("chat.final")

    # 历史按真实顺序落账：第一轮的半截回答、插话那句、回落轮的完整回答。
    history = await service.history_data("s-1", tenant=TENANT)
    assert [m["role"] for m in history["messages"]] == [
        "user", "assistant", "user", "assistant",
    ]
    assert [m["content"] for m in history["messages"]] == [
        "原始任务", "看一下", "顺便看下依赖", ANSWER,
    ]
    await registry.close()


@pytest.mark.asyncio
async def test_stop_during_a_pseudosteer_chain_kills_the_pending_followup() -> None:
    """用户按了停止：排队等接棒的插话一并作废，流的收尾帧照发。

    父请求吞掉了被打断轮的终态、正在等接棒——此时停止把队列清空，链式回落取不到
    插话，必须补一帧"已中断"收尾，不能让这条流悬着不发 is_complete。
    """
    gate = asyncio.Event()
    registry = SessionRegistry(make_factory(tool_name=None, gate=gate, steer_merged=False))
    service = ChatService(registry)

    first_task = asyncio.ensure_future(
        _frames_of(service, {"query": "原始任务"}, "req_first")
    )
    await _wait_until_running(registry)

    await asyncio.wait_for(
        _frames_of(service, {"query": "顺便看下依赖", "input_mode": "steer"}, "req_steer"),
        timeout=3,
    )
    await service.interrupt_data("s-1", tenant=TENANT)

    gate.set()
    first = await asyncio.wait_for(first_task, timeout=3)
    kinds = [f["payload"]["event_type"] for f in first]
    assert kinds[-1] == "chat.final" and first[-1]["is_complete"] is True
    assert first[-1]["payload"].get("interrupted") is True
    # 插话没有被执行：历史里只有第一轮的一问一半答。
    history = await service.history_data("s-1", tenant=TENANT)
    assert [m["role"] for m in history["messages"]] == ["user", "assistant"]
    assert [m["content"] for m in history["messages"]] == ["原始任务", "看一下"]
    await registry.close()


@pytest.mark.asyncio
async def test_steer_request_on_a_harness_without_steer_queues() -> None:
    """harness 不会插话时不能把消息弄丢：排到当前这一轮后面，照常回答。"""
    gate = asyncio.Event()
    registry = SessionRegistry(
        make_factory(harness_cls=FakeNoSteerHarness, tool_name=None, gate=gate)
    )
    service = ChatService(registry)

    first_task = asyncio.ensure_future(
        _frames_of(service, {"query": "原始任务"}, "req_first")
    )
    await _wait_until_running(registry)

    second_task = asyncio.ensure_future(
        _frames_of(service, {"query": "排在我后面", "input_mode": "steer"}, "req_steer")
    )
    gate.set()
    first, second = await asyncio.wait_for(asyncio.gather(first_task, second_task), timeout=3)

    for frames in (first, second):
        assert frames[-1]["payload"]["event_type"] == "chat.final"
        assert frames[-1]["is_complete"] is True
    # 第二条先是"已排队"，等前一轮结束才轮到它——两条流的帧各归各的请求号。
    assert second[0]["payload"]["event_type"] == "chat.processing_status"
    assert second[0]["payload"]["current_task"] == "queued"
    assert {f["request_id"] for f in first} == {"req_first"}
    assert {f["request_id"] for f in second} == {"req_steer"}
    assert "chat.input_received" not in [f["payload"]["event_type"] for f in first]
    await registry.close()
