from openjiuwen_runtime.multi_harness.providers.dsh.live_stream import LiveTextProjection
import pytest


def frame(text, revision=1, kind='text-delta'):
    return {'attemptId': 's:1', 'revision': revision, 'type': 'chunk',
            'chunk': {'type': kind, 'text': text}}


def committed(text, kind='agent_message_chunk'):
    return {'sessionUpdate': kind, 'content': {'type': 'text', 'text': text}}


def test_live_precedes_commit_and_is_not_repeated():
    p = LiveTextProjection()
    assert p.live(frame('hello')) == committed('hello')
    assert p.live(frame(' world', 2)) == committed(' world')
    assert p.committed(committed('hello world')) is None
    assert p.committed(committed('fallback')) == committed('fallback')


def test_reasoning_and_answer_are_independent():
    p = LiveTextProjection()
    p.live(frame('think', kind='reasoning-delta'))
    p.live(frame('answer', 2))
    assert p.committed(committed('think', 'agent_thought_chunk')) is None
    assert p.committed(committed('answer')) is None


def test_multiple_blocks_and_missing_tail():
    p = LiveTextProjection()
    p.live(frame('onetwo'))
    assert p.committed(committed('one')) is None
    assert p.committed(committed('two tail')) == committed(' tail')


def test_duplicate_revision_and_conflict():
    p = LiveTextProjection()
    p.live(frame('hello'))
    assert p.live(frame('hello')) is None
    with pytest.raises(ValueError, match='differs'):
        p.committed(committed('different'))


def test_new_turn_does_not_inherit_cancelled_prefix():
    old = LiveTextProjection()
    old.live(frame('cancelled'))
    new = LiveTextProjection()
    assert new.live(frame('new')) == committed('new')
    assert new.committed(committed('new')) is None


def test_failed_attempt_cannot_be_concatenated_with_retry():
    p = LiveTextProjection()
    p.live(frame('partial'))
    with pytest.raises(ValueError, match='did not commit'):
        p.live({'attemptId': 's:1', 'revision': 2, 'type': 'end',
                'outcome': {'kind': 'committed', 'eventType': 'assistant/attempt'}})
