"""Regression test for the duplicate-answer bug in the codex adapter.

A codex turn with both streaming deltas (``item/agentMessage/delta``) and a
final snapshot (``item/completed`` for an ``agentMessage``) used to send the
full message text twice: once pieced together from deltas, and again as the
snapshot. The frontend renders ``chat.delta`` as append and ``chat.final`` as
full replacement, so the user saw the answer repeated.

Root cause: the deltas used a per-delta key (``m{message_seq}{text_slots}``)
while the snapshot used ``m{message_seq}`` (after incrementing ``message_seq``).
Different keys → different accumulator blocks → the snapshot's full text was
treated as brand-new content and emitted again.

The fix makes the deltas share the snapshot's key by anticipating the
``message_seq`` increment that ``item/completed`` will do.
"""

from __future__ import annotations

from typing import Any

from ..contract.events import OutputChannel, OutputEvent
from ..kit.accumulator import TurnAccumulator
from ..providers.codex import mapping
from ..providers.codex.mapping import MappedFrame, TurnState, apply_frame


def _acc() -> TurnAccumulator:
    return TurnAccumulator("turn-1")


def _frame(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}


def _delta(delta: str) -> dict[str, Any]:
    return _frame("item/agentMessage/delta", {"delta": delta})


def _reasoning_delta(delta: str) -> dict[str, Any]:
    return _frame("item/reasoning/textDelta", {"delta": delta})


def _msg_completed(item_id: str, text: str) -> dict[str, Any]:
    return _frame(
        "item/completed",
        {"item": {"id": item_id, "type": "agentMessage", "text": text}},
    )


def _reasoning_completed(item_id: str, summary: list[str]) -> dict[str, Any]:
    return _frame(
        "item/completed",
        {"item": {"id": item_id, "type": "reasoning", "summary": summary}},
    )


def _turn_completed() -> dict[str, Any]:
    return _frame("turn/completed", {"turn": {"status": {"type": "completed"}}})


def _emitted_text(frames: list[MappedFrame]) -> str:
    """All the OutputEvent.text concatenated, in order. Simulates chat.delta stream."""
    out = []
    for mf in frames:
        for ev in mf.events:
            if isinstance(ev, OutputEvent) and ev.channel is OutputChannel.ANSWER:
                out.append(ev.text)
    return "".join(out)


def test_delta_then_snapshot_does_not_duplicate_answer() -> None:
    """A message that streams as two deltas and then arrives as a full snapshot
    must be sent to the frontend exactly once.
    """
    acc = _acc()
    state = TurnState()
    collected: list[MappedFrame] = []

    # two streaming deltas
    collected.append(apply_frame(_delta("Hello"), acc, state))
    collected.append(apply_frame(_delta(", world"), acc, state))
    # the final snapshot codex sends when the message item completes
    collected.append(apply_frame(_msg_completed("msg_1", "Hello, world"), acc, state))

    # What the frontend would render from the chat.delta frames:
    assert _emitted_text(collected) == "Hello, world"
    # What chat.final will report (answer_text of the accumulator):
    assert acc.answer_text() == "Hello, world"


def test_two_messages_each_with_deltas_do_not_duplicate() -> None:
    """The bug showed up most when a turn had two assistant messages (e.g. after
    a steer). Both messages stream deltas and both arrive as snapshots; each must
    be sent exactly once and the two must concatenate without repeats.
    """
    acc = _acc()
    state = TurnState()
    collected: list[MappedFrame] = []

    collected.append(apply_frame(_delta("first "), acc, state))
    collected.append(apply_frame(_delta("message"), acc, state))
    collected.append(apply_frame(_msg_completed("msg_1", "first message"), acc, state))

    collected.append(apply_frame(_delta("second "), acc, state))
    collected.append(apply_frame(_delta("message"), acc, state))
    collected.append(apply_frame(_msg_completed("msg_2", "second message"), acc, state))

    assert _emitted_text(collected) == "first messagesecond message"
    assert acc.answer_text() == "first messagesecond message"


def test_snapshot_only_message_is_emitted_once() -> None:
    """A message that arrives only as a snapshot (no deltas) must still be sent
    once — the fix must not swallow messages that were never streamed.
    """
    acc = _acc()
    state = TurnState()
    collected: list[MappedFrame] = []

    collected.append(apply_frame(_msg_completed("msg_1", "plain answer"), acc, state))

    assert _emitted_text(collected) == "plain answer"
    assert acc.answer_text() == "plain answer"


def test_reasoning_delta_then_snapshot_does_not_duplicate() -> None:
    """The same bug existed on the reasoning channel. Deltas and the reasoning
    summary snapshot must not duplicate.
    """
    acc = _acc()
    state = TurnState()
    reasoning_text: list[str] = []

    for mf in (
        apply_frame(_reasoning_delta("thinking "), acc, state),
        apply_frame(_reasoning_delta("hard"), acc, state),
        apply_frame(_reasoning_completed("rs_1", ["thinking hard"]), acc, state),
    ):
        for ev in mf.events:
            if isinstance(ev, OutputEvent) and ev.channel is OutputChannel.REASONING:
                reasoning_text.append(ev.text)

    assert "".join(reasoning_text) == "thinking hard"


def test_snapshot_matching_deltas_emits_nothing() -> None:
    """When the snapshot text exactly equals the streamed deltas, the accumulator
    returns None (no event at all) — codex's mapping calls text_snapshot without
    final=True. The frontend only sees the deltas; chat.final later carries the
    joined text once. Nothing is duplicated.
    """
    acc = _acc()
    state = TurnState()

    apply_frame(_delta("hi"), acc, state)
    mf = apply_frame(_msg_completed("msg_1", "hi"), acc, state)

    # the snapshot produced no OutputEvent: the deltas already carried the text
    assert list(mf.events) == []
    # and the accumulator's answer_text (what chat.final will use) is still correct
    assert acc.answer_text() == "hi"
