"""Deterministic ACP cancellation and tenant-lifecycle regressions."""
import asyncio
from pathlib import Path
import pytest
from ..providers.dsh.harness import DshHarness
from ..providers.dsh.options import DshConfig
from ..contract.protocol import HarnessContext, HarnessInput, DeliveryMode, AbortMode
from ..kit.turn_runtime import PendingTurn
from ..contract.events import TurnPhase


class Client:
    def __init__(self):
        self.notifications = asyncio.Queue()
        self.frames = []
        self.done = asyncio.Event()

    async def request(self, method, params, *, timeout=None, sent=None):
        await asyncio.sleep(0)
        self.frames.append(method)
        sent.set()
        await self.done.wait()
        return {'stopReason': 'cancelled'}

    async def cancel(self, sid):
        self.frames.append('session/cancel')
        self.done.set()


@pytest.mark.asyncio
async def test_abort_before_prompt_write_preserves_protocol_order():
    h = DshHarness()
    h._client = Client()
    h._session_id = 's'
    turn = PendingTurn(HarnessInput(text='hello'), 'm', 't', DeliveryMode.AUTO)
    turn.abort_requested = True
    turn.abort_event.set()
    phase, _ = await asyncio.wait_for(h._execute_turn(turn), 1)
    assert phase is TurnPhase.ABORTED
    assert h._client.frames == ['session/prompt', 'session/cancel']


@pytest.mark.asyncio
async def test_stale_turn_interrupt_cannot_cancel_current_turn():
    h = DshHarness()
    h._client = Client()
    h._session_id = 's'
    old = PendingTurn(HarnessInput(), 'old', 'old', DeliveryMode.AUTO)
    h._turn = PendingTurn(HarnessInput(), 'new', 'new', DeliveryMode.AUTO)
    await h._interrupt_turn(old, AbortMode.GRACEFUL)
    assert not h._client.frames


@pytest.mark.asyncio
async def test_tenant_home_survives_close_and_temporary_home_is_removed(tmp_path):
    h = DshHarness()
    home = h._create_dsh_home(HarnessContext(agent_id='a', host_session_id='s', cwd=str(tmp_path)))
    marker = Path(home) / 'marker'
    marker.write_text('keep')
    await h._close_session()
    assert marker.read_text() == 'keep'
    other = DshHarness()
    temp = other._create_dsh_home(HarnessContext(agent_id='a', host_session_id='s'))
    await other._close_session()
    assert not Path(temp).exists()


def test_legacy_profile_option_selects_acp():
    assert DshConfig.from_mapping({'profile': 'sdk-minimal'}).profile == 'acp'
