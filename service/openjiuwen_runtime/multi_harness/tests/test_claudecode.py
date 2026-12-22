"""Claude Code 适配器：用**真实抓包帧**回放的确定性测试。

这里的帧全部来自对 Claude Code 2.1.332 的实际抓包（见 `mapping` 模块文档），不是
手编的。假 CLI（:mod:`.fake_claude_cli`）把这些帧按序吐出来，于是测试既确定、又
不需要网络和凭据；控制通道（审批、中断、续跑失败）的行为也是照抓包结果模拟的。

真机联调另见 ``test_claudecode_live.py``（需显式开启）。
"""

from __future__ import annotations

import asyncio
import json
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from ..contract import (
    ApprovalDecision,
    CancelReason,
    DeliveryMode,
    Capability,
    Checkpoint,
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
    ResumePolicy,
    TerminationKind,
    ToolApprovalRequest,
    ToolApprovalResponse,
    TurnEvent,
    TurnPhase,
    TurnResult,
    TurnStatus,
)
from ..providers.claudecode import CARD, ClaudeCodeConfig, ClaudeCodeHarness, ClaudeCodeProvider
from ..providers.claudecode import harness as harness_module
from ..providers.claudecode.mapping import apply_frame, resume_not_found, result_to_outcome
from ..providers.claudecode.options import build_argv, build_env, derive_session_id, mcp_config_payload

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

#: 助手消息起始帧里的消息头（抓包验证过的形状）。
_MESSAGE_HEAD = {
    "model": "claude-opus-5", "id": "msg_02", "type": "message", "role": "assistant",
    "content": [],
    "usage": {"input_tokens": 4, "cache_creation_input_tokens": 0,
              "cache_read_input_tokens": 36100, "output_tokens": 1},
}

#: 一条"思考 + 文字"的消息（抓包轮廓）。要点：``assistant`` 帧是**每个内容块发一条**的，
#: 帧里只有一个块、下标恒为 0；而文字块在流式阶段的下标是 1。
THINKING_TEXT_TURN = [
    INIT,
    STATUS,
    {"type": "stream_event", "event": {"type": "message_start", "message": _MESSAGE_HEAD}},
    {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "thinking", "thinking": ""}}},
    {"type": "system", "subtype": "thinking_tokens", "thinking_tokens": 3},
    {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "thinking_delta", "thinking": "先想"}}},
    {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "thinking_delta", "thinking": "一想"}}},
    {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "signature_delta", "signature": "abc="}}},
    {"type": "assistant", "message": {"role": "assistant",
                                      "content": [{"type": "thinking", "thinking": "先想一想"}]}},
    {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
    {"type": "stream_event", "event": {"type": "content_block_start", "index": 1,
                                       "content_block": {"type": "text", "text": ""}}},
    {"type": "stream_event", "event": {"type": "content_block_delta", "index": 1,
                                       "delta": {"type": "text_delta", "text": "你好"}}},
    {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "你好"}]}},
    {"type": "stream_event", "event": {"type": "content_block_stop", "index": 1}},
    {"type": "stream_event", "event": {"type": "message_stop"}},
    {**TEXT_TURN[-1], "result": "你好"},
]

#: 工具调用之后的那条助手消息。帧类型与字段沿用抓包验证过的形状。
SECOND_MESSAGE = [
    {"type": "stream_event", "event": {"type": "message_start", "message": _MESSAGE_HEAD}},
    {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "text", "text": ""}}},
    {"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "text_delta", "text": "The command ran."}}},
    {"type": "assistant", "message": {"role": "assistant",
                                      "content": [{"type": "text", "text": "The command ran."}]}},
    {"type": "stream_event", "event": {"type": "content_block_stop", "index": 0}},
    {"type": "stream_event", "event": {"type": "message_stop"}},
]

#: 一轮里有两条助手消息：文字 → 工具调用 → 文字。CLI 的 result 只带最后一段。
MULTI_MESSAGE_TURN = TOOL_TURN[:-1] + SECOND_MESSAGE + [
    {**TOOL_TURN[-1], "result": "The command ran."},
]

#: 被中断的那一轮的终态帧（抓包原文，去掉了与断言无关的统计字段）。
INTERRUPTED_RESULT = {
    "type": "result",
    "subtype": "error_during_execution",
    "is_error": True,
    "num_turns": 2,
    "duration_ms": 31849,
    "stop_reason": None,
    "terminal_reason": "aborted_streaming",
    "permission_denials": [],
    "errors": ["[ede_diagnostic] result_type=user last_content_type=n/a stop_reason=null"],
    "session_id": SESSION,
    "usage": {"input_tokens": 0, "cache_creation_input_tokens": 0,
              "cache_read_input_tokens": 0, "output_tokens": 0,
              "output_tokens_details": {"thinking_tokens": 0}},
}

#: 审批请求帧（抓包原文）。
APPROVAL_REQUEST = {
    "type": "control_request",
    "request_id": "952da75c-4a4b-44ec-8d0d-30774b75f539",
    "request": {
        "subtype": "can_use_tool",
        "tool_name": "Bash",
        "display_name": "Bash",
        "input": {"command": "touch ./x.txt", "description": "Create empty file x.txt"},
        "description": "Create empty file x.txt",
        "decision_reason_type": "rule",
        "decision_reason_rule_source": "flagSettings",
        "server_policy_ask_only": False,
        "tool_use_id": "call_78a35b392ecf4934ba246a0a",
    },
}


# --------------------------------------------------------------------------
# 夹具与辅助
# --------------------------------------------------------------------------

@pytest.fixture
def fake_cli(tmp_path: Path) -> Path:
    script = Path(__file__).with_name("fake_claude_cli.py")
    launcher = tmp_path / "claude"
    launcher.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -I "{script}" "$@"\n', encoding="utf-8"
    )
    launcher.chmod(launcher.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return launcher


def make_harness(
    cli: Path,
    frames: list[dict[str, Any]] | None = None,
    *,
    turns: list[list[dict[str, Any]]] | None = None,
    control_after: int = -1,
    interrupt: str = "",
    resume_fails: bool = False,
    **config_kwargs: Any,
) -> ClaudeCodeHarness:
    env = {"FAKE_CONTROL_AFTER": str(control_after)}
    if turns is not None:
        env["FAKE_TURNS"] = json.dumps(turns)
    else:
        env["FAKE_FRAMES"] = json.dumps(frames or [])
    if interrupt:
        env["FAKE_INTERRUPT"] = interrupt
    if resume_fails:
        env["FAKE_RESUME_FAILS"] = "1"
    config = ClaudeCodeConfig(cli_path=str(cli), env=env, **config_kwargs)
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


def resumed_context(session_id: str) -> HarnessContext:
    checkpoint = Checkpoint(
        provider="claudecode", agent_id="code-reviewer", host_session_id="s-42",
        checkpoint_id="cp-1", sequence=1, data={"provider_session_id": session_id},
    )
    return make_context(
        host_capabilities=frozenset(), checkpoint=checkpoint,
        resume_policy=ResumePolicy.RESUME_IF_AVAILABLE,
    )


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


def terminal_of(events: list[Any]) -> TurnResult:
    return [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][
        0
    ].payload.result


def argv_of(harness: ClaudeCodeHarness) -> list[str]:
    return list(harness._proc._argv)  # noqa: SLF001 - 测试断言内部状态


async def wait_for_stderr(harness: ClaudeCodeHarness, marker: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while marker not in harness._proc.stderr_tail():  # noqa: SLF001
        assert time.monotonic() < deadline, f"stderr 里一直没出现 {marker!r}"
        await asyncio.sleep(0.01)


async def wait_for_answer(harness: ClaudeCodeHarness, fragment: str, timeout: float = 5.0) -> None:
    """等累加器累计到这段回答。

    伪 steer 的边界断言要先确认插话前的文本已经入了账，否则边界落点取决于
    读循环的进度，断言会抖。
    """
    deadline = time.monotonic() + timeout
    while True:
        acc = harness._active_acc  # noqa: SLF001
        if acc is not None and fragment in acc.answer_text():
            return
        assert time.monotonic() < deadline, f"回答迟迟没有累计到 {fragment!r}"
        await asyncio.sleep(0.01)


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


def test_default_permission_mode_requires_approval() -> None:
    """默认必须是需要审批的模式——绕过治理应当是部署方的显式决定。"""
    assert ClaudeCodeConfig().permission_mode == "manual"
    argv = build_argv(ClaudeCodeConfig())
    index = argv.index("--permission-mode")
    assert argv[index:index + 2] == ["--permission-mode", "manual"]


def test_host_approval_is_handed_to_the_host_over_stdio() -> None:
    """已验证：``--permission-prompt-tool stdio`` 让 CLI 把权限请求发到标准输入输出上。"""
    argv = build_argv(ClaudeCodeConfig(), host_approval=True)
    assert ["--permission-prompt-tool", "stdio"] == argv[
        argv.index("--permission-prompt-tool"):argv.index("--permission-prompt-tool") + 2
    ]
    # 宿主答不了审批时不能加这个参数：加了却没人答，工具调用会一直挂着。
    assert "--permission-prompt-tool" not in build_argv(ClaudeCodeConfig())


def test_local_settings_are_not_loaded_by_default() -> None:
    """空串也必须出现在命令行上：CLI 把"没给"和"给了空串"区别对待，前者等于加载全部。"""
    argv = build_argv(ClaudeCodeConfig())
    assert ["--setting-sources", ""] == argv[
        argv.index("--setting-sources"):argv.index("--setting-sources") + 2
    ]
    narrow = build_argv(ClaudeCodeConfig(setting_sources=("project",)))
    assert ["--setting-sources", "project"] == narrow[
        narrow.index("--setting-sources"):narrow.index("--setting-sources") + 2
    ]
    with pytest.raises(ProtocolError):
        ClaudeCodeConfig(setting_sources=("elsewhere",))


#: 宿主经 ``--settings`` 交给 CLI 的权限设置。写死成字面量而不是引用常量：常量里拼错一个键，
#: 要靠这里发现。
WORKSPACE_SETTINGS_JSON = json.dumps({
    "permissions": {
        "blockReadsOutsideWorkingDirectories": True,
        "blockWritesOutsideWorkingDirectories": True,
    }
})


@pytest.mark.parametrize(
    "config",
    [
        ClaudeCodeConfig(),
        ClaudeCodeConfig(permission_mode="bypassPermissions"),
        ClaudeCodeConfig(setting_sources=("user",)),
    ],
)
def test_file_tools_are_confined_to_the_working_directory(config: ClaudeCodeConfig) -> None:
    """已验证（2.1.332，manual 和 bypassPermissions 两种模式）：这两个开关让 Read、Write 直接拒绝工作目录之外的路径。

    工作目录就是租户目录，别的租户的目录都在它外面。这是宿主定的边界，
    权限模式、配置来源、宿主能不能答审批都不该影响它，所以命令行上什么时候都得有，且只有一份。
    """
    for argv in (build_argv(config), build_argv(config, host_approval=True, session_id="sid-1")):
        assert argv.count("--settings") == 1
        assert argv[argv.index("--settings") + 1] == WORKSPACE_SETTINGS_JSON


def test_child_env_drops_platform_credentials_but_keeps_the_model_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """宿主环境里带着整个平台的口令，只能把这家调模型用的交给 CLI。"""
    credentials = ("GATEWAY_DB_PASSWORD", "OBS_SECRET_KEY", "MARIADB_ROOT_PASSWORD", "NPM_TOKEN")
    for name in credentials:
        monkeypatch.setenv(name, f"value-of-{name}")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "model-token")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/cfg")

    env = build_env(ClaudeCodeConfig(), {})

    assert not set(credentials) & env.keys()
    assert env["ANTHROPIC_AUTH_TOKEN"] == "model-token"
    assert env["PATH"] and env["CLAUDE_CONFIG_DIR"] == "/cfg"
    # 部署方在配置里点名要传的不拦。
    explicit = build_env(ClaudeCodeConfig(env={"NPM_TOKEN": "for-this-tenant"}), {})
    assert explicit["NPM_TOKEN"] == "for-this-tenant"
    # 配置里的令牌盖过继承来的。
    assert build_env(ClaudeCodeConfig(api_key="configured"), {})["ANTHROPIC_AUTH_TOKEN"] == "configured"


@pytest.mark.asyncio
async def test_started_process_carries_the_boundary_and_no_credentials(
    fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """走到真进程这一步再看一眼：命令行和环境变量确实是上面两条拼出来的。"""
    monkeypatch.setenv("GATEWAY_DB_PASSWORD", "db-secret")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "model-token")
    harness = make_harness(fake_cli, TEXT_TURN)
    await harness.start(make_context())

    argv = argv_of(harness)
    assert argv.count("--settings") == 1
    assert argv[argv.index("--settings") + 1] == WORKSPACE_SETTINGS_JSON
    child_env = harness._proc._env  # noqa: SLF001 - 测试断言内部状态
    assert "GATEWAY_DB_PASSWORD" not in child_env
    assert child_env["ANTHROPIC_AUTH_TOKEN"] == "model-token"
    await harness.stop()


@pytest.mark.asyncio
async def test_started_process_runs_in_the_tenant_working_directory_itself(
    fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """子进程的工作目录就是租户目录本身，不是它下面按会话分出来的子目录。

    ``--settings`` 挡的是工作目录之外。工作目录一旦缩成单个会话的 ``work/``，新会话的
    文件工具就读不到同一个租户在上一个会话里写的文件。所以这一家不按会话分任务目录，
    不追加可写目录，也不往系统提示后面加产物引导。
    """
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "model-token")
    tenant_dir = tmp_path / "claude_tenant"
    tenant_dir.mkdir()
    prompt = "你是代码审查专家。"
    harness = make_harness(fake_cli, TEXT_TURN)
    await harness.start(make_context(cwd=str(tenant_dir), system_prompt=prompt))

    assert harness._proc._cwd == str(tenant_dir)  # noqa: SLF001 - 测试断言内部状态
    argv = argv_of(harness)
    assert argv[argv.index("--append-system-prompt") + 1] == prompt
    assert "--add-dir" not in argv
    assert harness._proc._env["CLAUDE_CONFIG_DIR"] == str(tenant_dir / ".claude-home")  # noqa: SLF001
    for name in ("projects", ".task-registry"):
        assert not (tenant_dir / name).exists()
    await harness.stop()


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


def test_config_from_mapping_accepts_json_shapes() -> None:
    """部署时配置来自环境变量里的一段 JSON：列表要能变元组。"""
    config = ClaudeCodeConfig.from_mapping({
        "permission_mode": "default",
        "setting_sources": [],
        "allowed_tools": ["Read", "Grep"],
    })
    assert config.permission_mode == "default"
    assert config.setting_sources == ()
    assert config.allowed_tools == ("Read", "Grep")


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


def test_interrupted_turn_is_recognised_even_though_the_frame_says_error() -> None:
    """已验证：被中断的一轮 is_error 也是 true。必须先判中断，否则点"停止"会看到报错。"""
    outcome, detail = result_to_outcome(INTERRUPTED_RESULT)
    assert outcome == "interrupted"
    assert detail["kind"] is TerminationKind.USER_ABORT


def test_resume_not_found_is_told_apart_from_other_failures() -> None:
    assert resume_not_found("No conversation found with session ID: abc\n")
    assert not resume_not_found("some other failure")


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

    result = terminal_of(events)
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

    result = terminal_of(events)
    assert result.status is TurnStatus.COMPLETED
    assert result.usage.cached_input_tokens == 36086
    await harness.stop()


@pytest.mark.asyncio
async def test_thinking_then_text_is_shown_once(fake_cli: Path) -> None:
    """已验证的帧形状：``assistant`` 帧每个内容块一条，帧内下标恒为 0。

    按帧内下标去对流式块的话，文字块（流式下标 1）会被当成新的一块，整段回答在界面
    上显示两遍。这是真机上最常见的一种回答形态（模型先思考再答）。
    """
    harness = make_harness(fake_cli, THINKING_TEXT_TURN)
    await harness.start(make_context(host_capabilities=frozenset()))
    events = await run_one_turn(harness)

    def streamed(channel: OutputChannel) -> str:
        return "".join(
            e.payload.text for e in events
            if isinstance(e.payload, OutputEvent) and e.payload.channel is channel
        )

    assert streamed(OutputChannel.ANSWER) == "你好"
    assert streamed(OutputChannel.REASONING) == "先想一想"
    assert terminal_of(events).messages[0].blocks[0].content == "你好"
    await harness.stop()


@pytest.mark.asyncio
async def test_text_around_a_tool_call_is_neither_duplicated_nor_lost(fake_cli: Path) -> None:
    """一轮里有两条助手消息时，前后两截文字都要在，且各出现一次。

    内容块下标在每条消息里都从 0 数起。编号不带消息序号的话，第二截会被累加器当成
    "厂商改写了第一截"，界面上重复显示；而收尾帧只带最后一段的话，第一截又会被冲掉。
    """
    harness = make_harness(fake_cli, MULTI_MESSAGE_TURN)
    await harness.start(make_context(host_capabilities=frozenset()))
    events = await run_one_turn(harness, "run echo")

    streamed = "".join(
        e.payload.text for e in events
        if isinstance(e.payload, OutputEvent) and e.payload.channel is OutputChannel.ANSWER
    )
    expected = "I'll run that.\n\nThe command ran."
    assert streamed == expected

    result = terminal_of(events)
    assert result.messages[0].blocks[0].content == expected
    assert result.provider_data["cli_result"] == "The command ran."
    await harness.stop()


@pytest.mark.asyncio
async def test_multiple_turns_reuse_one_process(fake_cli: Path) -> None:
    """已验证事实：CLI 跨轮存活。适配器不应当每轮重开子进程。"""
    harness = make_harness(fake_cli, turns=[TEXT_TURN, TEXT_TURN[1:]])
    await harness.start(make_context(host_capabilities=frozenset()))
    first_pid = harness._proc.pid  # noqa: SLF001 - 测试断言内部状态

    assert terminal_of(await run_one_turn(harness, "one")).status is TurnStatus.COMPLETED
    assert harness._proc.pid == first_pid  # noqa: SLF001

    assert terminal_of(await run_one_turn(harness, "two")).status is TurnStatus.COMPLETED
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
    harness = make_harness(fake_cli, TEXT_TURN)
    await harness.start(resumed_context(SESSION))

    argv = argv_of(harness)
    assert "--resume" in argv and SESSION in argv
    assert "--session-id" not in argv
    await harness.stop()


@pytest.mark.asyncio
async def test_require_resume_without_usable_checkpoint_fails_fast(fake_cli: Path) -> None:
    """要求续跑却给不出会话标识，必须在启动时就失败。

    否则会静默退化成"新开一个会话"，用户看到的是上下文凭空丢了。
    """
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


@pytest.mark.asyncio
async def test_resuming_a_missing_conversation_reopens_fresh(fake_cli: Path) -> None:
    """已验证：续一个不存在的会话，CLI 报错退出。不兜底的话这个会话从此每次都失败。"""
    harness = make_harness(fake_cli, TEXT_TURN, resume_fails=True)
    await harness.start(resumed_context("gone-1234"))

    events = await run_one_turn(harness)

    result = terminal_of(events)
    assert result.status is TurnStatus.COMPLETED
    # 新身份立刻落进检查点，下次进来续的就是这个新会话。
    assert harness.provider_session_id == SESSION
    checkpoint = await harness.export_checkpoint()
    assert checkpoint is not None and checkpoint.data["provider_session_id"] == SESSION
    assert harness._proc.alive  # noqa: SLF001
    await harness.stop()


@pytest.mark.asyncio
async def test_unrelated_crash_on_a_resumed_session_keeps_its_identity(fake_cli: Path) -> None:
    """不是因为"对话不存在"而退出的，不能借机丢掉一个还能续上的会话身份。"""
    harness = make_harness(fake_cli, TEXT_TURN[:5])
    await harness.start(resumed_context(SESSION))

    events = await run_one_turn(harness)

    assert terminal_of(events).status is TurnStatus.FAILED
    checkpoint = await harness.export_checkpoint()
    assert checkpoint is not None and checkpoint.data["provider_session_id"] == SESSION
    await harness.stop()


# --------------------------------------------------------------------------
# 控制通道：工具审批
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_approval_allow_round_trip(fake_cli: Path) -> None:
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
async def test_approval_request_carries_what_the_cli_asked(fake_cli: Path) -> None:
    """已验证的审批请求帧里带着 CLI 对这次调用的描述，应当原样交给宿主。"""
    host = RecordingHost(ApprovalDecision.DENY)
    harness = make_harness(fake_cli, TOOL_TURN, control_after=5)
    await harness.start(make_context(interactions=host))
    await run_one_turn(harness, "run echo")

    request = host.requests[0]
    assert isinstance(request, ToolApprovalRequest)
    assert request.call_id == "call-1"
    assert request.title == request.description == "Print hello"
    await harness.stop()


def test_mapping_accepts_the_captured_approval_frame() -> None:
    """抓到的审批请求帧要能被识别（字段名与适配器读取的一致）。"""
    from ..kit.accumulator import TurnAccumulator

    mapped = apply_frame(APPROVAL_REQUEST, TurnAccumulator("t-1"))
    assert mapped.control_request == APPROVAL_REQUEST
    request = mapped.control_request["request"]
    assert request["tool_name"] == "Bash" and request["tool_use_id"]
    assert request["description"] == "Create empty file x.txt"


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
# 控制通道：中断
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_abort_sends_an_interrupt_and_the_turn_ends_as_interrupted(fake_cli: Path) -> None:
    """已验证：中断是 stdin 上的 control_request(interrupt)，CLI 随即让这一轮以 result 收尾。"""
    harness = make_harness(
        fake_cli, turns=[TEXT_TURN[:-1] + [INTERRUPTED_RESULT]], interrupt="honor"
    )
    await harness.start(make_context(host_capabilities=frozenset()))
    task = asyncio.ensure_future(run_one_turn(harness))
    await wait_for_stderr(harness, "FAKE-READY")

    await harness.abort()
    events = await asyncio.wait_for(task, timeout=5)

    assert "FAKE-GOT-INTERRUPT" in harness._proc.stderr_tail()  # noqa: SLF001
    result = terminal_of(events)
    assert result.status is TurnStatus.INTERRUPTED
    assert result.termination.kind is TerminationKind.USER_ABORT
    # CLI 自己收了尾，没有留下需要下一轮排干的残余帧。
    assert harness._stale is False  # noqa: SLF001
    await harness.stop()


@pytest.mark.asyncio
async def test_abort_gives_up_after_the_grace_period_and_drains_before_the_next_turn(
    fake_cli: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI 不理会中断时：宽限期一过就按中断结算；下一轮开始前先把它迟到的终态帧排干。

    不排干的后果很具体：那个迟到的 result 会被当成本轮的终态，本轮会瞬间"结束"。
    """
    monkeypatch.setattr(harness_module, "ABORT_GRACE_SECONDS", 0.2)
    harness = make_harness(
        fake_cli,
        turns=[TEXT_TURN[:-1] + [INTERRUPTED_RESULT], TEXT_TURN[1:]],
        interrupt="ignore",
    )
    await harness.start(make_context(host_capabilities=frozenset()))
    task = asyncio.ensure_future(run_one_turn(harness))
    await wait_for_stderr(harness, "FAKE-READY")

    await harness.abort()
    events = await asyncio.wait_for(task, timeout=5)

    assert "FAKE-GOT-INTERRUPT" in harness._proc.stderr_tail()  # noqa: SLF001
    assert terminal_of(events).status is TurnStatus.INTERRUPTED
    assert harness._stale is True  # noqa: SLF001

    # 这家 CLI 现在才把被中断那一轮的终态帧吐出来。
    await harness._proc.send({"release": True})  # noqa: SLF001
    await wait_for_stderr(harness, "FAKE-RELEASED")

    second = terminal_of(await run_one_turn(harness, "again"))
    assert second.status is TurnStatus.COMPLETED
    assert harness._stale is False  # noqa: SLF001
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

    assert terminal_of(events).status is TurnStatus.FAILED
    assert terminal_of(events).error.category == "provider_crash"
    await harness.stop()


def test_card_declares_the_capabilities_that_were_verified() -> None:
    """卡片不能声明没验证过的能力——声明了宿主就会去调，调了就会炸。"""
    assert CARD.supports(Capability.PERSISTENT_SESSION)  # 抓包验证：跨轮存活
    assert CARD.supports(Capability.CHECKPOINT)
    assert CARD.supports(Capability.GRACEFUL_ABORT)  # 抓包验证：带内中断
    # 没有验证过强制中止的通道，所以不声明
    # 伪 steer：CLI 不支持带内插话，用"先停再发"模拟（_steer 里给当前轮标记
    # 输入边界并中断，回执 steer_merged=False，插话由宿主按普通新消息重新提交）。
    # 声明 STEER 是为了让 chat_service 走 steer 分支、基类 send(STEER) 在 _steer
    # 返回后 emit InputEvent 让插话进气泡。
    assert CARD.supports(Capability.STEER)
    assert not CARD.supports(Capability.FORCE_ABORT)
    assert CARD.resource_profile.subprocesses == 1


@pytest.mark.asyncio
async def test_pseudosteer_interrupts_the_current_turn_and_leaves_the_steer_to_the_host(fake_cli: Path) -> None:
    """steer on claudecode is a pseudo-steer: the CLI cannot take inline input,
    so _steer marks the input boundary on the running turn and interrupts it.
    The receipt must report steer_merged=False, and the harness must NOT queue
    the steer text itself: the host registers it as a follow-up and the PARENT
    request submits it after this turn settles, so the reply keeps streaming on
    the parent request's SSE (the frontend only renders the parent stream).
    The interrupted turn's event stream must carry an InputEvent
    (chat.input_received), and its interrupted final must not repeat the
    pre-steer answer.
    """
    # turn 1: a text turn whose last frame is the interrupted result (honors interrupt)
    # turn 2: the host re-submits the steer text as a fresh turn (a normal text turn)
    harness = make_harness(
        fake_cli,
        turns=[TEXT_TURN[:-1] + [INTERRUPTED_RESULT], TEXT_TURN[1:]],
        interrupt="honor",
    )
    await harness.start(make_context(host_capabilities=frozenset()))

    # start the first turn and wait until the fake CLI is ready. By that point the
    # CLI has already streamed the text frames and holds before the terminal frame.
    first_task = asyncio.ensure_future(run_one_turn(harness, "original task"))
    await wait_for_stderr(harness, "FAKE-READY")
    # make sure the pre-steer text has been applied to the accumulator before the
    # steer fires, so the boundary deterministically excludes it
    await wait_for_answer(harness, "OK")

    receipt = await harness.send(
        HarnessInput(text="steer text", request_id="req_steer"), mode=DeliveryMode.STEER
    )
    assert receipt.steer_merged is False

    # the first turn should now be interrupted by the steer
    first_events = await asyncio.wait_for(first_task, timeout=5)
    assert "FAKE-GOT-INTERRUPT" in harness._proc.stderr_tail()  # noqa: SLF001
    result = terminal_of(first_events)
    assert result.status is TurnStatus.INTERRUPTED
    assert result.termination.kind is TerminationKind.USER_ABORT

    # the current turn must carry an InputEvent for the steer text
    input_events = [
        e for e in first_events
        if hasattr(e.payload, "input_request_id") and e.payload.input_request_id == "req_steer"
    ]
    assert input_events, "the interrupted turns event stream must carry an InputEvent for the steer"

    # the boundary was marked at the steer: the pre-steer answer ("OK") must not
    # be repeated in the interrupted final, and nothing was answered after it
    assert result.messages == ()

    # the harness must not have queued the steer text itself; wait for the
    # interrupted turn to fully settle, then verify the pipeline is empty
    deadline = time.monotonic() + 2
    while harness._active is not None or not harness._queue.empty():  # noqa: SLF001
        assert time.monotonic() < deadline, "the interrupted turn did not settle"
        await asyncio.sleep(0.01)

    # the host re-submits the steer text as a normal turn; it completes
    second_events = await asyncio.wait_for(run_one_turn(harness), timeout=5)
    assert terminal_of(second_events).status is TurnStatus.COMPLETED
    await harness.stop()

