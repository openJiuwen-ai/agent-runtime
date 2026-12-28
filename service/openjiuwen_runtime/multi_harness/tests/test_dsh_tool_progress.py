from openjiuwen_runtime.multi_harness.providers.dsh.live_stream import LiveTextProjection
from openjiuwen_runtime.multi_harness.providers.dsh.acp_mapping import apply_update
from openjiuwen_runtime.multi_harness.kit.accumulator import TurnAccumulator
from openjiuwen_runtime.multi_harness.contract.events import HarnessEvent
from openjiuwen_runtime.multi_harness.wire.chat_events import project_event


def chunk(revision, delta='', *, attempt='a', index=1, name=None, end=False):
    body = {'type': 'block-end' if end else 'tool-call-delta', 'index': index,
            'argumentsDelta': delta}
    if name:
        body['name'] = name
    return {'type': 'chunk', 'attemptId': attempt, 'revision': revision, 'chunk': body}


def test_progress_reaches_status_before_complete_arguments(monkeypatch):
    clock = [10.0]
    monkeypatch.setattr('openjiuwen_runtime.multi_harness.providers.dsh.live_stream.time.monotonic', lambda: clock[0])
    p = LiveTextProjection()
    acc = TurnAccumulator('t', started_at=0)
    start = p.live(chunk(1, name='write'))
    assert start['bytes'] == 0
    assert p.live(chunk(2, '{"content":"中')) is None
    assert p.live(chunk(2, 'duplicate')) is None
    clock[0] += 1.1
    update = p.live(chunk(3, '文'))
    assert update['bytes'] == len('{"content":"中文'.encode())
    event, = apply_update(update, acc)
    wire = project_event(HarnessEvent(sequence=1, payload=event, turn_id='t'))
    assert wire.event_type == 'chat.processing_status'
    assert '正在生成工具参数' in wire.payload['current_task']
    assert 'content' not in wire.payload['current_task']
    end = p.live(chunk(4, end=True))
    assert end['complete']
    assert not p.tool_inputs
    assert not acc.open_tools()  # preparing input must not register an executed tool


def test_attempts_blocks_and_turns_are_isolated():
    p = LiveTextProjection()
    assert p.live(chunk(1, 'a', name='write'))['bytes'] == 1
    assert p.live(chunk(2, 'bb', index=2, name='bash'))['bytes'] == 2
    assert p.live(chunk(1, 'ccc', attempt='b'))['bytes'] == 3
    p.live({'type': 'end', 'attemptId': 'a', 'revision': 3,
            'outcome': {'kind': 'committed', 'eventType': 'assistant/message'}})
    assert list(p.tool_inputs) == [('b', 1)]
    assert not LiveTextProjection().tool_inputs


def test_text_and_committed_tool_are_not_changed():
    p = LiveTextProjection()
    p.live(chunk(1, 'partial', name='write'))
    text = p.live({'type': 'chunk', 'attemptId': 'a', 'revision': 2,
                   'chunk': {'type': 'text-delta', 'text': 'hello'}})
    assert text['content']['text'] == 'hello'
    assert p.committed(text) is None
    tool = {'sessionUpdate': 'tool_call', 'toolCallId': 'call1',
            'title': 'write', 'rawInput': {'content': 'hello'}}
    assert p.committed(tool) is tool
