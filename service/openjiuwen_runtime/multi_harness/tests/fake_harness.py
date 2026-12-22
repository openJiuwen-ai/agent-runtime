"""假 harness：P0 的验证目标。

**刻意长得像一个三方 CLI harness**，而不是像任何一家原生内核：有自己的会话标识、
自己的事件格式、自己的"工具调用要审批"的行为。这样契约被迫保持中立——如果拿原生
内核来验证，契约会不自觉地长成它的形状。

它能跑完整的一条链路：开会话 → 流式输出 → 工具调用触发审批往返 → 终态结果 →
检查点。没有任何厂商依赖，纯内存。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Mapping

from ..contract.card import (
    Capability,
    HarnessCard,
    HostCapability,
    ResourceProfile,
)
from ..contract.events import (
    DiagnosticEvent,
    DiagnosticLevel,
    ItemEvent,
    ItemPhase,
    ItemType,
    OutputChannel,
    OutputEvent,
    OutputOperation,
    TurnPhase,
    UsageEvent,
)
from ..contract.interactions import (
    ApprovalDecision,
    ToolApprovalRequest,
    ToolApprovalResponse,
)
from ..contract.protocol import (
    AbortMode,
    HarnessContext,
    HarnessInput,
    ModelChoice,
)
from ..contract.results import (
    ContentBlock,
    MessageRole,
    TerminationKind,
    TurnMessage,
    TurnResult,
    TurnTermination,
    TurnUsage,
    build_completed,
    build_interrupted,
)
from ..kit.turn_runtime import PendingTurn, SerialTurnHarness

__all__ = ["FakeHarness", "FakeProvider", "FakeCrashingHarness", "FakeNoSteerHarness"]


class FakeHarness(SerialTurnHarness):
    """内存版假 harness。

    行为可配：

    - ``tool_name`` 非空时，每轮会请求一次工具审批；被拒则在回答里说明。
    - ``deltas`` 控制流式输出的分片。
    """

    card = HarnessCard(
        name="fake",
        implementation_version="0.1.0",
        capabilities=frozenset(
            {
                Capability.STEER,
                Capability.GRACEFUL_ABORT,
                Capability.PERSISTENT_SESSION,
                Capability.CHECKPOINT,
                Capability.MCP_TOOLS,
                Capability.ENDPOINT_MODELS,
            }
        ),
        optional_host_capabilities=frozenset(
            {
                HostCapability.TOOL_APPROVAL,
                HostCapability.CHECKPOINT_SINK,
                HostCapability.MCP_SERVERS,
            }
        ),
        # 假装自己是外挂 CLI 型：一个会话拖一个子进程。会话层的资源闸门要据此算上限。
        resource_profile=ResourceProfile(subprocesses=1, rss_mb=120),
    )

    def __init__(
        self,
        *,
        tool_name: str | None = "run_command",
        deltas: tuple[str, ...] = ("看一下", "差异", "……"),
        gate: asyncio.Event | None = None,
        steer_merged: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._tool_name = tool_name
        self._deltas = deltas
        #: True：真插话语义（记下来并进当前轮的回答）；False：伪插话语义（打断
        #: 当前轮、不收下插话，宿主按回执 steer_merged=False 重新提交）。
        self._steer_merged = steer_merged
        self._steered: list[str] = []
        self._closed = asyncio.Event()
        self.open_calls = 0
        self.close_calls = 0
        #: 轮次一旦开始执行就被置位，测试据此避开"轮次跑得比观察快"的竞态。
        self.turn_started = asyncio.Event()
        #: 非空时，每轮会在第一个增量之后停下来等它，给测试一个确定的执行窗口。
        self.gate = gate

    # ---------- 三个必须实现的钩子 ----------

    async def _open_session(self, context: HarnessContext) -> str | None:
        self.open_calls += 1
        # 真实 harness 这里会装技能、加载 SDK、按续跑策略算会话标识、连上进程。
        if context.checkpoint is not None:
            resumed = context.checkpoint.data.get("provider_session_id")
            if isinstance(resumed, str) and resumed:
                return resumed
        return f"fake-{uuid.uuid4().hex[:8]}"

    async def _close_session(self) -> None:
        self.close_calls += 1
        self._closed.set()

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        self.turn_started.set()
        output_id = f"{turn.turn_id}:0"
        text_parts: list[str] = []

        for index, delta in enumerate(self._deltas):
            if turn.abort_requested or turn.stop_requested:
                return self._aborted(turn, "".join(text_parts))
            text_parts.append(delta)
            await self.emit(
                OutputEvent(
                    output_id=output_id,
                    text=delta,
                    channel=OutputChannel.ANSWER,
                    operation=OutputOperation.DELTA,
                )
            )
            if index == 0 and self.gate is not None:
                # 读循环该怎么等的示范：既等"放行"，也等中止信号，先到者为准。只等放行
                # 的话，卡住的这一轮要等到放行之后才发现该停了。
                released = asyncio.ensure_future(self.gate.wait())
                try:
                    if not await self.wait_next(released, turn.abort_event):
                        return self._aborted(turn, "".join(text_parts))
                finally:
                    if not released.done():
                        released.cancel()

        if self._tool_name:
            allowed, note = await self._ask_approval(turn)
            if note:
                text_parts.append(note)

            if allowed:
                item_id = f"{turn.turn_id}:tool:0"
                await self.emit(
                    ItemEvent(
                        item_id=item_id,
                        item_type=ItemType.TOOL.value,
                        phase=ItemPhase.STARTED,
                        data={"name": self._tool_name},
                    ),
                    item_id=item_id,
                )
                await self.emit(
                    ItemEvent(
                        item_id=item_id,
                        item_type=ItemType.TOOL.value,
                        phase=ItemPhase.COMPLETED,
                        data={"name": self._tool_name, "result": "ok"},
                    ),
                    item_id=item_id,
                )

        if self._steered:
            # 插话进来的内容并进这一轮——真实 harness 常常也是这个语义。
            text_parts.append(f"（另外注意：{'；'.join(self._steered)}）")
            self._steered.clear()

        final_text = "".join(text_parts)
        # 收尾发一个快照：这是最容易让宿主重复显示的地方，去重由框架负责。
        await self.emit(
            OutputEvent(
                output_id=output_id,
                text=final_text,
                channel=OutputChannel.ANSWER,
                operation=OutputOperation.FINAL,
            )
        )
        usage = TurnUsage(input_tokens=12, output_tokens=len(final_text), total_tokens=12 + len(final_text))
        await self.emit(UsageEvent(usage=usage))

        result = build_completed(
            turn.turn_id,
            messages=(
                TurnMessage(
                    role=MessageRole.ASSISTANT,
                    blocks=(ContentBlock(kind="text", content=final_text),),
                    message_id=turn.message_id,
                ),
            ),
            usage=usage,
            started_at=turn.started_at,
        )
        return TurnPhase.FINISHED, result

    # ---------- 可选能力 ----------

    async def _steer(self, turn: PendingTurn, content: HarnessInput, *, message_id: str) -> bool:
        if self._steer_merged:
            # 真插话语义：记下来，当前轮的终态回答会带上它。
            self._steered.append(content.text)
            return True
        # 伪插话语义（模拟 claudecode）：打断当前轮、不收下插话——宿主按回执
        # steer_merged=False 把这句话按普通新消息重新提交。轮次循环在增量之间
        # 检查 abort 标志，置位即可停在半截输出上。
        turn.abort_requested = True
        turn.abort_event.set()
        return False

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        await self.emit(
            DiagnosticEvent(level=DiagnosticLevel.INFO, message=f"abort requested ({mode.value})")
        )

    # ---------- 内部 ----------

    async def _ask_approval(self, turn: PendingTurn) -> tuple[bool, str]:
        request = ToolApprovalRequest(
            request_id=uuid.uuid4().hex,
            turn_id=turn.turn_id,
            tool_name=self._tool_name or "",
            arguments={"command": "git diff main...HEAD"},
            call_id=f"{turn.turn_id}:call:0",
            title="执行命令",
        )
        response = await self.request_interaction(request)
        if response is None:
            # 宿主没装审批处理器：不能当成批准。
            return False, "（宿主未提供审批通道，跳过工具调用）"
        assert isinstance(response, ToolApprovalResponse)
        if response.decision in (ApprovalDecision.ALLOW, ApprovalDecision.ALLOW_FOR_SESSION):
            return True, ""
        return False, f"（工具调用被拒绝：{response.reason or response.decision.value}）"

    def _aborted(self, turn: PendingTurn, partial: str) -> tuple[TurnPhase, TurnResult]:
        kind = TerminationKind.HARNESS_STOP if turn.stop_requested else TerminationKind.USER_ABORT
        result = build_interrupted(
            turn.turn_id,
            TurnTermination(kind=kind),
            messages=(
                TurnMessage(
                    role=MessageRole.ASSISTANT,
                    blocks=(ContentBlock(kind="text", content=partial),),
                ),
            ),
            started_at=turn.started_at,
        )
        return TurnPhase.ABORTED, result


class FakeCrashingHarness(FakeHarness):
    """执行中抛异常，用于验证框架的崩溃兜底：一轮不会永远挂住。"""

    card = HarnessCard(
        name="fake-crash",
        implementation_version="0.1.0",
        capabilities=frozenset({Capability.GRACEFUL_ABORT}),
    )

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        raise RuntimeError("vendor process died")


class FakeNoSteerHarness(FakeHarness):
    """与 :class:`FakeHarness` 行为完全相同，只是不声明 STEER。

    用来验证"调用方想插话、harness 却不会"时的降级：消息不能丢，要排到下一轮。
    """

    card = HarnessCard(
        name="fake-no-steer",
        implementation_version="0.1.0",
        capabilities=frozenset(
            capability
            for capability in FakeHarness.card.capabilities
            if capability is not Capability.STEER
        ),
        optional_host_capabilities=FakeHarness.card.optional_host_capabilities,
        resource_profile=FakeHarness.card.resource_profile,
    )


class FakeProvider:
    """工厂，演示 provider SPI。

    Args:
        harness_cls: 要建的 harness 类。
        gate: 每个实例都带一个"放行"信号，第一段输出之后停下来等它。测试用它把一轮
            卡在执行中。
        defaults: 建实例时的默认参数；``create`` 收到的配置可以覆盖它们。
    """

    def __init__(
        self, *, harness_cls: type[FakeHarness] = FakeHarness, gate: bool = False, **defaults: Any
    ) -> None:
        self._harness_cls = harness_cls
        self._defaults = defaults
        self._gate = gate
        #: 最近一次建出来的放行信号，测试用它放行一轮。
        self.last_gate: asyncio.Event | None = None

    @property
    def card(self) -> HarnessCard:
        cls = self._harness_cls
        # harness_cls may be a factory lambda (no .card attr); fall back to FakeHarness.card.
        return getattr(cls, "card", None) or FakeHarness.card

    def create(self, config: Mapping[str, Any]) -> FakeHarness:
        kwargs: dict[str, Any] = {**self._defaults, **dict(config)}
        if self._gate:
            self.last_gate = asyncio.Event()
            kwargs["gate"] = self.last_gate
        return self._harness_cls(**kwargs)

    def model_config(self, choice: ModelChoice) -> Mapping[str, Any]:
        # 宿主给的是抽象选择，这里翻成"自家"的私有字段名。
        out: dict[str, Any] = {}
        if choice.model:
            out["fake_model"] = choice.model
        if choice.api_base:
            out["fake_endpoint"] = choice.api_base
        return out
