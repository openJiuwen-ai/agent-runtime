"""通用工具审批通道（InteractionHandler -> SSE -> 回传续流）单测。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from ..app.interaction_bridge import SessionInteractionBridge
from ..app.server import build_app
from ..contract.card import HostCapability
from ..contract.events import OutputChannel, OutputEvent, OutputOperation, TurnPhase
from ..contract.interactions import ApprovalDecision, ToolApprovalRequest, ToolApprovalResponse
from ..contract.results import (
    ContentBlock,
    MessageRole,
    TurnMessage,
    TurnResult,
    build_completed,
)
from ..kit.turn_runtime import PendingTurn
from ..providers import register
from .asgi_client import request
from .fake_harness import FakeHarness, FakeProvider

SSE = {"Accept": "text/event-stream"}
LEAK = "sk-live-0123456789abcdef"


class ApprovalHarness(FakeHarness):
    """在单轮中请求一次或多次工具审批的通用测试 harness。"""

    def __init__(self, *, steps: int = 1, leak_arg: bool = False, preambles: bool = False, **kwargs: Any) -> None:
        super().__init__(tool_name=None, **kwargs)
        self._steps = steps
        self._leak_arg = leak_arg
        self._preambles = preambles
        self.decisions: list[ToolApprovalResponse] = []

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        assert self.context is not None
        assert HostCapability.TOOL_APPROVAL in self.context.host_capabilities

        parts: list[str] = []
        prefixes: list[str] = []
        for idx in range(1, self._steps + 1):
            if self._preambles:
                prefixes.append(f"before approval {idx}.")
                await self.emit(OutputEvent(output_id=f"intro-{idx}", text=prefixes[-1]))
            args: dict[str, Any] = {"file_path": f"hello_{idx}.py"}
            if self._leak_arg:
                args["token"] = f"Bearer {LEAK}"
            req = ToolApprovalRequest(
                request_id=f"apr-{turn.turn_id}-{idx}",
                turn_id=turn.turn_id,
                tool_name="Write",
                arguments=args,
                call_id=f"call-{idx}",
                description=f"Write hello_{idx}.py",
            )
            resp = await self.request_interaction(req)
            assert isinstance(resp, ToolApprovalResponse)
            self.decisions.append(resp)
            if resp.decision is ApprovalDecision.ABORT:
                return self._aborted(turn, ",".join(parts))
            if resp.decision in (ApprovalDecision.ALLOW, ApprovalDecision.ALLOW_FOR_SESSION):
                parts.append(f"wrote:{idx}:{resp.decision.value}")
            else:
                parts.append(f"denied:{idx}:{resp.reason}")
        text = ",".join(parts)
        await self.emit(
            OutputEvent(
                output_id=f"{turn.turn_id}:0",
                text=text,
                channel=OutputChannel.ANSWER,
                operation=OutputOperation.DELTA,
            )
        )
        result = build_completed(
            turn.turn_id,
            messages=(
                TurnMessage(
                    role=MessageRole.ASSISTANT,
                    blocks=(ContentBlock(kind="text", content="".join(prefixes) + text),),
                    message_id=turn.message_id,
                ),
            ),
        )
        return TurnPhase.FINISHED, result


register("t-approve-1", lambda: FakeProvider(harness_cls=ApprovalHarness), replace=True)
register(
    "t-approve-preambles",
    lambda: FakeProvider(harness_cls=lambda **kw: ApprovalHarness(steps=2, preambles=True, **kw)),
    replace=True,
)
register(
    "t-approve-2",
    lambda: FakeProvider(harness_cls=lambda **kw: ApprovalHarness(steps=2, **kw)),
    replace=True,
)
register(
    "t-approve-leak",
    lambda: FakeProvider(harness_cls=lambda **kw: ApprovalHarness(steps=1, leak_arg=True, **kw)),
    replace=True,
)


@pytest.fixture
async def make_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in ("GATEWAY_DB_HOST", "MULTI_HARNESS_PROVIDER_OPTIONS", "DEMO_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MULTI_HARNESS_WORKSPACE", str(tmp_path / "ws"))
    apps: list[Any] = []

    def _make(provider: str) -> Any:
        monkeypatch.setenv("MULTI_HARNESS_PROVIDER", provider)
        app = build_app()
        apps.append(app)
        return app

    yield _make
    for app in apps:
        await app.state.service.close()
        await app.state.registry.close()


def _headers(session_id: str, req_id: str) -> dict[str, str]:
    return {"X-Request-Id": req_id, "X-Channel-Id": "web", "X-Session-Id": session_id, **SSE}


def _answer_body(
    session_id: str,
    prompt_payload: dict[str, Any],
    option: str,
    *,
    custom_input: str = "",
    request_id: str | None = None,
    card_id: str | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "query": "",
        "source": "permission_interrupt",
        "request_id": request_id if request_id is not None else prompt_payload["request_id"],
        "interrupt_id": request_id if request_id is not None else prompt_payload["interrupt_id"],
        "answers": [
            {
                "selected_options": [option],
                "custom_input": custom_input,
                **({"card_id": card_id} if card_id is not None else {}),
            }
        ],
    }


@pytest.mark.asyncio
async def test_single_approval_allow_once_and_history(make_app: Any) -> None:
    app = make_app("t-approve-1")
    r1 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-allow", "r1"),
        json_body={"query": "写一个helloworld"},
    )
    assert r1.status == 200
    assert r1.sse()[-1]["is_complete"] is True
    prompt = r1.sse()[-1]["payload"]
    assert prompt["event_type"] == "chat.ask_user_question"
    assert prompt["source"] == "permission_interrupt"
    assert "card_id" not in prompt["questions"][0]

    r2 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-allow", "r2"),
        json_body=_answer_body("s-allow", prompt, "allow_once"),
    )
    assert r2.status == 200
    assert r2.sse()[-1]["is_complete"] is True
    assert r2.sse()[-1]["payload"]["event_type"] == "chat.final"
    assert r2.sse()[-1]["payload"]["content"] == "wrote:1:allow"

    hist = await request(app, "GET", "/api/v1/sessions/s-allow/history")
    roles = [m["role"] for m in hist.json()["data"]["messages"]]
    assert roles == ["user", "assistant"]
    assert hist.json()["data"]["messages"][1]["content"] == "wrote:1:allow"


@pytest.mark.asyncio
async def test_approval_continuations_finalize_only_new_text_but_history_is_full(make_app):
    app = make_app("t-approve-preambles")
    sid = "s-preambles"
    response = await request(app, "POST", "/api/v1/chat/completions",
                             headers=_headers(sid, "r1"), json_body={"query": "write"})
    for idx in (1, 2):
        frames = [f["payload"] for f in response.sse()]
        assert "".join(f.get("content", "") for f in frames if f["event_type"] == "chat.delta") == f"before approval {idx}."
        prompt = frames[-1]
        assert prompt["event_type"] == "chat.ask_user_question"
        response = await request(app, "POST", "/api/v1/chat/completions",
                                 headers=_headers(sid, f"r{idx + 1}"),
                                 json_body=_answer_body(sid, prompt, "allow_once"))
    final = response.sse()[-1]["payload"]
    assert final["event_type"] == "chat.final"
    assert final["content"] == "wrote:1:allow,wrote:2:allow"
    history = await request(app, "GET", f"/api/v1/sessions/{sid}/history")
    assert history.json()["data"]["messages"][-1]["content"] == (
        "before approval 1.before approval 2.wrote:1:allow,wrote:2:allow")


@pytest.mark.asyncio
async def test_reject_with_custom_input_and_session_allow(make_app: Any) -> None:
    app = make_app("t-approve-2")
    r1 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-multi", "r1"),
        json_body={"query": "two writes"},
    )
    p1 = r1.sse()[-1]["payload"]
    assert p1["event_type"] == "chat.ask_user_question"

    r2 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-multi", "r2"),
        json_body=_answer_body("s-multi", p1, "session_allow"),
    )
    p2 = r2.sse()[-1]["payload"]
    assert p2["event_type"] == "chat.ask_user_question"
    assert p2["request_id"] != p1["request_id"]

    r3 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-multi", "r3"),
        json_body=_answer_body("s-multi", p2, "reject", custom_input="no second file"),
    )
    assert r3.sse()[-1]["payload"]["event_type"] == "chat.final"
    assert r3.sse()[-1]["payload"]["content"] == "wrote:1:allow_for_session,denied:2:no second file"


@pytest.mark.asyncio
async def test_mismatch_preserves_pending_approval(make_app: Any) -> None:
    app = make_app("t-approve-1")
    r1 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-mis", "r1"),
        json_body={"query": "write"},
    )
    prompt = r1.sse()[-1]["payload"]

    bad = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-mis", "r-bad"),
        json_body=_answer_body("s-mis", prompt, "allow_once", card_id="wrong-card"),
    )
    assert bad.sse()[-1]["is_complete"] is True
    assert bad.sse()[-1]["payload"]["event_type"] == "chat.error"

    good = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-mis", "r-good"),
        json_body=_answer_body("s-mis", prompt, "allow_once"),
    )
    assert good.sse()[-1]["payload"]["event_type"] == "chat.final"
    assert good.sse()[-1]["payload"]["content"] == "wrote:1:allow"


@pytest.mark.asyncio
async def test_interrupt_and_delete_while_pending(make_app: Any) -> None:
    app = make_app("t-approve-1")
    r1 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-int", "r1"),
        json_body={"query": "write"},
    )
    assert r1.sse()[-1]["payload"]["event_type"] == "chat.ask_user_question"

    intr = await request(
        app,
        "POST",
        "/api/v1/chat/s-int/actions/interrupt",
        headers=_headers("s-int", "r-int"),
    )
    assert intr.sse()[-1]["payload"]["event_type"] == "chat.interrupt_result"
    assert intr.sse()[-1]["payload"]["success"] is True

    # 删除会话同样能安全清理挂起审批
    r2 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-del", "r2"),
        json_body={"query": "write"},
    )
    assert r2.sse()[-1]["payload"]["event_type"] == "chat.ask_user_question"
    deleted = await request(app, "DELETE", "/api/v1/sessions/s-del")
    assert deleted.json()["ok"] is True
    assert deleted.json()["data"]["deleted"] is True


@pytest.mark.asyncio
async def test_another_tenant_cannot_answer_or_cancel_a_pending_approval(make_app: Any) -> None:
    """等答复的审批按"租户加会话 id"认。

    另一个用户拿着同一个会话 id 答不了它，请求号和卡片号都抄对了也不行；按停止键也
    作废不了它。
    """
    app = make_app("t-approve-1")
    r1 = await request(
        app, "POST", "/api/v1/chat/completions",
        headers=_headers("s-apr", "r1"), json_body={"query": "write"},
    )
    prompt = r1.sse()[-1]["payload"]
    assert prompt["event_type"] == "chat.ask_user_question"
    intruder = {"X-User-Id": "user2"}

    stolen = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers={**_headers("s-apr", "r-bad"), **intruder},
        json_body=_answer_body("s-apr", prompt, "allow_once"),
    )
    assert stolen.sse()[-1]["payload"]["event_type"] == "chat.error"
    assert "no pending approval" in stolen.sse()[-1]["payload"]["error"]

    intr = await request(
        app,
        "POST",
        "/api/v1/chat/s-apr/actions/interrupt",
        headers={**_headers("s-apr", "r-int"), **intruder},
    )
    assert intr.sse()[-1]["payload"]["success"] is True

    # 审批还在：本人照常能答，答复落进本人挂起的那一轮。
    good = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-apr", "r-good"),
        json_body=_answer_body("s-apr", prompt, "allow_once"),
    )
    assert good.sse()[-1]["payload"]["event_type"] == "chat.final"
    assert good.sse()[-1]["payload"]["content"] == "wrote:1:allow"

    hist = await request(app, "GET", "/api/v1/sessions/s-apr/history", headers=intruder)
    assert hist.json()["data"]["messages"] == []


@pytest.mark.asyncio
async def test_new_query_supersedes_pending_approval(make_app: Any) -> None:
    app = make_app("t-approve-1")
    r1 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-sup", "r1"),
        json_body={"query": "first"},
    )
    assert r1.sse()[-1]["payload"]["event_type"] == "chat.ask_user_question"

    r2 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-sup", "r2"),
        json_body={"query": "second"},
    )
    prompt2 = r2.sse()[-1]["payload"]
    assert prompt2["event_type"] == "chat.ask_user_question"
    assert prompt2["request_id"] != r1.sse()[-1]["payload"]["request_id"]

    r3 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-sup", "r3"),
        json_body=_answer_body("s-sup", prompt2, "allow_once"),
    )
    assert r3.sse()[-1]["payload"]["event_type"] == "chat.final"


@pytest.mark.asyncio
async def test_a_steer_request_while_a_turn_is_suspended_is_answered_as_a_new_message(
    make_app: Any,
) -> None:
    """挂起等待审批时会话锁是放开的，插话没有可以并入的那一轮。

    这时的插话请求与普通新消息一样取代挂起的那一轮：不回 ``runtime.accepted``，
    新一轮照常发出审批请求。
    """
    app = make_app("t-approve-1")
    r1 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-sup-steer", "r1"),
        json_body={"query": "first"},
    )
    assert r1.sse()[-1]["payload"]["event_type"] == "chat.ask_user_question"

    r2 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-sup-steer", "r2"),
        json_body={"query": "second", "input_mode": "steer"},
    )
    frames = r2.sse()
    assert all(frame["payload"]["event_type"] != "runtime.accepted" for frame in frames)
    prompt2 = frames[-1]["payload"]
    assert prompt2["event_type"] == "chat.ask_user_question"
    assert prompt2["request_id"] != r1.sse()[-1]["payload"]["request_id"]


@pytest.mark.asyncio
async def test_tool_args_redaction(make_app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_API_TOKEN", LEAK)
    app = make_app("t-approve-leak")
    r1 = await request(
        app,
        "POST",
        "/api/v1/chat/completions",
        headers=_headers("s-leak", "r1"),
        json_body={"query": "write"},
    )
    prompt = r1.sse()[-1]["payload"]
    assert LEAK not in str(prompt)


@pytest.mark.asyncio
async def test_bridge_timeout_denies() -> None:
    bridge = SessionInteractionBridge(default_timeout=0.05)
    req = ToolApprovalRequest(
        request_id="apr-timeout",
        tool_name="Write",
        deadline_at=time.time() + 0.05,
    )
    resp = await bridge.handle(req)
    assert isinstance(resp, ToolApprovalResponse)
    assert resp.decision is ApprovalDecision.DENY
    assert resp.reason == "approval timed out"
    assert bridge.pending is None
