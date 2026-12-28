"""Long-lived DSH ACP adapter; cancellation preserves the runtime and session."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

from ...contract.card import Capability, HarnessCard, HostCapability, ResourceProfile
from ...contract.errors import HarnessStateError, ProtocolError, ProviderError
from ...contract.events import TurnPhase
from ...contract.interactions import ApprovalDecision, ToolApprovalRequest
from ...contract.protocol import AbortMode, HarnessContext, ResumePolicy
from ...contract.results import TerminationKind, TurnResult
from ...kit.accumulator import TurnAccumulator
from ...kit.task_dirs import allocate_task_dirs
from ...kit.turn_runtime import PendingTurn, SerialTurnHarness
from .acp import AcpClient, AcpError
from .acp_mapping import apply_update
from .live_stream import LiveTextProjection
from .options import DshConfig, build_env

_DSH_HOME_DIRNAME = '.dsh-home'
_DSH_HOME_PREFIX = 'dsh-acp-'

CARD = HarnessCard(
    name='dsh', implementation_version='0.3.0',
    capabilities=frozenset({Capability.PERSISTENT_SESSION, Capability.CHECKPOINT,
        Capability.GRACEFUL_ABORT, Capability.STEER, Capability.ENDPOINT_MODELS,
        Capability.MODEL_SELECTION}),
    optional_host_capabilities=frozenset({HostCapability.CHECKPOINT_SINK,
                                         HostCapability.TOOL_APPROVAL}),
    resource_profile=ResourceProfile(subprocesses=1, rss_mb=300),
    accepted_manifest_sections=frozenset({'prompt', 'skills', 'model'}),
    tenant_dir_prefix='dsh_',
)


class DshHarness(SerialTurnHarness):
    card = CARD

    def __init__(self, config: DshConfig | None = None, **kwargs: Any):
        super().__init__(**kwargs)
        self._config = config or DshConfig()
        self._client: AcpClient | None = None
        self._session_id: str | None = None
        self._home: str | None = None
        self._patch: str | None = None
        self._temporary_home: tempfile.TemporaryDirectory | None = None
        self._turn: PendingTurn | None = None
        self._acc: TurnAccumulator | None = None
        self._prompt: asyncio.Task[Any] | None = None
        self._cancel_sent = False
        self._prompt_sent = asyncio.Event()
        self._unsettled = False
        self._tools: dict[str, Mapping[str, Any]] = {}

    def _validate_context(self, context: HarnessContext) -> None:
        if context.resume_policy is ResumePolicy.REQUIRE_RESUME and not self._resume_target(context):
            raise ProtocolError('dsh: REQUIRE_RESUME needs an in-scope session checkpoint')

    def _resume_target(self, context: HarnessContext) -> str | None:
        checkpoint = context.checkpoint
        if context.resume_policy is ResumePolicy.NEW or checkpoint is None:
            return None
        if not checkpoint.in_scope_of(agent_id=context.agent_id,
                host_session_id=context.host_session_id, provider=self.card.name):
            return None
        return checkpoint.data.get('session_id') or None

    def _create_dsh_home(self, context: HarnessContext) -> str:
        if context.cwd:
            self._home = os.path.join(context.cwd, _DSH_HOME_DIRNAME)
            os.makedirs(self._home, exist_ok=True)
        else:
            self._temporary_home = tempfile.TemporaryDirectory(prefix=_DSH_HOME_PREFIX)
            self._home = self._temporary_home.name
        return self._home

    async def _open_session(self, context: HarnessContext) -> str:
        from deepseek_harness_runtime import resolve_bundled_launch_args

        self._create_dsh_home(context)
        dirs = allocate_task_dirs(context.cwd, context.host_session_id)
        cwd = dirs.work_dir if dirs else (context.cwd or self._home)
        roots = list(self._config.add_dirs)
        if dirs:
            roots.append(dirs.outputs_dir)
        patch: list[dict[str, Any]] = [
            {'insert': [{'id': 'multi-harness-live-stream',
                         'name': str(Path(__file__).with_name('live_stream.cjs'))}]},
            {'id': 'acp', 'config': {'provider': 'deepseek-official',
                                    'model': self._config.model or 'deepseek-flash'}},
            {'id': 'sandbox-policy', 'config': {
                'mode': self._config.permission_mode, 'workspaceRoot': cwd,
                'additionalWritableRoots': roots}},
        ]
        if self._config.max_tokens is not None:
            patch.append({'id': 'llm-deepseek', 'config': {
                'maxTokens': self._config.max_tokens}})
        instructions = context.system_prompt or ''
        if dirs:
            instructions += '\nUse work for intermediate files and ../outputs for deliverables.'
        if instructions:
            patch.append({'id': 'system-prompt', 'config': {'personaPrefix': instructions}})
        # Each runtime has its own overlay, avoiding cross-session patch races.
        fd, self._patch = tempfile.mkstemp(prefix='dsh-acp-', suffix='.yml')
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(patch, out, ensure_ascii=False)
        env = build_env(self._config, context.env, dsh_home=self._home)
        env['HOME'] = self._home
        env['DSH_PERMISSION_MODE'] = self._config.permission_mode
        client = self._client = AcpClient()
        try:
            await client.start([*resolve_bundled_launch_args(), '--profile', 'acp',
                                '--patch', self._patch], cwd=cwd, env=env,
                               on_request=self._handle_request)
            await client.request('initialize', {'protocolVersion': 1,
                'clientCapabilities': {}, 'clientInfo': {
                    'name': 'multi-harness', 'version': CARD.implementation_version}},
                timeout=self._config.initialize_timeout_seconds)
            resume = self._resume_target(context)
            params = {'cwd': cwd, 'mcpServers': []}
            if resume:
                result = await client.request('session/resume',
                    {**params, 'sessionId': resume})
                self._session_id = result.get('sessionId', resume)
            else:
                result = await client.request('session/new', params)
                self._session_id = result['sessionId']
            self.set_provider_session_id(self._session_id)
            return self._session_id
        except BaseException as original:
            try:
                await self._close_session()
            except BaseException as cleanup_error:
                original.add_note(f'DSH cleanup failed: {type(cleanup_error).__name__}')
            raise

    async def _close_session(self) -> None:
        client = self._client
        try:
            if client is not None:
                try:
                    if self._session_id is not None and client.failure is None:
                        await client.cancel(self._session_id)
                finally:
                    # Even a broken cancel pipe must reach EOF shutdown.
                    await client.close(timeout=self._config.shutdown_timeout_seconds)
        finally:
            proc = client.proc if client is not None else None
            # A timed-out process may still use HOME. Keep it and the client for
            # a later close attempt; never kill it or remove its live files.
            if proc is None or proc.returncode is not None:
                self._client = None
                self._cleanup_local_resources()

    def _cleanup_local_resources(self) -> None:
        if self._patch:
            Path(self._patch).unlink(missing_ok=True)
            self._patch = None
        if self._temporary_home is not None:
            self._temporary_home.cleanup()
            self._temporary_home = None

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        client = self._client
        if client is None or self._session_id is None:
            raise ProviderError('dsh: ACP session unavailable', category='provider_crash')
        if self._unsettled:
            self._recover_settled_prompt()
        while not client.notifications.empty():
            client.notifications.get_nowait()
        acc = self._acc = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
        self._turn = turn
        self._cancel_sent = False
        self._tools = {}
        live_text = LiveTextProjection()
        self._prompt_sent = asyncio.Event()
        prompt = self._prompt = asyncio.create_task(client.request('session/prompt', {
            'sessionId': self._session_id,
            'prompt': [{'type': 'text', 'text': turn.content.text or ''}]},
            timeout=None, sent=self._prompt_sent))
        read: asyncio.Task[Any] | None = None
        signal = asyncio.create_task(turn.abort_event.wait())
        deadline: float | None = None
        try:
            while True:
                if turn.abort_requested or turn.stop_requested:
                    await self._interrupt_turn(turn, AbortMode.GRACEFUL)
                    if deadline is None:
                        deadline = asyncio.get_running_loop().time() + self._config.cancel_timeout_seconds
                if prompt.done() and read is None and client.notifications.empty():
                    result = prompt.result()
                    break
                if read is None:
                    read = asyncio.create_task(client.notifications.get())
                waiters = {read}
                if not prompt.done():
                    waiters.add(prompt)
                if deadline is None:
                    waiters.add(signal)
                timeout = None if deadline is None else max(0, deadline - asyncio.get_running_loop().time())
                done, _ = await asyncio.wait(waiters, timeout=timeout,
                                            return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    self._unsettled = True
                    raise ProviderError('dsh: cancellation timed out; session blocked',
                                        category='timeout')
                if read in done:
                    frame = read.result()
                    read = None
                    params = frame.get('params') or {}
                    if params.get('sessionId') != self._session_id:
                        continue
                    if turn.abort_requested or turn.stop_requested:
                        continue
                    method = frame.get('method')
                    if method in ('session/update', 'multi_harness/assistant_stream'):
                        if method == 'multi_harness/assistant_stream':
                            update = live_text.live(params.get('frame') or {})
                        else:
                            update = live_text.committed(params.get('update') or {})
                        if update is None:
                            continue
                        if update.get('sessionUpdate') == 'tool_call':
                            self._tools[str(update.get('toolCallId'))] = update
                        if not (turn.abort_requested or turn.stop_requested):
                            for event in apply_update(update, acc):
                                if turn.abort_requested or turn.stop_requested:
                                    break
                                await self.emit(event, turn_id=turn.turn_id)
                elif prompt in done and client.notifications.empty():
                    read.cancel()
                    await asyncio.gather(read, return_exceptions=True)
                    read = None
            for call_id in acc.open_tools():
                closed = acc.tool_completed(call_id=call_id, is_error=True)
                if closed is not None:
                    await self.emit(closed, turn_id=turn.turn_id)
            if turn.abort_requested or turn.stop_requested or result.get('stopReason') == 'cancelled':
                kind = TerminationKind.HARNESS_STOP if turn.stop_requested else TerminationKind.USER_ABORT
                return TurnPhase.ABORTED, acc.build_interrupted(kind=kind)
            return TurnPhase.FINISHED, acc.build_completed()
        except Exception:
            # Projection failures must not leave an invisible generation running.
            if not prompt.done():
                await self._interrupt_turn(turn, AbortMode.GRACEFUL)
                try:
                    await asyncio.wait_for(asyncio.shield(prompt),
                                           self._config.cancel_timeout_seconds)
                except Exception:
                    self._unsettled = True
            raise
        finally:
            signal.cancel()
            if read is not None:
                read.cancel()
            await asyncio.gather(signal, *([read] if read is not None else []), return_exceptions=True)
            if not prompt.done():
                self._unsettled = True
                # Keep tracking the outstanding request; never reuse an active session.
                prompt.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
            self._acc = None
            self._turn = None

    def _recover_settled_prompt(self) -> None:
        """Only reuse the session after an ordered ACP terminal response."""
        prompt, client = self._prompt, self._client
        if (client is None or client.failure is not None or prompt is None
                or not prompt.done() or prompt.cancelled()):
            raise ProviderError('dsh: previous cancellation has not settled', category='provider_crash')
        try:
            result = prompt.result()
        except Exception as exc:
            raise ProviderError('dsh: previous prompt failed; recreate the session',
                                category='provider_crash') from exc
        if not isinstance(result, dict) or not result.get('stopReason'):
            raise ProviderError('dsh: previous prompt has no terminal response', category='provider_crash')
        # ACP output and responses share one ordered reader. Old notifications
        # are drained by _execute_turn before the next prompt is sent.
        self._unsettled = False

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        if turn is not self._turn or self._cancel_sent:
            return
        if self._client is not None and self._session_id is not None:
            self._cancel_sent = True
            try:
                await self._prompt_sent.wait()
                await self._client.cancel(self._session_id)
            except BaseException:
                self._cancel_sent = False
                raise

    async def _steer(self, turn: PendingTurn, content: Any, *, message_id: str) -> bool:
        if turn is not self._turn or self._prompt is None or self._prompt.done():
            raise HarnessStateError('dsh: active prompt is not ready for steer')
        if not getattr(content, 'text', None):
            raise ProviderError('dsh: steer requires text', category='invalid_request')
        if self._acc is not None:
            self._acc.mark_input_boundary()
        turn.abort_requested = True
        turn.abort_mode = AbortMode.GRACEFUL
        turn.abort_event.set()
        await self._interrupt_turn(turn, AbortMode.GRACEFUL)
        return False

    async def _handle_request(self, frame: dict[str, Any]) -> Any:
        params = frame.get('params') or {}
        turn = self._turn
        if frame['method'] != 'session/request_permission':
            raise AcpError({'code': -32601, 'message': 'Unsupported client request'})
        if (turn is None or turn.abort_requested or turn.stop_requested
                or params.get('sessionId') != self._session_id):
            return {'outcome': {'outcome': 'cancelled'}}
        call_id = str((params.get('toolCall') or {}).get('toolCallId') or '')
        tool = self._tools.get(call_id, {})
        request = ToolApprovalRequest(request_id=str(frame['id']), turn_id=turn.turn_id,
            tool_name=str(tool.get('title') or 'tool'), call_id=call_id,
            arguments=tool.get('rawInput') if isinstance(tool.get('rawInput'), dict) else {},
            provider_data=dict(params))
        response = await self.request_interaction(request)
        if response is None or response.decision == ApprovalDecision.ABORT or turn.abort_requested:
            return {'outcome': {'outcome': 'cancelled'}}
        allowed = response.decision in (ApprovalDecision.ALLOW, ApprovalDecision.ALLOW_FOR_SESSION)
        kind = 'allow_once' if allowed else 'reject_once'
        option = next((o for o in params.get('options', []) if o.get('kind') == kind), None)
        if option is None:
            return {'outcome': {'outcome': 'cancelled'}}
        return {'outcome': {'outcome': 'selected', 'optionId': option['optionId']}}

    def _checkpoint_data(self) -> Mapping[str, Any] | None:
        return {'session_id': self._session_id} if self._session_id else None

    def active_turn_id(self) -> str | None:
        return self._active.turn_id if self._active else None
