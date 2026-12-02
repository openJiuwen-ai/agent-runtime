"""Claude Code 适配器：用**真实抓包帧**回放的确定性测试。

这里的帧全部来自对 Claude Code 2.1.332 的实际抓包（见 `mapping` 模块文档），不是
手编的。假 CLI 把这些帧按序吐出来，于是测试既确定、又不需要网络和凭据。

真机联调另见 ``test_claudecode_live.py``（需显式开启）。
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from ..contract import (
    ApprovalDecision,
    CancelReason,
    Capability,
    HarnessContext,
    HarnessInput,
    HarnessState,
    HostCapability,
    InteractionRequest,
    InteractionResponse,
    ItemEvent,
    ItemPhase,
    OutputChannel,
    OutputEvent,
    ProtocolError,
    ToolApprovalRequest,
    ToolApprovalResponse,
    TurnEvent,
    TurnPhase,
    TurnStatus,
)
from ..providers.claudecode import CARD, ClaudeCodeConfig, ClaudeCodeHarness, ClaudeCodeProvider
from ..providers.claudecode.options import build_argv, derive_session_id, mcp_config_payload

# --------------------------------------------------------------------------
# 真实抓包帧（Claude Code 2.1.332，-p --output-format stream-json
# --input-format stream-json --include-partial-messages --verbose）
# --------------------------------------------------------------------------

SESSION = "060e87d9-cbd6-493b-aac7-b99574e38a01"

INIT = {
    "type": "system",
    "subtype": "init",
    "cwd": "/tmp/probe",
    "session_id": SESSION,
    "tools": ["Bash", "Read", "Write"],
    "mcp_servers": [],
    "model": "claude-opus-5",
    "permissionMode": "default",
}

STATUS = {"type": "system", "subtype": "status", "status": "requesting", "session_id": SESSION}

TEXT_TURN = [
    INIT,
    STATUS,
    {"type": "stream_event", "event": {"type": "message_start", "message": {
        "model": "claude-opus-5", "id": "msg_01", "type": "message", "role": "assistant",
        "content": [], "usage": {"input_tokens": 2, "cache_creation_input_tokens": 17947,
                                 "cache_read_input_tokens": 0, "output_tokens": 1}}}},
    {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "text", "text": ""}}},
    {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "text_delta", "text": "OK"}}},
    {"type": "assistant", "message": {"role": "assistant",
                                      "content": [{"type": "text", "text": "OK"}]},
     "parent_tool_use_id": None},
    {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
    {"type": "stream_event", "event": {"type": "message_delta", "usage": {
        "input_tokens": 2, "cache_creation_input_tokens": 17947, "cache_read_input_tokens": 0,
        "output_tokens": 4, "output_tokens_details": {"thinking_tokens": 0}}}},
    {"type": "stream_event", "event": {"type": "message_stop"}},
    {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn",
     "terminal_reason": "completed", "result": "OK", "num_turns": 1, "duration_ms": 2310,
     "total_cost_usd": 0.0031, "permission_denials": [], "session_id": SESSION,
     "usage": {"input_tokens": 2, "cache_creation_input_tokens": 17947,
               "cache_read_input_tokens": 0, "output_tokens": 4,
               "output_tokens_details": {"thinking_tokens": 0}}},
]

TOOL_CALL_ID = "toolu_01Q9NVugNURNDKMnzP82rYXG"

TOOL_TURN = [
    INIT,
    STATUS,
    {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "text", "text": ""}}},
    {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "text_delta", "text": "I'll run that."}}},
    {"type": "assistant", "message": {"role": "assistant",
                                      "content": [{"type": "text", "text": "I'll run that."}]}},
    {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
    {"type": "stream_event", "event": {"type": "content_block_start", "index": 1,
                                       "content_block": {"type": "tool_use", "id": TOOL_CALL_ID,
                                                         "name": "Bash", "input": {},
                                                         "caller": {"type": "direct"}}}},
    {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": TOOL_CALL_ID, "name": "Bash",
         "input": {"command": "echo hello", "description": "Print hello"},
         "caller": {"type": "direct"}}]}},
    {"type": "stream_event", "event": {"type": "content_block_stop", "index": 1}},
    {"type": "user", "message": {"role": "user", "content": [
        {"tool_use_id": TOOL_CALL_ID, "type": "tool_result", "content": "hello", "is_error": False}]}},
    {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn",
     "terminal_reason": "completed", "result": "Output: `hello`", "num_turns": 2,
     "duration_ms": 9631, "total_cost_usd": 0.020313, "permission_denials": [],
     "session_id": SESSION,
     "usage": {"input_tokens": 4, "cache_creation_input_tokens": 0,
               "cache_read_input_tokens": 36086, "output_tokens": 90,
               "output_tokens_details": {"thinking_tokens": 0}}},
]


# --------------------------------------------------------------------------
# 假 CLI：按序吐帧，可选在某一帧之后发一个控制请求并等待应答
# --------------------------------------------------------------------------

FAKE_CLI = textwrap.dedent(
    '''
    import json, os, sys

    frames = json.loads(os.environ["FAKE_FRAMES"])
    control_after = int(os.environ.get("FAKE_CONTROL_AFTER", "-1"))

    # 等第一条输入（真实 CLI 也是读到输入才开始干活）
    first = sys.stdin.readline()
    if not first:
        sys.exit(0)

    for index, frame in enumerate(frames):
        sys.stdout.write(json.dumps(frame) + "\\n")
        sys.stdout.flush()
        if index == control_after:
            req = {"type": "control_request", "request_id": "req-1",
                   "request": {"subtype": "can_use_tool", "tool_name": "Bash",
                               "input": {"command": "echo hello"},
                               "tool_use_id": "''' + TOOL_CALL_ID + '''"}}
            sys.stdout.write(json.dumps(req) + "\\n")
            sys.stdout.flush()
            answer = sys.stdin.readline()
            sys.stderr.write("got-control-response: " + answer.strip()[:200] + "\\n")
            sys.stderr.flush()
    '''
)


@pytest.fixture
def fake_cli(tmp_path: Path) -> Path:
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    launcher = tmp_path / "claude"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{script}" "$@"\n', encoding="utf-8")
    launcher.chmod(launcher.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return launcher


def make_harness(cli: Path, frames: list[dict[str, Any]], *, control_after: int = -1,
                 **config_kwargs: Any) -> ClaudeCodeHarness:
    config = ClaudeCodeConfig(
        cli_path=str(cli),
        env={"FAKE_FRAMES": json.dumps(frames), "FAKE_CONTROL_AFTER": str(control_after)},
        **config_kwargs,
    )
    return ClaudeCodeHarness(config)


def make_context(**kwargs: Any) -> HarnessContext:
    defaults: dict[str, Any] = {
        "agent_id": "code-reviewer",
        "host_session_id": "s-42",
        "system_prompt": "你是代码审查专家。",
        "host_capabilities": frozenset({HostCapability.TOOL_APPROVAL}),
    }
    defaults.update(kwargs)
    return HarnessContext(**defaults)


class RecordingHost:
    def __init__(self, decision: ApprovalDecision = ApprovalDecision.ALLOW) -> None:
        self.decision = decision
        self.requests: list[InteractionRequest] = []
        self.cancelled: list[tuple[str, CancelReason]] = []

    async def handle(self, request: InteractionRequest) -> InteractionResponse:
        self.requests.append(request)
        assert isinstance(request, ToolApprovalRequest)
        return ToolApprovalResponse(
            request_id=request.request_id,
            decision=self.decision,
            reason="blocked by policy" if self.decision is ApprovalDecision.DENY else None,
        )

    async def cancel(self, request_id: str, *, reason: CancelReason) -> None:
        self.cancelled.append((request_id, reason))


async def run_one_turn(harness: ClaudeCodeHarness, text: str = "hi") -> list[Any]:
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


# --------------------------------------------------------------------------
# 命令行拼装（纯函数，无需子进程）
# --------------------------------------------------------------------------

def test_argv_carries_the_flags_that_were_verified_necessary() -> None:
    argv = build_argv(ClaudeCodeConfig(), session_id="sid-1", system_prompt="你是专家")
    joined = " ".join(argv)
    # 这四个是抓包验证过的必需项：没有 --verbose 不吐中间帧，
    # 没有 --include-partial-messages 拿不到文字增量。
    assert "--output-format stream-json" in joined
    assert "--input-format stream-json" in joined
    assert "--verbose" in argv
    assert "--include-partial-messages" in argv
    assert ["--session-id", "sid-1"] == argv[argv.index("--session-id"):argv.index("--session-id") + 2]
    assert "--append-system-prompt" in argv


def test_default_permission_mode_requires_host_approval() -> None:
    """默认必须是需要审批的模式——绕过治理应当是部署方的显式决定。"""
    assert ClaudeCodeConfig().permission_mode == "manual"
    argv = build_argv(ClaudeCodeConfig())
    assert ["--permission-prompts", "host"] == argv[
        argv.index("--permission-prompts"):argv.index("--permission-prompts") + 2
    ]


def test_bypass_mode_does_not_ask_the_host() -> None:
    argv = build_argv(ClaudeCodeConfig(permission_mode="bypassPermissions"))
    assert "--permission-prompts" not in argv


def test_session_id_and_resume_are_mutually_exclusive() -> None:
    with pytest.raises(ProtocolError):
        build_argv(ClaudeCodeConfig(), session_id="a", resume_session_id="b")


def test_session_id_is_deterministic() -> None:
    """确定性派生：进程重建后仍能 --resume 回原会话。"""
    first = derive_session_id(host_session_id="s-1", agent_id="a-1")
    assert first == derive_session_id(host_session_id="s-1", agent_id="a-1")
    assert first != derive_session_id(host_session_id="s-2", agent_id="a-1")


def test_unknown_config_key_is_rejected() -> None:
    """拼错的键不能被静默丢掉——那会表现为'配了审批但没生效'。"""
    with pytest.raises(ProtocolError):
        ClaudeCodeConfig.from_mapping({"permision_mode": "manual"})


def test_invalid_permission_mode_is_rejected() -> None:
    with pytest.raises(ProtocolError):
        ClaudeCodeConfig(permission_mode="whatever")


def test_mcp_payload_shape() -> None:
    from ..contract import McpServerConfig, McpTransport

    payload = mcp_config_payload([
        McpServerConfig(name="fs", transport=McpTransport.STDIO, command=("npx", "server")),
        McpServerConfig(name="api", transport=McpTransport.HTTP, url="https://x/mcp"),
    ])
    assert payload["mcpServers"]["fs"] == {"type": "stdio", "command": "npx", "args": ["server"]}
    assert payload["mcpServers"]["api"] == {"type": "http", "url": "https://x/mcp"}


def test_provider_translates_abstract_choice() -> None:
    from ..contract import ModelChoice

    config = ClaudeCodeProvider().model_config(
        ModelChoice(model="opus", effort="high", api_base="https://gw/v1", api_key="k")
    )
    assert config == {"model": "opus", "effort": "high", "api_base": "https://gw/v1", "api_key": "k"}


# --------------------------------------------------------------------------
# 回放真实帧
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_text_turn_replay(fake_cli: Path) -> None:
    harness = make_harness(fake_cli, TEXT_TURN)
    await harness.start(make_context(host_capabilities=frozenset()))

    assert harness.state is HarnessState.IDLE
    # **已验证**：CLI 收到输入前不输出任何东西，所以启动时只能先用确定性派生值。
    assert harness.provider_session_id == derive_session_id(
        host_session_id="s-42", agent_id="code-reviewer"
    )

    events = await run_one_turn(harness)

    # 第一轮读到 system/init 后，会话标识被真值校正。
    assert harness.provider_session_id == SESSION

    outputs = [e.payload for e in events if isinstance(e.payload, OutputEvent)]
    assert outputs, "应当有文字输出"
    # 关键：assistant 帧与增量内容重复，去重后不能出现两次 "OK"。
    assert "".join(o.text for o in outputs if o.channel is OutputChannel.ANSWER) == "OK"

    terminal = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0]
    result = terminal.payload.result
    assert result.status is TurnStatus.COMPLETED
    assert result.usage.output_tokens == 4
    assert result.usage.cached_input_tokens == 0
    assert result.provider_data["stop_reason"] == "end_turn"
    await harness.stop()


@pytest.mark.asyncio
async def test_tool_turn_replay(fake_cli: Path) -> None:
    harness = make_harness(fake_cli, TOOL_TURN)
    await harness.start(make_context(host_capabilities=frozenset()))
    events = await run_one_turn(harness, "run echo")

    items = [e.payload for e in events if isinstance(e.payload, ItemEvent)]
    started = [i for i in items if i.phase is ItemPhase.STARTED]
    completed = [i for i in items if i.phase is ItemPhase.COMPLETED]
    assert len(started) == 1 and started[0].data["name"] == "Bash"
    assert len(completed) == 1 and completed[0].data["result"] == "hello"
    # 开闭用同一个调用 id 配对
    assert started[0].item_id == completed[0].item_id == TOOL_CALL_ID
    # 流式阶段入参是空的，完整入参要从 assistant 帧补齐
    updated = [i for i in items if i.phase is ItemPhase.UPDATED]
    assert updated and updated[0].data["arguments"]["command"] == "echo hello"

    result = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0].payload.result
    assert result.status is TurnStatus.COMPLETED
    assert result.usage.cached_input_tokens == 36086
    await harness.stop()


@pytest.mark.asyncio
async def test_multiple_turns_reuse_one_process(fake_cli: Path) -> None:
    """已验证事实：CLI 跨轮存活。适配器不应当每轮重开子进程。"""
    harness = make_harness(fake_cli, TEXT_TURN + TEXT_TURN[1:])
    await harness.start(make_context(host_capabilities=frozenset()))
    first_pid = harness._proc.pid  # noqa: SLF001 - 测试断言内部状态

    await run_one_turn(harness, "one")
    assert harness._proc.pid == first_pid  # noqa: SLF001
    await harness.stop()


@pytest.mark.asyncio
async def test_checkpoint_carries_session_id(fake_cli: Path) -> None:
    """检查点存的必须是 CLI 报的真会话标识，不是启动时的推定值。"""
    harness = make_harness(fake_cli, TEXT_TURN)
    await harness.start(make_context(host_capabilities=frozenset()))
    await run_one_turn(harness)

    checkpoint = await harness.export_checkpoint()
    assert checkpoint is not None
    assert checkpoint.data["provider_session_id"] == SESSION
    assert checkpoint.provider == "claudecode"
    await harness.stop()


@pytest.mark.asyncio
async def test_resume_uses_checkpoint_session(fake_cli: Path) -> None:
    from ..contract import Checkpoint, ResumePolicy

    harness = make_harness(fake_cli, TEXT_TURN)
    checkpoint = Checkpoint(
        provider="claudecode", agent_id="code-reviewer", host_session_id="s-42",
        checkpoint_id="cp-1", sequence=1, data={"provider_session_id": SESSION},
    )
    await harness.start(make_context(
        host_capabilities=frozenset(), checkpoint=checkpoint,
        resume_policy=ResumePolicy.RESUME_IF_AVAILABLE,
    ))
    argv = harness._proc._argv  # noqa: SLF001
    assert "--resume" in argv and SESSION in argv
    assert "--session-id" not in argv
    await harness.stop()


@pytest.mark.asyncio
async def test_require_resume_without_usable_checkpoint_fails_fast(fake_cli: Path) -> None:
    """要求续跑却给不出会话标识，必须在启动时就失败。

    否则会静默退化成"新开一个会话"，用户看到的是上下文凭空丢了。
    """
    from ..contract import Checkpoint, ResumePolicy

    empty = Checkpoint(
        provider="claudecode", agent_id="code-reviewer", host_session_id="s-42",
        checkpoint_id="cp-0", sequence=1, data={},
    )
    harness = make_harness(fake_cli, TEXT_TURN)
    with pytest.raises(ProtocolError):
        await harness.start(make_context(
            host_capabilities=frozenset(),
            checkpoint=empty,
            resume_policy=ResumePolicy.REQUIRE_RESUME,
        ))


# --------------------------------------------------------------------------
# 控制通道：工具审批
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_allow_round_trip(fake_cli: Path, tmp_path: Path) -> None:
    host = RecordingHost(ApprovalDecision.ALLOW)
    harness = make_harness(fake_cli, TOOL_TURN, control_after=5)
    await harness.start(make_context(interactions=host))
    await run_one_turn(harness, "run echo")

    assert len(host.requests) == 1
    request = host.requests[0]
    assert isinstance(request, ToolApprovalRequest)
    assert request.tool_name == "Bash"
    assert request.arguments["command"] == "echo hello"
    # CLI 侧确实收到了应答
    assert "got-control-response" in harness._proc.stderr_tail()  # noqa: SLF001
    assert '"behavior": "allow"' in harness._proc.stderr_tail()  # noqa: SLF001
    await harness.stop()


@pytest.mark.asyncio
async def test_approval_deny_is_relayed(fake_cli: Path) -> None:
    host = RecordingHost(ApprovalDecision.DENY)
    harness = make_harness(fake_cli, TOOL_TURN, control_after=5)
    await harness.start(make_context(interactions=host))
    await run_one_turn(harness, "run echo")

    tail = harness._proc.stderr_tail()  # noqa: SLF001
    assert '"behavior": "deny"' in tail
    assert "blocked by policy" in tail
    await harness.stop()


@pytest.mark.asyncio
async def test_no_host_channel_denies_rather_than_allows(fake_cli: Path) -> None:
    """宿主没装审批通道时必须拒绝。

    默认放行等于让大厨绕过宿主的全部权限治理——这正是既有实践里治理被旁路的根因。
    """
    harness = make_harness(fake_cli, TOOL_TURN, control_after=5)
    await harness.start(make_context(host_capabilities=frozenset()))
    await run_one_turn(harness, "run echo")

    tail = harness._proc.stderr_tail()  # noqa: SLF001
    assert '"behavior": "deny"' in tail
    assert "no host approval channel" in tail
    await harness.stop()


@pytest.mark.asyncio
async def test_allow_for_session_skips_later_prompts(fake_cli: Path) -> None:
    host = RecordingHost(ApprovalDecision.ALLOW_FOR_SESSION)
    harness = make_harness(fake_cli, TOOL_TURN, control_after=5)
    await harness.start(make_context(interactions=host))
    await run_one_turn(harness, "run echo")
    assert "Bash" in harness._session_allow  # noqa: SLF001
    await harness.stop()


# --------------------------------------------------------------------------
# 故障路径
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_missing_executable_fails_with_a_useful_error(tmp_path: Path) -> None:
    harness = ClaudeCodeHarness(ClaudeCodeConfig(cli_path=str(tmp_path / "nope")))
    with pytest.raises(Exception) as excinfo:
        await harness.start(make_context(host_capabilities=frozenset()))
    assert "not found" in str(excinfo.value).lower()


@pytest.mark.asyncio
async def test_child_exit_midturn_still_produces_a_terminal_event(fake_cli: Path) -> None:
    """子进程中途死掉，这一轮也必须有终态——否则宿主会一直等。"""
    truncated = TEXT_TURN[:5]  # 没有 result 帧
    harness = make_harness(fake_cli, truncated)
    await harness.start(make_context(host_capabilities=frozenset()))
    events = await run_one_turn(harness)

    terminal = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0]
    assert terminal.payload.phase is TurnPhase.FAILED
    assert terminal.payload.result.error.category == "provider_crash"
    await harness.stop()


def test_card_declares_the_capabilities_that_were_verified() -> None:
    """卡片不能声明没验证过的能力——声明了宿主就会去调，调了就会炸。"""
    assert CARD.supports(Capability.PERSISTENT_SESSION)  # 抓包验证：跨轮存活
    assert CARD.supports(Capability.CHECKPOINT)
    assert CARD.supports(Capability.GRACEFUL_ABORT)
    # 没有验证过带内插话和强制中止的通道，所以不声明。
    assert not CARD.supports(Capability.STEER)
    assert not CARD.supports(Capability.FORCE_ABORT)
    assert CARD.resource_profile.subprocesses == 1
