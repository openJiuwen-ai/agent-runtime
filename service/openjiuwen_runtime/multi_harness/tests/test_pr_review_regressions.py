import tomllib
from types import SimpleNamespace

import pytest

from openjiuwen_runtime.multi_harness.providers.codex.options import CodexConfig, session_config_args
from openjiuwen_runtime.multi_harness.providers.dsh.harness import DshHarness
from openjiuwen_runtime.multi_harness.providers.dsh.live_stream import LiveTextProjection
from openjiuwen_runtime.multi_harness.contract.protocol import HarnessContext


def test_codex_host_overrides_preserve_other_servers():
    args = session_config_args(CodexConfig(api_base='https://new.example/v1'),
                               ('[mcp_servers.host]\ncommand="new-tool"\nargs=["a"]',))
    values = [tomllib.loads(args[i + 1]) for i in range(0, len(args), 2)]
    assert any(v.get('model_providers', {}).get('codex', {}).get('base_url') ==
               'https://new.example/v1' for v in values)
    assert {'mcp_servers': {'host': {'command': 'new-tool', 'args': ['a']}}} in values
    assert all('user' not in v.get('mcp_servers', {}) for v in values)


def test_late_reasoning_commit_does_not_fail_message_end():
    p = LiveTextProjection()
    p.live({'attemptId': 's:1', 'revision': 1, 'type': 'chunk',
            'chunk': {'type': 'reasoning-delta', 'text': 'thinking'}})
    assert p.live({'attemptId': 's:1', 'revision': 2, 'type': 'end',
                   'outcome': {'kind': 'committed', 'eventType': 'assistant/message'}}) is None
    assert p.committed({'sessionUpdate': 'agent_thought_chunk',
                        'content': {'type': 'text', 'text': 'thinking'}}) is None


@pytest.mark.asyncio
async def test_close_cancel_failure_still_closes_and_cleans(tmp_path):
    h = DshHarness()
    h._create_dsh_home(HarnessContext(agent_id='a', host_session_id='s'))
    home = h._home
    patch = tmp_path / 'patch.yml'
    patch.write_text('[]')
    h._patch = str(patch)
    h._session_id = 's'
    class Client:
        failure = None
        proc = None
        closed = False
        async def cancel(self, sid):
            raise BrokenPipeError()
        async def close(self, **kwargs):
            self.closed = True
    c = h._client = Client()
    with pytest.raises(BrokenPipeError):
        await h._close_session()
    from pathlib import Path
    assert c.closed and not patch.exists() and not Path(home).exists()


@pytest.mark.asyncio
async def test_close_timeout_preserves_live_home():
    h = DshHarness()
    h._create_dsh_home(HarnessContext(agent_id='a', host_session_id='s'))
    class Client:
        proc = SimpleNamespace(returncode=None)
        async def close(self, **kwargs):
            raise TimeoutError()
    c = h._client = Client()
    with pytest.raises(TimeoutError):
        await h._close_session()
    from pathlib import Path
    assert h._client is c and Path(h._home).is_dir()
    c.proc.returncode = 0
    with pytest.raises(TimeoutError):
        await h._close_session()
    assert h._temporary_home is None


@pytest.mark.asyncio
async def test_start_failure_removes_patch_and_temp_home(monkeypatch):
    from pathlib import Path
    from openjiuwen_runtime.multi_harness.providers.dsh.acp import AcpClient
    async def fail(*args, **kwargs):
        raise OSError('cannot spawn')
    monkeypatch.setattr(AcpClient, 'start', fail)
    h = DshHarness()
    with pytest.raises(OSError, match='cannot spawn'):
        await h._open_session(HarnessContext(agent_id='a', host_session_id='s'))
    assert h._patch is None and h._client is None
    assert not Path(h._home).exists()


@pytest.mark.asyncio
async def test_unfinished_tool_emits_completion():
    import asyncio
    from openjiuwen_runtime.multi_harness.contract.protocol import HarnessInput, DeliveryMode
    from openjiuwen_runtime.multi_harness.kit.turn_runtime import PendingTurn
    h = DshHarness()
    class Client:
        notifications = asyncio.Queue()
        async def request(self, method, params, **kwargs):
            kwargs['sent'].set()
            self.notifications.put_nowait({'method': 'session/update', 'params': {
                'sessionId': 's', 'update': {'sessionUpdate': 'tool_call',
                'toolCallId': 'tool-1', 'title': 'example'}}})
            return {'stopReason': 'end_turn'}
    h._client = Client()
    h._session_id = 's'
    emitted = []
    async def emit(event, **kwargs):
        emitted.append(event)
    h.emit = emit
    await h._execute_turn(PendingTurn(HarnessInput(text='hi'), 'm', 't', DeliveryMode.AUTO))
    assert any(getattr(getattr(e, 'phase', None), 'value', None) == 'completed' for e in emitted)
