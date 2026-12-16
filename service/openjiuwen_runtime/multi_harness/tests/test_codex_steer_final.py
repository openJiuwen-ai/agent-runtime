"""Regression tests: the final answer of a steered codex turn must contain only
the answer produced AFTER the steer.

Live behaviour (user report): user asks something, the assistant starts
answering ("A"), the user steers mid-turn ("算了别写了"), the assistant replies
("B"). The frontend opens a new reply bubble at the steer (the steered text
arrives via ``chat.input_received``), but ``chat.final`` replaced that new
bubble with ``A + B`` -- the pre-steer answer showed up again inside the
post-steer reply.

Root cause: the accumulator's terminal text (``answer_text()``) concatenates
every answer block of the whole turn. The fix marks an input boundary on every
``item/completed (userMessage)`` frame -- a steered input produces the same
frame shape as the initial request (verified against a live Codex 0.175.0
app-server capture: item has a ``content`` array of ``{type: "text", text}``,
no top-level ``text`` field) -- and ``build_completed`` /
``build_interrupted`` then take only the answer produced after the last
boundary. The stream is untouched: both answers were already delivered as
``chat.delta`` and the frontend renders them in their own bubbles.

The boundary is per-block (the blocks that exist at the boundary), not a
character offset: the steer can land while the pre-steer block is still
streaming, and that block's item/completed (full text) arrives later and
rewrites it -- a per-block boundary excludes it no matter how it is
rewritten afterwards.
"""
from __future__ import annotations

from typing import Any

from ..contract.events import OutputChannel, OutputEvent
from ..contract.results import TerminationKind
from ..kit.accumulator import TurnAccumulator
from ..providers.codex.mapping import MappedFrame, TurnState, apply_frame

PRE_STEER = "我来帮你写一道经典的双指针算法题。先看下当前工作目录的情况。"
POST_STEER = "好的，没问题！如果以后需要写代码或有其他问题，随时叫我。"
STEER = "算了别写了"


def _acc() -> TurnAccumulator:
    return TurnAccumulator("turn-1")


def _frame(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}


def _delta(delta: str) -> dict[str, Any]:
    return _frame("item/agentMessage/delta", {"delta": delta})


def _msg_completed(item_id: str, text: str) -> dict[str, Any]:
    return _frame(
        "item/completed",
        {"item": {"id": item_id, "type": "agentMessage", "text": text}},
    )


def _user_completed(item_id: str, text: str) -> dict[str, Any]:
    # Verified shape (Codex 0.175.0 capture): the userMessage item carries a
    # content array of {type, text} and has no top-level "text" field.
    return _frame(
        "item/completed",
        {
            "item": {
                "id": item_id,
                "type": "userMessage",
                "content": [{"type": "text", "text": text}],
            }
        },
    )


def _reasoning_completed(item_id: str, summary: list[str]) -> dict[str, Any]:
    return _frame(
        "item/completed",
        {"item": {"id": item_id, "type": "reasoning", "summary": summary}},
    )


def _turn_completed() -> dict[str, Any]:
    return _frame("turn/completed", {"turn": {"status": {"type": "completed"}}})


def _apply_all(
    acc: TurnAccumulator, state: TurnState, frames: list[dict[str, Any]]
) -> list[MappedFrame]:
    return [apply_frame(frame, acc, state) for frame in frames]


def _emitted_text(mfs: list[MappedFrame]) -> str:
    """Every answer-channel event text in order -- simulates the chat.delta stream."""
    out = []
    for mf in mfs:
        for ev in mf.events:
            if isinstance(ev, OutputEvent) and ev.channel is OutputChannel.ANSWER:
                out.append(ev.text)
    return "".join(out)


def _final_text(acc: TurnAccumulator) -> str:
    result = acc.build_completed()
    if not result.messages:
        return ""
    return result.messages[0].blocks[0].content


def test_final_after_steer_excludes_pre_steer_answer() -> None:
    """Steered turn: the stream carries both answers, the final only the post-steer one."""
    acc = _acc()
    state = TurnState()
    mfs = _apply_all(
        acc,
        state,
        [
            _user_completed("u1", "帮我写一个双指针的算法题"),
            _delta("我来帮你写一道经典的"),
            _delta("双指针算法题。先看下当前工作目录的情况。"),
            _msg_completed("m1", PRE_STEER),
            _user_completed("u2", STEER),
            _delta("好的，没问题！"),
            _msg_completed("m2", POST_STEER),
            _turn_completed(),
        ],
    )
    stream = _emitted_text(mfs)
    assert PRE_STEER in stream
    assert POST_STEER in stream
    assert _final_text(acc) == POST_STEER


def test_no_steer_final_is_the_whole_answer() -> None:
    """Without a steer, multi-segment answers keep the documented contract:
    chat.final content is the complete answer of the round.

    Frame shapes follow the verified protocol: each agentMessage item streams
    its own deltas under key m{seq+1} and completes with the full text of THAT
    item only (not a cross-message concatenation).
    """
    acc = _acc()
    state = TurnState()
    _apply_all(
        acc,
        state,
        [
            _frame(
                "item/started",
                {"item": {"id": "m1", "type": "agentMessage"}},
            ),
            _delta("先看下目录。"),
            _msg_completed("m1", "先看下目录。"),
            _frame(
                "item/started",
                {"item": {"id": "m2", "type": "agentMessage"}},
            ),
            _delta("目录里有三个文件。"),
            _msg_completed("m2", "目录里有三个文件。"),
            _turn_completed(),
        ],
    )
    assert _final_text(acc) == "先看下目录。目录里有三个文件。"


def test_initial_user_message_is_not_a_boundary() -> None:
    """The initial request also arrives as a userMessage item, but it precedes
    any answer, so the boundary is 0 and the final text is unchanged."""
    acc = _acc()
    state = TurnState()
    _apply_all(
        acc,
        state,
        [
            _user_completed("u1", "你是谁"),
            _delta("我是 Codex CLI。"),
            _msg_completed("m1", "我是 Codex CLI。"),
            _turn_completed(),
        ],
    )
    assert _final_text(acc) == "我是 Codex CLI。"


def test_multiple_steers_keep_only_after_the_last() -> None:
    acc = _acc()
    state = TurnState()
    _apply_all(
        acc,
        state,
        [
            _user_completed("u1", "问题"),
            _delta("A段。"),
            _msg_completed("m1", "A段。"),
            _user_completed("u2", "插话1"),
            _delta("B段。"),
            _msg_completed("m2", "B段。"),
            _user_completed("u3", "插话2"),
            _delta("C段。"),
            _msg_completed("m3", "C段。"),
            _turn_completed(),
        ],
    )
    assert _final_text(acc) == "C段。"


def test_steer_without_later_answer_yields_empty_final() -> None:
    """Steer right before the turn ends: nothing was answered after the boundary,
    so the result carries no answer message at all."""
    acc = _acc()
    state = TurnState()
    _apply_all(
        acc,
        state,
        [
            _delta("A段。"),
            _msg_completed("m1", "A段。"),
            _user_completed("u2", STEER),
            _turn_completed(),
        ],
    )
    result = acc.build_completed()
    assert _final_text(acc) == ""
    assert result.messages == ()


def test_interrupted_result_only_carries_post_steer_answer() -> None:
    """Interrupted steered turns slice the same way (chat.final with
    interrupted=true also replaces the post-steer bubble)."""
    acc = _acc()
    state = TurnState()
    _apply_all(
        acc,
        state,
        [
            _delta("A段。"),
            _msg_completed("m1", "A段。"),
            _user_completed("u2", "插话"),
            _delta("B段还没说完"),
        ],
    )
    result = acc.build_interrupted(kind=TerminationKind.USER_ABORT)
    assert result.messages[0].blocks[0].content == "B段还没说完"


def test_reasoning_after_steer_does_not_pollute_final() -> None:
    """Reasoning blocks are not answer text: a reasoning item between the steer
    and the answer neither moves the boundary nor enters the final text."""
    acc = _acc()
    state = TurnState()
    _apply_all(
        acc,
        state,
        [
            _delta("A段。"),
            _msg_completed("m1", "A段。"),
            _user_completed("u2", "插话"),
            _reasoning_completed("rs1", ["想想怎么回"]),
            _delta("B段。"),
            _msg_completed("m2", "B段。"),
            _turn_completed(),
        ],
    )
    assert _final_text(acc) == "B段。"


def test_steer_landing_inside_an_unsettled_block() -> None:
    """The steer lands while the pre-steer block has not completed yet: its
    item/completed (full text) arrives AFTER the boundary and rewrites the
    block. A character-offset boundary would slice mid-text and leak the
    pre-steer tail into the final; the per-block boundary excludes the whole
    block instead."""
    acc = _acc()
    state = TurnState()
    _apply_all(
        acc,
        state,
        [
            _delta("A段"),
            _user_completed("u2", STEER),
            _msg_completed("m1", "A段完整"),
            _delta("B段。"),
            _msg_completed("m2", "B段。"),
            _turn_completed(),
        ],
    )
    assert _final_text(acc) == "B段。"


def test_steer_inside_unsettled_block_without_later_answer_yields_empty_final() -> None:
    """Same interleaving, but the turn ends right after the pre-steer block is
    settled (the claudecode pseudo-steer shape): nothing was answered after the
    boundary, so the final carries no answer message at all."""
    acc = _acc()
    state = TurnState()
    _apply_all(
        acc,
        state,
        [
            _delta("A段"),
            _user_completed("u2", STEER),
            _msg_completed("m1", "A段完整"),
            _turn_completed(),
        ],
    )
    result = acc.build_completed()
    assert _final_text(acc) == ""
    assert result.messages == ()
