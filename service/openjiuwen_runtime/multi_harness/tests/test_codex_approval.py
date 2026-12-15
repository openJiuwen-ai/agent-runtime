"""Codex app-server 适配器的控制通道：harness 实际写给 codex 的是什么。

这里不接真的 codex。假 app-server（:mod:`.fake_codex_appserver`）驱动的是**真实的**
:class:`~..providers.codex.harness.CodexHarness`：它发出审批请求之后，和真 codex 一样停下来
等答复，并把收到的每一条消息记进日志。所以下面断言的不是 harness 的内部状态，而是宿主
作出某个决定之后，harness 写给 codex 的那几行 JSON。

为什么要这样测：宿主内部的决定叫 allow / deny，codex 新协议的审批答复却是 accept / decline。
之前适配器把宿主的词原样发了出去，codex 读不懂——卡片上点了"允许"，命令也不执行。
答复取值的对照表见 :func:`~..providers.codex.options.build_approval_response`。
"""

from __future__ import annotations

import asyncio
import json
import stat
import sys
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from ..app.interaction_bridge import SessionInteractionBridge
from ..contract import (
    ApprovalDecision,
    HarnessContext,
    HarnessInput,
    HostCapability,
    InteractionRequest,
    InteractionResponse,
    ItemEvent,
    ItemPhase,
    TerminationKind,
    ToolApprovalRequest,
    ToolApprovalResponse,
    TurnEvent,
    TurnPhase,
    TurnResult,
    TurnStatus,
)
from ..contract.errors import ProtocolError
from ..contract.events import DiagnosticEvent
from ..providers.codex import CodexConfig, CodexHarness
from ..providers.codex import harness as harness_module
from ..providers.codex.mapping import is_approval_request, is_control_request
from ..providers.codex.options import build_approval_response, build_refusal_response
from .fake_codex_appserver import THREAD_ID

# --------------------------------------------------------------------------
# 方法名（Codex 0.175.0 导出的协议定义）
# --------------------------------------------------------------------------

#: 审批：客户端声明了 experimentalApi 之后 codex 发的这一套。
NEW_COMMAND = "item/commandExecution/requestApproval"
NEW_FILE = "item/fileChange/requestApproval"
#: 审批：旧协议。
LEGACY_COMMAND = "execCommandApproval"
LEGACY_PATCH = "applyPatchApproval"

#: 不是审批、但同样要客户端答复的四类请求，以及"不授予 / 没有答案 / 不接受 / 调用失败"的写法。
REFUSALS = [
    ("item/permissions/requestApproval", {"permissions": {"fileSystem": None, "network": None}}),
    ("item/tool/requestUserInput", {"answers": {}}),
    ("mcpServer/elicitation/request", {"action": "decline"}),
    (
        "item/tool/call",
        {"success": False, "errorMessage": "dynamic tools are not supported by this host"},
    ),
]

# --------------------------------------------------------------------------
# 答复的构造：宿主的决定 → codex 认得的词
# --------------------------------------------------------------------------

#: (宿主的决定, 新协议的词, 旧协议的词)。
DECISION_WORDS = [
    (ApprovalDecision.ALLOW, "accept", "approved"),
    (ApprovalDecision.ALLOW_FOR_SESSION, "acceptForSession", "approved_for_session"),
    (ApprovalDecision.DENY, "decline", {"denied": {"rejection": "denied by host policy"}}),
    (ApprovalDecision.ABORT, "cancel", "abort"),
]


@pytest.mark.parametrize("decision,new_word,legacy_word", DECISION_WORDS)
def test_host_decision_is_translated_into_the_words_of_each_protocol(
    decision: ApprovalDecision, new_word: Any, legacy_word: Any
) -> None:
    for method, word in (
        (NEW_COMMAND, new_word),
        (NEW_FILE, new_word),
        (LEGACY_COMMAND, legacy_word),
        (LEGACY_PATCH, legacy_word),
    ):
        assert build_approval_response(7, decision, method=method) == {
            "jsonrpc": "2.0", "id": 7, "result": {"decision": word}
        }


def test_a_rejection_reason_is_only_sent_where_the_protocol_has_a_field_for_it() -> None:
    new = build_approval_response(
        7, ApprovalDecision.DENY, method=NEW_COMMAND, reason="blocked by policy"
    )
    # 新协议的拒绝没有放原因的字段，答复里只有 decline。
    assert new["result"] == {"decision": "decline"}

    legacy = build_approval_response(
        7, ApprovalDecision.DENY, method=LEGACY_COMMAND, reason="blocked by policy"
    )
    # 旧协议的拒绝是一个对象，原因放在里面；外面同样包着 decision。
    assert legacy["result"] == {"decision": {"denied": {"rejection": "blocked by policy"}}}

    # 旧协议规定拒绝必须带原因：宿主没给也得补一句，否则这条答复不合法。
    silent = build_approval_response(7, ApprovalDecision.DENY, method=LEGACY_PATCH)
    assert silent["result"]["decision"]["denied"]["rejection"]


def test_an_unknown_decision_or_method_is_an_error_rather_than_a_wrong_answer() -> None:
    with pytest.raises(ProtocolError):
        build_approval_response(7, "maybe", method=NEW_COMMAND)
    with pytest.raises(ProtocolError):
        build_approval_response(7, ApprovalDecision.ALLOW, method="item/tool/call")
    with pytest.raises(ProtocolError):
        build_refusal_response(7, method=NEW_COMMAND)


@pytest.mark.parametrize("method,result", REFUSALS)
def test_requests_the_host_cannot_answer_get_the_refusal_shape_of_their_method(
    method: str, result: dict[str, Any]
) -> None:
    assert build_refusal_response("req-1", method=method) == {
        "jsonrpc": "2.0", "id": "req-1", "result": result
    }


def test_only_approval_requests_are_forwarded_to_the_host_as_approvals() -> None:
    assert is_approval_request({"id": 1, "method": NEW_COMMAND})
    assert is_approval_request({"id": 1, "method": LEGACY_PATCH})
    for method, _ in REFUSALS:
        assert not is_approval_request({"id": 1, "method": method})
        assert is_control_request({"id": 1, "method": method})
    # 别的 ServerRequest（登录流程里的）和 notification 都不用这个适配器答复。
    assert not is_control_request({"id": 1, "method": "account/chatgptAuthTokens/refresh"})
    assert not is_control_request({"method": "turn/completed"})

# --------------------------------------------------------------------------
# 用假 app-server 驱动真实的 CodexHarness
# --------------------------------------------------------------------------

HELLO = "echo hello"
LIST = "ls -la"


def command_approval(method: str, item_id: str, command: str) -> dict[str, Any]:
    """一次命令执行审批。新旧协议的 params 不同，这里各按各的定义构造。"""
    if method == LEGACY_COMMAND:
        params = {"callId": "call-" + item_id, "command": command, "cwd": "/workspace",
                  "parsedCmd": command.split()}
    else:
        params = {"itemId": item_id, "threadId": THREAD_ID, "command": command, "cwd": "/workspace",
                  "reason": "Run " + command, "startedAtMs": 1}
    return {"ask": {"method": method, "params": params}}


def command_ran(item_id: str, command: str) -> list[dict[str, Any]]:
    """审批通过之后 codex 吐出的消息：命令开始、命令结束、一句收尾的话。"""
    item = {"type": "commandExecution", "id": item_id, "command": command, "cwd": "/workspace"}
    return [
        {"emit": {"method": "item/started", "params": {"threadId": THREAD_ID,
                                                        "item": {**item, "status": "inProgress"}}}},
        {"emit": {"method": "item/completed", "params": {"threadId": THREAD_ID,
                                                          "item": {**item, "status": "completed",
                                                                   "exitCode": 0,
                                                                   "aggregatedOutput": "hello"}}}},
        {"emit": {"method": "item/completed", "params": {"threadId": THREAD_ID,
                                                          "item": {"type": "agentMessage",
                                                                   "id": "message-1",
                                                                   "text": "I ran the command."}}}},
    ]


def turn_ended(status: str) -> dict[str, Any]:
    turn = {"id": "turn-fake-1", "status": status}
    return {"emit": {"method": "turn/completed", "params": {"threadId": THREAD_ID, "turn": turn}}}


ONE_COMMAND = [command_approval(NEW_COMMAND, "item-1", HELLO), *command_ran("item-1", HELLO)]
ONE_LIST_COMMAND = [command_approval(NEW_COMMAND, "item-2", LIST), *command_ran("item-2", LIST)]
TWO_COMMANDS = [*ONE_COMMAND, *ONE_LIST_COMMAND]


@pytest.fixture
def fake_codex(tmp_path: Path) -> Path:
    script = Path(__file__).with_name("fake_codex_appserver.py")
    launcher = tmp_path / "codex"
    launcher.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -I "{script}" "$@"\n', encoding="utf-8"
    )
    launcher.chmod(launcher.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return launcher


def make_harness(
    cli: Path, tmp_path: Path, turns: dict[str, list[dict[str, Any]]], *, interrupt: str = "wait"
) -> CodexHarness:
    env = {
        "FAKE_TURNS": json.dumps(turns),
        "FAKE_LOG": str(tmp_path / "traffic.jsonl"),
        "FAKE_INTERRUPT": interrupt,
    }
    return CodexHarness(CodexConfig(cli_path=str(cli), env=env))


def make_context(**kwargs: Any) -> HarnessContext:
    defaults: dict[str, Any] = {
        "agent_id": "coder",
        "host_session_id": "s-7",
        "system_prompt": "你是一个编码助手。",
        "host_capabilities": frozenset({HostCapability.TOOL_APPROVAL}),
    }
    defaults.update(kwargs)
    return HarnessContext(**defaults)


class RecordingHost:
    """宿主的审批通道：记下收到的审批请求，按给定的决定答复。"""

    def __init__(self, decision: ApprovalDecision, reason: str | None = None) -> None:
        self.decision = decision
        self.reason = reason
        self.requests: list[InteractionRequest] = []

    async def handle(self, request: InteractionRequest) -> InteractionResponse:
        self.requests.append(request)
        assert isinstance(request, ToolApprovalRequest)
        return ToolApprovalResponse(
            request_id=request.request_id, decision=self.decision, reason=self.reason
        )

    async def cancel(self, request_id: str, *, reason: Any) -> None:
        return None


class Traffic:
    """假 codex 记下的消息流。"""

    def __init__(self, tmp_path: Path) -> None:
        self._path = tmp_path / "traffic.jsonl"

    def _records(self) -> list[dict[str, Any]]:
        if not self._path.exists():
            return []
        records = []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                continue  # 最后一行可能还没写完
        return records

    def sent(self) -> list[dict[str, Any]]:
        """harness 写给 codex 的消息，按先后。"""
        return [record["msg"] for record in self._records() if record["dir"] == "rx"]

    def asks(self) -> list[dict[str, Any]]:
        """codex 发出的、要客户端答复的 ServerRequest，按先后。"""
        return [
            record["msg"]
            for record in self._records()
            if record["dir"] == "tx" and "method" in record["msg"] and "id" in record["msg"]
        ]

    def answers_to(self, ask: dict[str, Any]) -> list[dict[str, Any]]:
        """harness 对某个 ServerRequest 写回的消息。"""
        return [msg for msg in self.sent() if msg.get("id") == ask["id"] and "method" not in msg]


async def run_one_turn(harness: CodexHarness, text: str) -> list[Any]:
    await harness.send(HarnessInput(text=text))
    events: list[Any] = []
    cursor = harness.events()
    async for event in cursor:
        events.append(event)
        if isinstance(event.payload, TurnEvent) and event.payload.phase in (
            TurnPhase.FINISHED, TurnPhase.ABORTED, TurnPhase.FAILED
        ):
            break
    await cursor.aclose()
    return events


def terminal_of(events: list[Any]) -> TurnResult:
    return [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][
        0
    ].payload.result


async def until(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the harness did not reach the expected point in time"
        await asyncio.sleep(0.01)


async def wait_for_stderr(harness: CodexHarness, marker: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    proc = harness._proc  # noqa: SLF001 - 测试观察子进程的 stderr
    assert proc is not None
    while marker not in proc.stderr_tail():
        assert time.monotonic() < deadline, f"stderr 里一直没有 {marker!r}"
        await asyncio.sleep(0.01)


def diagnostics_of(events: list[Any]) -> list[DiagnosticEvent]:
    return [e.payload for e in events if isinstance(e.payload, DiagnosticEvent)]


def answering(ask: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ask["id"], "result": result}


# --------------------------------------------------------------------------
# 审批：宿主的决定 → codex 收到的答复
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_allow_once_reaches_codex_as_accept(fake_codex: Path, tmp_path: Path) -> None:
    host = RecordingHost(ApprovalDecision.ALLOW)
    harness = make_harness(fake_codex, tmp_path, {"print hello": ONE_COMMAND})
    await harness.start(make_context(interactions=host))
    traffic = Traffic(tmp_path)
    events = await run_one_turn(harness, "print hello")

    [ask] = traffic.asks()
    assert traffic.answers_to(ask) == [answering(ask, {"decision": "accept"})]

    # 宿主看到的是 codex 问的那条命令。
    [request] = host.requests
    assert isinstance(request, ToolApprovalRequest)
    assert request.tool_name == "bash"
    assert request.arguments == {"command": HELLO}
    assert request.title == "Run " + HELLO

    # 命令执行了，这一轮正常结束。
    phases = [
        (e.payload.item_id, e.payload.phase) for e in events if isinstance(e.payload, ItemEvent)
    ]
    assert phases == [("item-1", ItemPhase.STARTED), ("item-1", ItemPhase.COMPLETED)]
    assert terminal_of(events).status is TurnStatus.COMPLETED

    # 顺带核对记录是忠实的：握手原样到达，系统提示里的中文也没有走样。
    initialize = [m for m in traffic.sent() if m.get("method") == "initialize"][0]
    # 客户端声明了 experimentalApi，codex 因此发的是新协议——答复必须用新协议的词。
    assert initialize["params"]["capabilities"] == {
        "experimentalApi": True, "requiredHumanApproval": True
    }
    thread_start = [m for m in traffic.sent() if m.get("method") == "thread/start"][0]
    assert thread_start["params"]["baseInstructions"] == "你是一个编码助手。"
    await harness.stop()


@pytest.mark.asyncio
async def test_reject_reaches_codex_as_decline_and_the_turn_goes_on(
    fake_codex: Path, tmp_path: Path
) -> None:
    host = RecordingHost(ApprovalDecision.DENY, reason="blocked by policy")
    harness = make_harness(fake_codex, tmp_path, {"print hello": ONE_COMMAND})
    await harness.start(make_context(interactions=host))
    traffic = Traffic(tmp_path)
    events = await run_one_turn(harness, "print hello")

    [ask] = traffic.asks()
    # 新协议的拒绝没有放原因的字段，答复里只有 decline。
    assert traffic.answers_to(ask) == [answering(ask, {"decision": "decline"})]
    assert len(host.requests) == 1
    # 拒绝之后这一轮由模型接着往下走，不是卡住，也不是中止。
    assert terminal_of(events).status is TurnStatus.COMPLETED
    await harness.stop()


@pytest.mark.asyncio
async def test_allow_for_session_is_remembered_and_later_commands_are_not_asked_again(
    fake_codex: Path, tmp_path: Path
) -> None:
    host = RecordingHost(ApprovalDecision.ALLOW_FOR_SESSION)
    harness = make_harness(fake_codex, tmp_path, {"two commands": TWO_COMMANDS})
    await harness.start(make_context(interactions=host))
    traffic = Traffic(tmp_path)
    events = await run_one_turn(harness, "two commands")

    first, second = traffic.asks()
    assert traffic.answers_to(first) == [answering(first, {"decision": "acceptForSession"})]
    # 第二条命令不再问宿主，直接放行。
    assert traffic.answers_to(second) == [answering(second, {"decision": "accept"})]
    assert len(host.requests) == 1
    assert terminal_of(events).status is TurnStatus.COMPLETED
    await harness.stop()


@pytest.mark.asyncio
async def test_a_card_that_nobody_answers_becomes_a_decline(
    fake_codex: Path, tmp_path: Path
) -> None:
    """线上宿主（SessionInteractionBridge）等不到答复时按超时拒绝；codex 收到的应当是 decline。"""
    bridge = SessionInteractionBridge(default_timeout=0.05)
    harness = make_harness(fake_codex, tmp_path, {"print hello": ONE_COMMAND})
    await harness.start(make_context(interactions=bridge))
    traffic = Traffic(tmp_path)
    events = await run_one_turn(harness, "print hello")

    [ask] = traffic.asks()
    assert traffic.answers_to(ask) == [answering(ask, {"decision": "decline"})]
    assert terminal_of(events).status is TurnStatus.COMPLETED
    await harness.stop()


@pytest.mark.asyncio
async def test_without_an_approval_channel_codex_gets_a_decline(
    fake_codex: Path, tmp_path: Path
) -> None:
    """宿主没装审批通道时必须拒绝。

    默认放行等于让 codex 绕过宿主的全部权限治理。
    """
    harness = make_harness(fake_codex, tmp_path, {"print hello": ONE_COMMAND})
    await harness.start(make_context(host_capabilities=frozenset(), interactions=None))
    traffic = Traffic(tmp_path)
    events = await run_one_turn(harness, "print hello")

    [ask] = traffic.asks()
    assert traffic.answers_to(ask) == [answering(ask, {"decision": "decline"})]
    assert terminal_of(events).status is TurnStatus.COMPLETED
    await harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decision,word,status",
    [
        (ApprovalDecision.ALLOW, "approved", TurnStatus.COMPLETED),
        (ApprovalDecision.ALLOW_FOR_SESSION, "approved_for_session", TurnStatus.COMPLETED),
        (
            ApprovalDecision.DENY,
            {"denied": {"rejection": "blocked by policy"}},
            TurnStatus.COMPLETED,
        ),
        (ApprovalDecision.ABORT, "abort", TurnStatus.INTERRUPTED),
    ],
)
async def test_legacy_approval_requests_are_answered_with_the_legacy_words(
    fake_codex: Path, tmp_path: Path, decision: ApprovalDecision, word: Any, status: TurnStatus
) -> None:
    host = RecordingHost(decision, reason="blocked by policy")
    turns = {"print hello": [command_approval(LEGACY_COMMAND, "item-1", HELLO),
                             *command_ran("item-1", HELLO)]}
    harness = make_harness(fake_codex, tmp_path, turns)
    await harness.start(make_context(interactions=host))
    traffic = Traffic(tmp_path)
    events = await run_one_turn(harness, "print hello")

    [ask] = traffic.asks()
    assert traffic.answers_to(ask) == [answering(ask, {"decision": word})]
    assert terminal_of(events).status is status
    await harness.stop()

# --------------------------------------------------------------------------
# 停止：卡片挂着的时候用户点了停止
# --------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("interrupt", ["wait", "end"])
async def test_stopping_while_a_card_is_pending_tells_codex_to_cancel(
    fake_codex: Path, tmp_path: Path, interrupt: str
) -> None:
    """宿主的桥接把被停止的那一轮里待答的审批结成"中止"（SessionInteractionBridge.cancel）。

    codex 收到的必须是 cancel：它让这一轮立刻以 interrupted 收尾。中断之后不再补发第二个
    turn/interrupt——那一轮这时可能已经结束，codex 对多余中断的错误响应会留在管道里，
    被下一轮当成自己的第一帧读走。``interrupt`` 是假 codex 对中断的两种可能反应，两种下
    结果都应当一样。
    """
    bridge = SessionInteractionBridge()
    turns = {"print hello": ONE_COMMAND, "list files": ONE_LIST_COMMAND}
    harness = make_harness(fake_codex, tmp_path, turns, interrupt=interrupt)
    await harness.start(make_context(interactions=bridge))
    traffic = Traffic(tmp_path)

    task = asyncio.ensure_future(run_one_turn(harness, "print hello"))
    await until(lambda: bridge.pending is not None)
    await harness.abort()
    events = await asyncio.wait_for(task, timeout=5)

    [ask] = traffic.asks()
    [cancel] = traffic.answers_to(ask)
    assert cancel == answering(ask, {"decision": "cancel"})
    sent = traffic.sent()
    assert not any(m.get("method") == "turn/interrupt" for m in sent[sent.index(cancel) + 1 :])
    result = terminal_of(events)
    assert result.status is TurnStatus.INTERRUPTED
    assert result.termination.kind is TerminationKind.USER_ABORT

    # 停止之后同一个会话还能接着用：没有残留的消息把下一轮搅乱。
    task = asyncio.ensure_future(run_one_turn(harness, "list files"))
    await until(lambda: bridge.pending is not None)
    assert bridge.resolve(
        request_id=bridge.pending.request.request_id, decision=ApprovalDecision.ALLOW
    )
    second = await asyncio.wait_for(task, timeout=5)
    assert terminal_of(second).status is TurnStatus.COMPLETED
    phases = [
        (e.payload.item_id, e.payload.phase) for e in second if isinstance(e.payload, ItemEvent)
    ]
    assert phases == [("item-2", ItemPhase.STARTED), ("item-2", ItemPhase.COMPLETED)]
    assert not diagnostics_of(second)
    await harness.stop()


@pytest.mark.asyncio
async def test_after_a_stop_no_further_approval_cards_are_raised(
    fake_codex: Path, tmp_path: Path
) -> None:
    """用户点了停止之后，codex 才吐出的审批请求不再转给宿主——那会在停止之后又冒出一张卡片。"""
    bridge = SessionInteractionBridge()
    turns = {
        "print hello": [
            {"hold": True},
            command_approval(NEW_COMMAND, "item-1", HELLO),
            turn_ended("interrupted"),
        ]
    }
    harness = make_harness(fake_codex, tmp_path, turns)
    await harness.start(make_context(interactions=bridge))
    traffic = Traffic(tmp_path)

    task = asyncio.ensure_future(run_one_turn(harness, "print hello"))
    await wait_for_stderr(harness, "FAKE-HOLDING")
    await until(lambda: harness._turn_id is not None)  # noqa: SLF001 - 等 harness 读到 turn/started
    await harness.abort()
    # 停止已经发出；codex 这时才来问审批。
    await harness._proc.send({"release": True})  # noqa: SLF001
    events = await asyncio.wait_for(task, timeout=5)

    [ask] = traffic.asks()
    assert traffic.answers_to(ask) == [answering(ask, {"decision": "decline"})]
    assert bridge.pending is None
    assert terminal_of(events).status is TurnStatus.INTERRUPTED
    await harness.stop()

# --------------------------------------------------------------------------
# 宿主回答不了的请求
# --------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("method,result", REFUSALS)
async def test_requests_the_host_cannot_answer_are_refused_without_an_approval_card(
    fake_codex: Path, tmp_path: Path, method: str, result: dict[str, Any]
) -> None:
    host = RecordingHost(ApprovalDecision.ALLOW)
    question = [{"ask": {"method": method, "params": {}}}, *command_ran("item-1", HELLO)]
    harness = make_harness(fake_codex, tmp_path, {"print hello": question})
    await harness.start(make_context(interactions=host))
    traffic = Traffic(tmp_path)
    events = await run_one_turn(harness, "print hello")

    [ask] = traffic.asks()
    # 审批卡片回答不了这几类请求，所以不弹卡片，直接回绝；codex 得到答复，这一轮继续。
    assert host.requests == []
    assert traffic.answers_to(ask) == [answering(ask, result)]
    assert any(method in d.message for d in diagnostics_of(events))
    assert terminal_of(events).status is TurnStatus.COMPLETED
    await harness.stop()

# --------------------------------------------------------------------------
# 上一轮遗留下来、还没答复的请求
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_requests_left_over_by_an_aborted_turn_are_refused_before_the_next_turn(
    fake_codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """codex 不理会中断时：宽限期一过就按中断结算；下一轮开始前先把它后来才吐出的请求回绝。

    不回的后果很具体：codex 一直等这几条答复，下一轮也就卡住了。
    """
    monkeypatch.setattr(harness_module, "ABORT_GRACE_SECONDS", 0.2)
    late_command = {"method": NEW_COMMAND, "id": 501,
                    "params": {"itemId": "item-late", "command": "rm -rf /tmp/x",
                               "threadId": THREAD_ID, "cwd": "/workspace"}}
    late_question = {"method": "item/tool/requestUserInput", "id": 502, "params": {"questions": []}}
    turns = {
        "first": [{"hold": True}, {"emit": late_command}, {"emit": late_question},
                  turn_ended("interrupted")],
        "second": command_ran("item-1", HELLO)[-1:],
    }
    harness = make_harness(fake_codex, tmp_path, turns)
    await harness.start(make_context(host_capabilities=frozenset()))
    traffic = Traffic(tmp_path)

    task = asyncio.ensure_future(run_one_turn(harness, "first"))
    await wait_for_stderr(harness, "FAKE-HOLDING")
    await until(lambda: harness._turn_id is not None)  # noqa: SLF001 - 等 harness 读到 turn/started
    await harness.abort()
    events = await asyncio.wait_for(task, timeout=5)
    assert terminal_of(events).status is TurnStatus.INTERRUPTED
    assert traffic.asks() == []

    # 这家 codex 现在才把被中断那一轮剩下的消息吐出来。
    await harness._proc.send({"release": True})  # noqa: SLF001
    await until(lambda: len(traffic.asks()) == 2)

    second = await run_one_turn(harness, "second")
    assert terminal_of(second).status is TurnStatus.COMPLETED

    [leftover_command, leftover_question] = traffic.asks()
    assert traffic.answers_to(leftover_command) == [
        answering(late_command, {"decision": "decline"})
    ]
    assert traffic.answers_to(leftover_question) == [answering(late_question, {"answers": {}})]
    # 回绝发生在下一轮开始之前。
    sent = traffic.sent()
    second_start = [m for m in sent if m.get("method") == "turn/start"][1]
    assert sent.index(traffic.answers_to(leftover_question)[0]) < sent.index(second_start)
    await harness.stop()
