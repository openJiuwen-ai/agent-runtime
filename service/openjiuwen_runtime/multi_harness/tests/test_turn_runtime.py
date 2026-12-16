"""P0 验收：假 harness 跑通完整链路，框架不变量成立。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from ..contract import (
    AbortMode,
    ApprovalDecision,
    Capability,
    CancelReason,
    Checkpoint,
    CheckpointReason,
    CheckpointReceipt,
    DeliveryMode,
    HarnessContext,
    HarnessInput,
    HarnessState,
    HarnessStateError,
    HostCapability,
    InputEvent,
    InteractionRequest,
    InteractionResponse,
    ItemEvent,
    OutputEvent,
    OutputOperation,
    ProtocolError,
    StateEvent,
    ToolApprovalRequest,
    ToolApprovalResponse,
    TurnEvent,
    TurnPhase,
    TurnStatus,
    UnsupportedCapability,
    UserInputRequest,
    UserInputResponse,
    validate_item_type,
)
from .fake_harness import FakeCrashingHarness, FakeHarness, FakeProvider


class RecordingHost:
    """假宿主：记录收到的交互并按预设答复。"""

    def __init__(self, decision: ApprovalDecision = ApprovalDecision.ALLOW) -> None:
        self.decision = decision
        self.requests: list[InteractionRequest] = []
        self.cancelled: list[tuple[str, CancelReason]] = []

    async def handle(self, request: InteractionRequest) -> InteractionResponse:
        self.requests.append(request)
        if isinstance(request, ToolApprovalRequest):
            return ToolApprovalResponse(
                request_id=request.request_id,
                decision=self.decision,
                reason="policy" if self.decision is ApprovalDecision.DENY else None,
            )
        if isinstance(request, UserInputRequest):
            return UserInputResponse(request_id=request.request_id, status="completed", content="y")
        raise AssertionError(f"unexpected request {type(request).__name__}")

    async def cancel(self, request_id: str, *, reason: CancelReason) -> None:
        self.cancelled.append((request_id, reason))


class RecordingSink:
    def __init__(self) -> None:
        self.saved: list[Checkpoint] = []

    async def save(
        self,
        checkpoint: Checkpoint,
        *,
        reason: CheckpointReason,
        expected_revision: str | None = None,
    ) -> CheckpointReceipt:
        self.saved.append(checkpoint)
        return CheckpointReceipt(checkpoint_id=checkpoint.checkpoint_id, sequence=checkpoint.sequence)


def make_context(**kwargs: Any) -> HarnessContext:
    defaults: dict[str, Any] = {
        "agent_id": "code-reviewer",
        "host_session_id": "s-42",
        "system_prompt": "你是代码审查专家。",
        "host_capabilities": frozenset(
            {HostCapability.TOOL_APPROVAL, HostCapability.CHECKPOINT_SINK}
        ),
    }
    defaults.update(kwargs)
    return HarnessContext(**defaults)


async def drain(harness: FakeHarness, *, until_turns: int = 1) -> list[Any]:
    """消费事件直到收到指定数量的终态轮次事件。"""
    return await drain_until(
        harness,
        predicate=lambda events: sum(
            1
            for e in events
            if isinstance(e.payload, TurnEvent)
            and e.payload.phase in (TurnPhase.FINISHED, TurnPhase.ABORTED, TurnPhase.FAILED)
        )
        >= until_turns,
    )


async def drain_until(harness: FakeHarness, *, predicate: Any, limit: int = 200) -> list[Any]:
    """消费事件直到谓词成立。"""
    events: list[Any] = []
    cursor = harness.events()
    async for event in cursor:
        events.append(event)
        if predicate(events) or len(events) >= limit:
            break
    await cursor.aclose()
    return events


async def wait_running(harness: FakeHarness, *, timeout: float = 1.0) -> None:
    """等到 supervisor 真的开始执行这一轮。

    不能靠裸 ``sleep(0)`` 或轮询 ``state``：轮次可能在被观察到之前就跑完了，
    那样 ``state`` 已经回到 IDLE，轮询会一直等到超时。用假 harness 在进入执行时
    置位的事件，这是确定的。
    """
    await asyncio.wait_for(harness.turn_started.wait(), timeout)


@pytest.mark.asyncio
async def test_full_turn_with_approval_roundtrip() -> None:
    """端到端：开会话 → 流式输出 → 审批往返 → 终态 → 检查点。"""
    host = RecordingHost(decision=ApprovalDecision.ALLOW)
    sink = RecordingSink()
    harness = FakeHarness()
    context = make_context(interactions=host, checkpoint_sink=sink)

    await harness.start(context)
    assert harness.state is HarnessState.IDLE
    assert harness.provider_session_id is not None
    assert harness.open_calls == 1

    receipt = await harness.send(HarnessInput(text="看看 feature 分支改了什么"))
    events = await drain(harness)

    # 审批确实走了交互通道，而不是事件流。
    assert len(host.requests) == 1
    assert isinstance(host.requests[0], ToolApprovalRequest)
    assert host.requests[0].tool_name == "run_command"

    outputs = [e for e in events if isinstance(e.payload, OutputEvent)]
    assert any(o.payload.operation is OutputOperation.DELTA for o in outputs)
    assert any(o.payload.operation is OutputOperation.FINAL for o in outputs)

    items = [e for e in events if isinstance(e.payload, ItemEvent)]
    assert len(items) == 2  # 工具开始 + 结束

    terminal = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result]
    assert len(terminal) == 1
    result = terminal[0].payload.result
    assert result.status is TurnStatus.COMPLETED
    assert result.turn_id == receipt.turn_id

    # 事件信封：序号单调，轮次归属正确。
    sequences = [e.sequence for e in events]
    assert sequences == sorted(sequences)
    assert len(set(sequences)) == len(sequences)

    await harness.stop()
    assert harness.state is HarnessState.TERMINATED
    assert harness.close_calls == 1
    # 开会话时一份，轮次结束一份。
    assert len(sink.saved) >= 2
    assert sink.saved[-1].provider == "fake"
    assert sink.saved[-1].host_session_id == "s-42"


@pytest.mark.asyncio
async def test_denied_approval_is_not_treated_as_allow() -> None:
    """拒绝必须真的拒绝，并且这一轮仍然正常结束。"""
    host = RecordingHost(decision=ApprovalDecision.DENY)
    harness = FakeHarness()
    await harness.start(make_context(interactions=host))
    await harness.send(HarnessInput(text="跑一下"))
    events = await drain(harness)

    items = [e for e in events if isinstance(e.payload, ItemEvent)]
    assert items == []  # 工具没执行

    result = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0].payload.result
    assert result.status is TurnStatus.COMPLETED
    assert "被拒绝" in result.messages[0].blocks[0].content
    await harness.stop()


@pytest.mark.asyncio
async def test_missing_interaction_handler_is_not_an_implicit_allow() -> None:
    """宿主没装审批处理器时，不能默认放行——这正是治理旁路的根因。"""
    harness = FakeHarness()
    await harness.start(make_context(host_capabilities=frozenset()))
    await harness.send(HarnessInput(text="跑一下"))
    events = await drain(harness)

    assert [e for e in events if isinstance(e.payload, ItemEvent)] == []
    result = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0].payload.result
    assert "未提供审批通道" in result.messages[0].blocks[0].content
    await harness.stop()


@pytest.mark.asyncio
async def test_provider_crash_yields_terminal_event() -> None:
    """provider 抛异常不能让一轮永远挂住。"""
    harness = FakeCrashingHarness()
    await harness.start(make_context(host_capabilities=frozenset()))
    await harness.send(HarnessInput(text="boom"))
    events = await drain(harness)

    terminal = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0]
    assert terminal.payload.phase is TurnPhase.FAILED
    assert terminal.payload.result.status is TurnStatus.FAILED
    assert "vendor process died" in terminal.payload.result.error.message
    await harness.stop()


@pytest.mark.asyncio
async def test_capability_gating() -> None:
    """未声明的能力必须硬失败，不能静默降级——降级是宿主的决定。"""
    harness = FakeCrashingHarness()  # 只声明了 GRACEFUL_ABORT
    await harness.start(make_context(host_capabilities=frozenset()))

    with pytest.raises(UnsupportedCapability) as excinfo:
        await harness.send(HarnessInput(text="插一句"), mode=DeliveryMode.STEER)
    assert excinfo.value.capability == Capability.STEER.value

    with pytest.raises(UnsupportedCapability):
        await harness.abort(mode=AbortMode.FORCE)

    await harness.stop()


@pytest.mark.asyncio
async def test_steer_merges_into_active_turn() -> None:
    """声明了 STEER 的，插话要并进当前这一轮。"""
    host = RecordingHost()
    gate = asyncio.Event()
    harness = FakeHarness(tool_name=None, deltas=("a", "b", "c"), gate=gate)
    await harness.start(make_context(interactions=host))

    first = await harness.send(HarnessInput(text="原始任务"))
    await wait_running(harness)

    steer = await harness.send(
        HarnessInput(text="顺便看下依赖", request_id="req-9"), mode=DeliveryMode.STEER
    )
    assert steer.turn_id == first.turn_id
    assert steer.accepted_mode is DeliveryMode.STEER
    assert steer.steer_merged is True

    gate.set()
    events = await drain(harness)
    result = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0].payload.result
    assert "顺便看下依赖" in result.messages[0].blocks[0].content
    # 插话在这一轮的事件流里留了痕：读这一轮的人据此知道"用户在这里插了一句话"。
    merged = [e for e in events if isinstance(e.payload, InputEvent)]
    assert [(e.turn_id, e.payload.input_request_id, e.payload.content) for e in merged] == [
        (first.turn_id, "req-9", "顺便看下依赖")
    ]
    await harness.stop()


@pytest.mark.asyncio
async def test_abort_interrupts_active_turn() -> None:
    """中止要产出 INTERRUPTED 终态，并带上已经生成的部分内容。"""
    gate = asyncio.Event()
    harness = FakeHarness(tool_name=None, deltas=("甲", "乙", "丙"), gate=gate)
    await harness.start(make_context(host_capabilities=frozenset()))

    await harness.send(HarnessInput(text="跑一个长任务"))
    await wait_running(harness)

    await harness.abort(mode=AbortMode.GRACEFUL)
    gate.set()

    events = await drain(harness)
    terminal = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0]
    assert terminal.payload.phase is TurnPhase.ABORTED
    result = terminal.payload.result
    assert result.status is TurnStatus.INTERRUPTED
    assert result.termination is not None
    assert result.messages[0].blocks[0].content == "甲"
    await harness.stop()


@pytest.mark.asyncio
async def test_turns_run_serially() -> None:
    """同一会话同一时刻只跑一轮；第二条输入排队。"""
    host = RecordingHost()
    harness = FakeHarness(tool_name=None)
    await harness.start(make_context(interactions=host))

    first = await harness.send(HarnessInput(text="一"))
    second = await harness.send(HarnessInput(text="二"))
    assert first.turn_id != second.turn_id
    assert second.accepted_mode is DeliveryMode.FOLLOW_UP

    events = await drain(harness, until_turns=2)
    # turn_id 在信封上，不在 payload 里：payload 只承载"发生了什么"。
    starts = [
        e.turn_id
        for e in events
        if isinstance(e.payload, TurnEvent) and e.payload.phase is TurnPhase.STARTED
    ]
    assert starts == [first.turn_id, second.turn_id]
    await harness.stop()


@pytest.mark.asyncio
async def test_stop_cancels_pending_interactions() -> None:
    """停止时必须取消待答交互，否则宿主侧的审批卡永远挂着。"""

    class SlowHost(RecordingHost):
        async def handle(self, request: InteractionRequest) -> InteractionResponse:
            self.requests.append(request)
            await asyncio.sleep(10)
            raise AssertionError("should have been cancelled")

    host = SlowHost()
    harness = FakeHarness()
    await harness.start(make_context(interactions=host))
    await harness.send(HarnessInput(text="跑一下"))

    for _ in range(50):
        await asyncio.sleep(0)
        if host.requests:
            break
    assert host.requests, "审批请求应当已经发出"

    await harness.stop()
    assert host.cancelled
    assert host.cancelled[0][1] is CancelReason.HARNESS_STOPPED


@pytest.mark.asyncio
async def test_single_consumer_cursor() -> None:
    """事件流是单消费者；第二个游标必须报错而不是悄悄分流。"""
    harness = FakeHarness()
    await harness.start(make_context(host_capabilities=frozenset()))
    cursor = harness.events()
    with pytest.raises(HarnessStateError):
        harness.events()
    await cursor.aclose()
    harness.events()  # 释放后可以再取
    await harness.stop()


@pytest.mark.asyncio
async def test_state_machine_emits_transitions() -> None:
    harness = FakeHarness(tool_name=None)
    await harness.start(make_context(host_capabilities=frozenset()))
    await harness.send(HarnessInput(text="x"))

    def saw_back_to_idle(events: list[Any]) -> bool:
        return any(
            isinstance(e.payload, StateEvent)
            and e.payload.old is HarnessState.RUNNING
            and e.payload.new is HarnessState.IDLE
            for e in events
        )

    events = await drain_until(harness, predicate=saw_back_to_idle)

    transitions = [(e.payload.old, e.payload.new) for e in events if isinstance(e.payload, StateEvent)]
    assert (HarnessState.CREATED, HarnessState.IDLE) in transitions
    assert (HarnessState.IDLE, HarnessState.RUNNING) in transitions
    assert (HarnessState.RUNNING, HarnessState.IDLE) in transitions
    await harness.stop()


@pytest.mark.asyncio
async def test_resume_from_checkpoint() -> None:
    """检查点能把 provider 会话标识带回来。"""
    sink = RecordingSink()
    first = FakeHarness(tool_name=None)
    await first.start(make_context(checkpoint_sink=sink, host_capabilities=frozenset({HostCapability.CHECKPOINT_SINK})))
    original = first.provider_session_id
    await first.stop()

    saved = sink.saved[-1]
    second = FakeHarness(tool_name=None)
    await second.start(
        make_context(
            checkpoint=saved,
            host_capabilities=frozenset({HostCapability.CHECKPOINT_SINK}),
        )
    )
    assert second.provider_session_id == original
    await second.stop()


def test_item_type_is_closed_with_escape_hatch() -> None:
    """闭枚举 + 带前缀扩展孔：既能穷尽处理，又不挡 provider 的特有概念。"""
    assert validate_item_type("tool") == "tool"
    assert validate_item_type("provider:dsh_step") == "provider:dsh_step"
    with pytest.raises(ProtocolError):
        validate_item_type("step_whatever")
    with pytest.raises(ProtocolError):
        validate_item_type("provider:")


def test_provider_translates_abstract_model_choice() -> None:
    """宿主给抽象选择，provider 翻成自家私有字段——宿主不知道字段名。"""
    from ..contract import ModelChoice

    config = FakeProvider().model_config(ModelChoice(model="m-1", api_base="https://gw/v1"))
    assert config == {"fake_model": "m-1", "fake_endpoint": "https://gw/v1"}
