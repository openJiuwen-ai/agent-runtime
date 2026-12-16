"""turn 运行时：provider 只实现三个钩子，其余在这里。

:class:`SerialTurnHarness` 吃掉的共性工作：

- 状态机与合法迁移校验
- 一个会话内的**串行轮次队列**（同一时刻只跑一轮）
- 事件信封铸造：序号、时间戳、轮次归属、因果链
- 能力门禁：未声明的动作统一抛 :class:`UnsupportedCapability`
- 待答交互台账：中止与停止时无条件取消，不留悬挂的 UI
- 检查点发布与作用域校验
- provider 崩溃兜底：异常不会让一轮永远挂住

provider 要实现的：:meth:`_open_session`、:meth:`_close_session`、:meth:`_execute_turn`。
声明了可选能力的，再按需覆盖 :meth:`_steer` / :meth:`_interrupt_turn`。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Mapping

from ..contract.card import Capability, HarnessCard, HostCapability
from ..contract.checkpoints import Checkpoint, CheckpointReason
from ..contract.errors import (
    CheckpointConflict,
    HarnessStateError,
    ProtocolError,
    UnsupportedCapability,
)
from ..contract.events import (
    EventPayload,
    HarnessEvent,
    InputEvent,
    OverflowPolicy,
    StateEvent,
    TurnEvent,
    TurnPhase,
)
from ..contract.interactions import (
    CancelReason,
    InteractionRequest,
    InteractionResponse,
    validate_response,
)
from ..contract.protocol import (
    AbortMode,
    DeliveryMode,
    EventCursor,
    HarnessContext,
    HarnessInput,
    SendReceipt,
)
from ..contract.results import TurnResult, TurnStatus, build_failed
from ..contract.results import TurnError
from ..contract.state import HarnessState, is_legal_transition
from .event_buffer import EventBuffer

__all__ = ["PendingTurn", "SerialTurnHarness"]

logger = logging.getLogger(__name__)

#: 一轮的终态阶段。读到它们就意味着这一轮的事件到此为止。
_TERMINAL_PHASES = (TurnPhase.FINISHED, TurnPhase.ABORTED, TurnPhase.FAILED)


@dataclass
class PendingTurn:
    """一个已受理、等待或正在执行的轮次。

    Attributes:
        abort_event: 中止/停止信号。多数 harness 的读循环阻塞在"等下一帧"上，只轮询
            ``abort_requested`` 的话，模型长时间不吐字时中止要等到下一帧才生效。
            读循环应当同时等这个事件和下一帧（用 :meth:`SerialTurnHarness.wait_next`）。
    """

    content: HarnessInput
    message_id: str
    turn_id: str
    accepted_mode: DeliveryMode
    started_at: float = field(default_factory=time.time)
    abort_requested: bool = False
    abort_mode: AbortMode | None = None
    stop_requested: bool = False
    abort_event: asyncio.Event = field(default_factory=asyncio.Event)


class SerialTurnHarness:
    """串行轮次 harness 基类。

    子类必须提供类属性 ``card``（:class:`HarnessCard`）并实现三个钩子。
    """

    #: 子类覆盖。
    card: HarnessCard

    def __init__(
        self,
        *,
        buffer_capacity: int = 1024,
        overflow: OverflowPolicy = OverflowPolicy.DROP_OR_COALESCE_OR_BLOCK,
    ) -> None:
        if not hasattr(self, "card"):
            raise TypeError(f"{type(self).__name__} must define a `card` class attribute")
        self._state = HarnessState.CREATED
        self._context: HarnessContext | None = None
        self._provider_session_id: str | None = None
        self._buffer = EventBuffer(capacity=buffer_capacity, overflow=overflow)
        self._sequence = 0
        self._queue: asyncio.Queue[PendingTurn] = asyncio.Queue()
        self._active: PendingTurn | None = None
        self._supervisor: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._pending_interactions: dict[str, InteractionRequest] = {}
        self._checkpoint: Checkpoint | None = None
        self._checkpoint_sequence = 0
        self._stopping = False

    # ---------- 对宿主暴露的只读属性 ----------

    @property
    def state(self) -> HarnessState:
        return self._state

    @property
    def provider_session_id(self) -> str | None:
        return self._provider_session_id

    @property
    def context(self) -> HarnessContext | None:
        """启动上下文；未启动时为 ``None``。供子类读取。"""
        return self._context

    # ---------- 生命周期 ----------

    async def start(self, context: HarnessContext) -> None:
        """启动实例。

        先做宿主能力与协议版本校验再拉起 provider——缺必需能力还硬启动的话，故障
        会推迟到第一次工具调用才暴露，那时厂商子进程已经起来了，排查成本高得多。
        """
        async with self._lock:
            if self._state is not HarnessState.CREATED:
                raise HarnessStateError(
                    f"{self.card.name}: start() requires state CREATED, got {self._state.value}"
                )
            self.card.validate_host(
                protocol_version=context.protocol_version,
                host_capabilities=context.host_capabilities,
            )
            self._validate_context(context)
            self._context = context
            try:
                self._provider_session_id = await self._open_session(context)
            except Exception:
                self._context = None
                raise
            self._transition_to(HarnessState.IDLE)
            self._supervisor = asyncio.create_task(self._run_supervisor())
        await self._emit_transition((HarnessState.CREATED, HarnessState.IDLE))
        await self._publish_checkpoint(reason=CheckpointReason.SESSION_STARTED)

    async def stop(self) -> None:
        """停止实例；幂等，且会唤醒执行中的一轮。"""
        async with self._lock:
            if self._state is HarnessState.TERMINATED:
                return
            self._stopping = True
            if self._active is not None:
                self._active.stop_requested = True
                self._active.abort_event.set()

        await self._cancel_pending_interactions(CancelReason.HARNESS_STOPPED)

        try:
            await self._close_session()
        finally:
            if self._supervisor is not None:
                self._supervisor.cancel()
                try:
                    await self._supervisor
                except asyncio.CancelledError:
                    pass
                self._supervisor = None
            async with self._lock:
                change = self._transition_to(HarnessState.TERMINATED)
            # 终态事件必须在 close 之前进缓冲，否则消费者看不到实例已终止。
            await self._emit_transition(change)
            await self._buffer.close()

    # ---------- 事件 ----------

    def events(self) -> EventCursor:
        """取得唯一的事件游标。"""
        return self._buffer.cursor()  # type: ignore[return-value]

    async def turn_events(self, turn_id: str) -> AsyncIterator[HarnessEvent]:
        """只读某一轮的事件：从它的"开始"事件起，到它的终态事件止（含）。

        "一次请求读一轮"的消费方（例如一条 SSE 流）应当用它而不是 :meth:`events`。
        上一轮没人看到底的事件（客户端中途断开）还留在缓冲里；从头读的话，上一轮的
        终态会排在这一轮事件流的最前面——这一轮会瞬间"结束"。所以这里先丢掉属于更早
        轮次的一切，直到本轮的开始事件出现。
        """
        cursor = self.events()
        try:
            started = False
            async for event in cursor:
                payload = event.payload
                if not started:
                    started = (
                        isinstance(payload, TurnEvent)
                        and payload.phase is TurnPhase.STARTED
                        and event.turn_id == turn_id
                    )
                    if not started:
                        continue
                yield event
                if isinstance(payload, TurnEvent) and payload.phase in _TERMINAL_PHASES:
                    return
        finally:
            await cursor.aclose()

    # ---------- 输入 ----------

    async def send(
        self,
        content: HarnessInput,
        *,
        mode: DeliveryMode = DeliveryMode.AUTO,
    ) -> SendReceipt:
        """投递一条输入。

        ``AUTO`` 的含义由框架定：空闲则新起一轮，忙则排到下一轮。要注入正在执行的
        那一轮必须显式用 ``STEER``，并且 harness 要声明该能力——否则调用方会以为
        插话生效了，实际排到了下一轮。
        """
        async with self._lock:
            self._require_started("send")
            message_id = uuid.uuid4().hex

            if mode is DeliveryMode.STEER:
                if not self.card.supports(Capability.STEER):
                    raise UnsupportedCapability(self.card.name, Capability.STEER.value)
                active = self._active
                if active is None:
                    raise HarnessStateError(f"{self.card.name}: no active turn to steer")
                merged = await self._steer(active, content, message_id=message_id)
                if not merged:
                    # 伪 steer（先停再发）打断了当前轮：轮内挂着的审批没人会再答，
                    # 必须随轮作废，否则宿主侧的审批卡要挂到超时才解套（与 abort 同理）。
                    await self._cancel_pending_interactions(CancelReason.TURN_ABORTED)
                receipt = SendReceipt(
                    turn_id=active.turn_id,
                    message_id=message_id,
                    accepted_mode=DeliveryMode.STEER,
                    steer_merged=merged,
                )
            else:
                # 判定依据必须含"队列里还有没被取走的轮次"。只看 _active 的话，在
                # supervisor 还没起跑的那个窗口里会把排队轮次报成 AUTO，回执就说了谎。
                queued = self._active is not None or not self._queue.empty()
                accepted = DeliveryMode.FOLLOW_UP if queued else DeliveryMode.AUTO
                turn = PendingTurn(
                    content=content,
                    message_id=message_id,
                    turn_id=uuid.uuid4().hex,
                    accepted_mode=accepted,
                )
                await self._queue.put(turn)
                receipt = SendReceipt(
                    turn_id=turn.turn_id, message_id=message_id, accepted_mode=accepted
                )

        if mode is DeliveryMode.STEER:
            # provider 已经收下了这句插话：在这一轮的事件流里记一笔，读这一轮的人才能
            # 按顺序看到"用户在这里插了一句话"。放在锁外——缓冲区背压时不连带卡住
            # 同样要拿这把锁的 abort()/stop()。
            await self.emit(
                InputEvent(
                    input_request_id=content.request_id or message_id,
                    content=content.text,
                ),
                turn_id=receipt.turn_id,
            )
        return receipt

    async def abort(self, *, mode: AbortMode = AbortMode.GRACEFUL) -> None:
        """中止当前这一轮。"""
        needed = (
            Capability.GRACEFUL_ABORT if mode is AbortMode.GRACEFUL else Capability.FORCE_ABORT
        )
        if not self.card.supports(needed):
            raise UnsupportedCapability(self.card.name, needed.value)

        async with self._lock:
            self._require_started("abort")
            active = self._active
            if active is None:
                return
            active.abort_requested = True
            active.abort_mode = mode
            active.abort_event.set()

        await self._cancel_pending_interactions(CancelReason.TURN_ABORTED)
        await self._interrupt_turn(active, mode)

    # ---------- 检查点 ----------

    async def export_checkpoint(self) -> Checkpoint | None:
        if not self.card.supports(Capability.CHECKPOINT):
            return None
        return self._checkpoint

    # ---------- 供子类调用的受保护接口 ----------

    async def emit(
        self,
        payload: EventPayload,
        *,
        turn_id: str | None = None,
        item_id: str | None = None,
        causation_ids: tuple[str, ...] = (),
    ) -> None:
        """产出一个事件；信封由框架铸造。

        provider 只管 payload，不要自己编序号或时间戳——那样多个 provider 的序号
        语义会不一致，宿主就没法用它检测丢失。
        """
        self._sequence += 1
        active = self._active
        event = HarnessEvent(
            sequence=self._sequence,
            payload=payload,
            turn_id=turn_id or (active.turn_id if active else None),
            item_id=item_id,
            correlation_id=active.message_id if active else None,
            causation_ids=causation_ids,
            provider_session_id=self._provider_session_id,
        )
        await self._buffer.put(event)

    async def request_interaction(self, request: InteractionRequest) -> InteractionResponse | None:
        """发起一次需要答复的交互；宿主没装处理器时返回 ``None``。

        返回 ``None`` 时 provider 要自己兜底（例如把工具调用变成一条给模型看的
        错误消息），**不要**当成"批准"。
        """
        context = self._context
        if context is None or context.interactions is None:
            return None
        self._pending_interactions[request.request_id] = request
        try:
            response = await context.interactions.handle(request)
            validate_response(request, response)
            return response
        finally:
            self._pending_interactions.pop(request.request_id, None)

    async def publish_checkpoint(self, data: Mapping[str, Any] | None = None, **kwargs: Any) -> None:
        """由子类在合适时机调用，发布一份检查点。``data`` 省略时用 :meth:`_checkpoint_data`。"""
        await self._publish_checkpoint(data=data, **kwargs)

    def set_provider_session_id(self, value: str | None) -> None:
        """校正 provider 侧会话标识。

        有些 harness 在启动时不报自己的会话标识——它们要收到第一条输入才开始输出，
        标识随第一帧一起来。这类情况下 :meth:`_open_session` 只能先返回一个推定值
        （例如由宿主会话确定性派生的），等真值到达后调本方法校正。

        本方法只改值。调用方应在之后调 :meth:`publish_checkpoint`，使续跑拿到的是
        真值而不是推定值。
        """
        if value == self._provider_session_id:
            return
        self._provider_session_id = value

    # ---------- 子类钩子 ----------

    def _validate_context(self, context: HarnessContext) -> None:
        """可选：子类校验自己对上下文的额外要求（例如不支持续跑就拒绝检查点）。"""

    async def _open_session(self, context: HarnessContext) -> str | None:
        """启动 provider 运行时，返回其原生会话标识。"""
        raise NotImplementedError

    async def _close_session(self) -> None:
        """释放 provider 运行时；必须能唤醒执行中的一轮。"""
        raise NotImplementedError

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        """执行一轮到终态，过程中通过 :meth:`emit` 产出观察事件。"""
        raise NotImplementedError

    async def _steer(self, turn: PendingTurn, content: HarnessInput, *, message_id: str) -> bool:
        """声明 ``STEER`` 后实现。

        返回插话是否**并入了当前轮**：并入了（如 codex 的带内 steer）返回 ``True``，
        宿主只管从当前轮的流上收回复；没并入、而是打断当前轮另起一轮处理的（伪
        steer）返回 ``False``，宿主会把这句插话按普通新消息重新提交——实现方因此
        **不要**自己把插话排进队列，否则会被落地两次。
        """
        raise UnsupportedCapability(self.card.name, Capability.STEER.value)

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        """声明中止能力后实现。"""
        raise UnsupportedCapability(self.card.name, Capability.GRACEFUL_ABORT.value)

    # ---------- 内部 ----------

    @staticmethod
    async def wait_next(
        read: "asyncio.Future[Any]",
        abort_event: asyncio.Event,
        *,
        timeout: float | None = None,
    ) -> bool:
        """等"取下一帧"完成，或中止信号先到，或超时。

        ``read`` 是一个已经在跑的取帧任务。**这里绝不取消它**——异步生成器被取消后
        就作废了，后续再也取不到帧；要提前结束等待，只能取消那个临时的信号等待任务。

        Args:
            read: 取帧任务，未完成也未取消。
            abort_event: 已经置位时立即返回（帧已到则为真，否则为假）。
            timeout: 最长等待秒数；``None`` 表示不限。

        Returns:
            ``read`` 是否已完成。为假表示中止信号先到或已超时，帧还没到。
        """
        signal = asyncio.ensure_future(abort_event.wait())
        try:
            await asyncio.wait({read, signal}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            signal.cancel()
        return read.done()

    def _require_started(self, action: str) -> None:
        if self._state in (HarnessState.CREATED, HarnessState.TERMINATED):
            raise HarnessStateError(
                f"{self.card.name}: cannot {action} in state {self._state.value}"
            )

    def _transition_to(self, new: HarnessState) -> tuple[HarnessState, HarnessState] | None:
        """校验并执行状态迁移；返回 ``(old, new)`` 供调用方产出事件，无变化返回 ``None``。

        迁移本身是同步的（持 ``_lock`` 时调用），但对应的事件要异步产出，所以拆成
        两步：这里只改状态，调用方随后 ``await self._emit_transition(...)``。
        """
        old = self._state
        if old is new:
            return None
        if not is_legal_transition(old, new):
            raise ProtocolError(
                f"{self.card.name}: illegal state transition {old.value} -> {new.value}"
            )
        self._state = new
        return old, new

    async def _emit_transition(self, change: tuple[HarnessState, HarnessState] | None) -> None:
        """产出状态迁移事件。走控制通道：必须到达，且不受背压阻塞。"""
        if change is None:
            return
        old, new = change
        self._sequence += 1
        await self._buffer.put_control(
            HarnessEvent(sequence=self._sequence, payload=StateEvent(old=old, new=new))
        )

    async def _run_supervisor(self) -> None:
        """串行取出轮次并执行。同一会话同一时刻只跑一轮。"""
        while True:
            turn = await self._queue.get()
            async with self._lock:
                if self._state is HarnessState.TERMINATED:
                    return
                self._active = turn
                change = self._transition_to(HarnessState.RUNNING)
            await self._emit_transition(change)

            await self.emit(TurnEvent(phase=TurnPhase.STARTED), turn_id=turn.turn_id)

            phase, result = await self._execute_turn_guarded(turn)

            await self.emit(TurnEvent(phase=phase, result=result), turn_id=turn.turn_id)

            async with self._lock:
                self._active = None
                change = (
                    None
                    if self._state is HarnessState.TERMINATED
                    else self._transition_to(HarnessState.IDLE)
                )
            await self._emit_transition(change)

            if self.card.supports(Capability.CHECKPOINT):
                await self._publish_checkpoint(reason=CheckpointReason.TURN_COMPLETED)

    async def _execute_turn_guarded(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        """执行一轮并兜住 provider 的异常。

        provider 抛异常不能让这一轮永远挂住——宿主会一直等终态事件。这里统一转成
        一个 FAILED 终态。
        """
        try:
            phase, result = await self._execute_turn(turn)
        except asyncio.CancelledError:
            raise
        except UnsupportedCapability:
            raise
        except Exception as exc:  # noqa: BLE001 - 边界兜底，必须收敛所有 provider 异常
            category = getattr(exc, "category", "provider_crash")
            result = build_failed(
                turn.turn_id,
                TurnError(
                    message=f"{type(exc).__name__}: {exc}",
                    category=str(category),
                    retryable=bool(getattr(exc, "retryable", False)),
                ),
                started_at=turn.started_at,
            )
            return TurnPhase.FAILED, result

        self._check_terminal(turn, phase, result)
        return phase, result

    @staticmethod
    def _check_terminal(turn: PendingTurn, phase: TurnPhase, result: TurnResult) -> None:
        """校验 provider 给的终态自洽。"""
        expected = {
            TurnPhase.FINISHED: TurnStatus.COMPLETED,
            TurnPhase.ABORTED: TurnStatus.INTERRUPTED,
            TurnPhase.FAILED: TurnStatus.FAILED,
        }
        if phase not in expected:
            raise ProtocolError(f"turn {turn.turn_id}: {phase.value} is not a terminal phase")
        if result.status is not expected[phase]:
            raise ProtocolError(
                f"turn {turn.turn_id}: phase {phase.value} requires status "
                f"{expected[phase].value}, got {result.status.value}"
            )
        if result.turn_id != turn.turn_id:
            raise ProtocolError(
                f"turn id mismatch: executing {turn.turn_id}, result says {result.turn_id}"
            )

    async def _cancel_pending_interactions(self, reason: CancelReason) -> None:
        """取消所有待答交互。中止与停止时无条件调用，否则宿主侧的审批卡会永远挂着。"""
        context = self._context
        if context is None or context.interactions is None:
            return
        pending = list(self._pending_interactions)
        self._pending_interactions.clear()
        for request_id in pending:
            try:
                await context.interactions.cancel(request_id, reason=reason)
            except Exception:  # noqa: BLE001 - 清理路径不因单个失败中断
                continue

    async def _publish_checkpoint(
        self,
        *,
        reason: CheckpointReason = CheckpointReason.TURN_COMPLETED,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        """构造并推送检查点；失败只告警不传播（尽力而为）。"""
        if not self.card.supports(Capability.CHECKPOINT):
            return
        context = self._context
        if context is None:
            return
        payload = dict(data) if data is not None else self._checkpoint_data()
        if payload is None:
            return

        self._checkpoint_sequence += 1
        checkpoint = Checkpoint(
            provider=self.card.name,
            agent_id=context.agent_id,
            host_session_id=context.host_session_id,
            checkpoint_id=uuid.uuid4().hex,
            sequence=self._checkpoint_sequence,
            data=payload,
            provider_session_id=self._provider_session_id,
        )
        checkpoint.validate_size()
        self._checkpoint = checkpoint

        if context.checkpoint_sink is None:
            return
        if HostCapability.CHECKPOINT_SINK not in context.host_capabilities:
            return
        try:
            await context.checkpoint_sink.save(checkpoint, reason=reason)
        except CheckpointConflict:
            # 冲突不致命：下一轮会带着更高的序号重试。
            return
        except Exception as exc:  # noqa: BLE001 - 检查点是附属品，不能反过来拖垮会话
            # 存储故障（库不可达、表没建、权限不足）只告警。检查点失败意味着重启后续不上，
            # 但为此让会话根本起不来，是把附属品的故障放大成了主路径故障。
            # 只记异常类名：异常文本可能带连接串。
            logger.warning(
                "%s: checkpoint save failed (reason=%s); session continues without it: %s",
                self.card.name,
                reason.value,
                exc.__class__.__name__,
            )

    def _checkpoint_data(self) -> Mapping[str, Any] | None:
        """子类覆盖：我的会话身份是什么。

        默认把 provider 会话标识存下来，这对"会话标识即全部状态"的 harness 已经够用。
        """
        if self._provider_session_id is None:
            return None
        return {"provider_session_id": self._provider_session_id}
