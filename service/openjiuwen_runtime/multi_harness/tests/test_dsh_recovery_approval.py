import asyncio
from types import SimpleNamespace
import pytest
from openjiuwen_runtime.multi_harness.providers.dsh.harness import DshHarness
from openjiuwen_runtime.multi_harness.providers.dsh.options import DshConfig
from openjiuwen_runtime.multi_harness.contract.errors import ProviderError
from openjiuwen_runtime.multi_harness.contract.interactions import ApprovalDecision
from openjiuwen_runtime.multi_harness.contract.protocol import HarnessInput, DeliveryMode
from openjiuwen_runtime.multi_harness.kit.turn_runtime import PendingTurn


def turn():
    return PendingTurn(HarnessInput(text='hi'), 'm', 't', DeliveryMode.AUTO)


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['failed', 'cancelled', 'missing', 'broken'])
async def test_uncertain_prompt_stays_blocked(outcome):
    h = DshHarness()
    h._unsettled = True
    h._client = SimpleNamespace(failure=RuntimeError('closed') if outcome == 'broken' else None)
    h._prompt = asyncio.get_running_loop().create_future()
    if outcome == 'failed':
        h._prompt.set_exception(RuntimeError('request failed'))
    elif outcome == 'cancelled':
        h._prompt.cancel()
    else:
        h._prompt.set_result({} if outcome == 'missing' else {'stopReason': 'cancelled'})
    with pytest.raises(ProviderError):
        h._recover_settled_prompt()
    assert h._unsettled


@pytest.mark.asyncio
async def test_cancel_timeout_then_late_response_allows_followup():
    h = DshHarness(DshConfig(cancel_timeout_seconds=0.01))
    settled = asyncio.Event()
    class Client:
        failure = None
        notifications = asyncio.Queue()
        calls = 0
        async def request(self, method, params, **kwargs):
            self.calls += 1
            kwargs['sent'].set()
            if self.calls == 1:
                await settled.wait()
                return {'stopReason': 'cancelled'}
            return {'stopReason': 'end_turn'}
        async def cancel(self, sid):
            pass
    h._client = Client()
    h._session_id = 's'
    first = turn()
    first.abort_requested = True
    first.abort_event.set()
    with pytest.raises(ProviderError, match='timed out'):
        await h._execute_turn(first)
    with pytest.raises(ProviderError, match='not settled'):
        await h._execute_turn(turn())
    settled.set()
    await h._prompt
    h._client.notifications.put_nowait({'stale': True})
    await h._execute_turn(turn())
    assert not h._unsettled and h._client.calls == 2
    assert h._client.notifications.empty()


@pytest.mark.asyncio
@pytest.mark.parametrize('decision,expected', [
    (ApprovalDecision.ALLOW, 'yes'), (ApprovalDecision.DENY, 'no'),
    (ApprovalDecision.ABORT, None)])
async def test_approval_choices(decision, expected):
    h = DshHarness()
    h._session_id = 's'
    h._turn = turn()
    async def respond(request):
        return SimpleNamespace(decision=decision)
    h.request_interaction = respond
    result = await h._handle_request({'id': 1, 'method': 'session/request_permission',
        'params': {'sessionId': 's', 'options': [
            {'kind': 'allow_once', 'optionId': 'yes'}, {'kind': 'reject_once', 'optionId': 'no'}]}})
    assert result['outcome'] == ({'outcome': 'selected', 'optionId': expected}
                                 if expected else {'outcome': 'cancelled'})


@pytest.mark.asyncio
async def test_steer_cancels_once_and_returns_fallback():
    h = DshHarness()
    h._session_id = 's'
    h._turn = t = turn()
    h._prompt = asyncio.get_running_loop().create_future()
    h._prompt_sent.set()
    calls = []
    async def cancel(sid):
        calls.append(sid)
    h._client = SimpleNamespace(cancel=cancel)
    try:
        assert await h._steer(t, HarnessInput(text='use Java'), message_id='x') is False
        assert t.abort_requested and t.abort_event.is_set() and calls == ['s']
    finally:
        h._prompt.cancel()
