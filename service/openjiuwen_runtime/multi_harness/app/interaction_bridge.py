"""Per-session InteractionHandler bridging blocking harness requests to HTTP/SSE turns."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from ..contract.interactions import (
    ApprovalDecision,
    CancelReason,
    HostToolCallRequest,
    HostToolCallResponse,
    InteractionRequest,
    InteractionResponse,
    ResponseStatus,
    ToolApprovalRequest,
    ToolApprovalResponse,
    UserInputRequest,
    UserInputResponse,
)

__all__ = ["PendingInteraction", "SessionInteractionBridge", "DEFAULT_APPROVAL_TIMEOUT"]

DEFAULT_APPROVAL_TIMEOUT = 600.0


@dataclass(slots=True)
class PendingInteraction:
    """An in-flight interaction waiting for a host/UI decision."""

    request: InteractionRequest
    interrupt_id: str
    card_id: str
    future: asyncio.Future[InteractionResponse]


class SessionInteractionBridge:
    """Implements ``InteractionHandler`` for a single session.

    Decouples the blocking ``handle(request)`` call inside a harness turn from
    the HTTP/SSE request lifecycle so the service can end the current SSE
    stream with ``chat.ask_user_question`` and resume streaming on the next
    request carrying the user's decision.
    """

    def __init__(self, *, default_timeout: float = DEFAULT_APPROVAL_TIMEOUT) -> None:
        self._default_timeout = default_timeout
        self._pending: PendingInteraction | None = None
        self._prompt_queue: asyncio.Queue[PendingInteraction] = asyncio.Queue()

    @property
    def pending(self) -> PendingInteraction | None:
        return self._pending

    async def handle(self, request: InteractionRequest) -> InteractionResponse:
        if isinstance(request, UserInputRequest):
            return UserInputResponse(
                request_id=request.request_id, status=ResponseStatus.DECLINED
            )
        if isinstance(request, HostToolCallRequest):
            return HostToolCallResponse(
                request_id=request.request_id,
                status=ResponseStatus.DECLINED,
                is_error=True,
                error_message="host tool execution is not enabled",
            )
        if not isinstance(request, ToolApprovalRequest):
            raise TypeError(f"unsupported interaction request: {type(request).__name__}")

        loop = asyncio.get_running_loop()
        future: asyncio.Future[InteractionResponse] = loop.create_future()
        pending = PendingInteraction(
            request=request,
            interrupt_id=request.request_id,
            card_id=request.call_id or request.request_id,
            future=future,
        )
        self._pending = pending
        self._prompt_queue.put_nowait(pending)

        timeout = (
            max(0.0, request.deadline_at - time.time())
            if request.deadline_at is not None
            else self._default_timeout
        )
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            return ToolApprovalResponse(
                request_id=request.request_id,
                decision=ApprovalDecision.DENY,
                reason="approval timed out",
            )
        finally:
            if self._pending is pending:
                self._pending = None

    async def cancel(self, request_id: str, *, reason: CancelReason) -> None:
        pending = self._pending
        if pending is None or pending.request.request_id != request_id:
            return
        self._pending = None
        if not pending.future.done():
            pending.future.set_result(
                ToolApprovalResponse(
                    request_id=request_id,
                    decision=ApprovalDecision.ABORT,
                    reason=reason.value,
                )
            )
        # 同一枚 pending 还在候客队列里（handle 先入队再挂 future）。future 已决，
        # 留在队列里会被 next_prompt 的消费方当成新审批再挂起一次——永远等不到答复。
        drained: list[PendingInteraction] = []
        while not self._prompt_queue.empty():
            try:
                queued = self._prompt_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if queued is not pending:
                drained.append(queued)
        for item in drained:
            self._prompt_queue.put_nowait(item)

    async def next_prompt(self) -> PendingInteraction:
        return await self._prompt_queue.get()

    def resolve(
        self,
        *,
        request_id: str | None = None,
        card_id: str | None = None,
        decision: ApprovalDecision,
        reason: str | None = None,
    ) -> bool:
        pending = self._pending
        if pending is None or pending.future.done():
            return False
        if request_id and request_id not in (pending.request.request_id, pending.interrupt_id):
            return False
        if card_id and card_id != pending.card_id:
            return False
        self._pending = None
        pending.future.set_result(
            ToolApprovalResponse(
                request_id=pending.request.request_id,
                decision=decision,
                reason=reason,
            )
        )
        return True

    def abort_pending(self, reason: str) -> None:
        pending = self._pending
        self._pending = None
        if pending is not None and not pending.future.done():
            pending.future.set_result(
                ToolApprovalResponse(
                    request_id=pending.request.request_id,
                    decision=ApprovalDecision.ABORT,
                    reason=reason,
                )
            )
        while not self._prompt_queue.empty():
            try:
                queued = self._prompt_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if not queued.future.done():
                queued.future.set_result(
                    ToolApprovalResponse(
                        request_id=queued.request.request_id,
                        decision=ApprovalDecision.ABORT,
                        reason=reason,
                    )
                )
