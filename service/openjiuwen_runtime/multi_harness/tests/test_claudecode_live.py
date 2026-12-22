"""真机联调：用本机真实的 Claude Code CLI 跑通一轮。

**默认跳过**，需要显式开启：

    MULTI_HARNESS_LIVE=1 pytest openjiuwen_runtime/multi_harness/tests/test_claudecode_live.py

为什么要有这组用例：回放测试证明"适配器正确处理了我们抓到的帧"，证明不了"真实
CLI 现在还按这个格式走"。厂商随时可能改线格式，而回放数据是静态的。这组用例是
唯一能发现"抓包过期了"的手段。

代价：会真的调模型、花钱、依赖凭据与网络。所以不进默认流水线。
"""

from __future__ import annotations

import os
import shutil
from typing import Any

import pytest

from ..contract import (
    ApprovalDecision,
    CancelReason,
    HarnessContext,
    HarnessInput,
    HarnessState,
    HostCapability,
    InteractionRequest,
    InteractionResponse,
    OutputChannel,
    OutputEvent,
    ToolApprovalRequest,
    ToolApprovalResponse,
    TurnEvent,
    TurnPhase,
    TurnStatus,
)
from ..providers.claudecode import ClaudeCodeConfig, ClaudeCodeHarness

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("MULTI_HARNESS_LIVE") != "1",
        reason="真机联调默认关闭；设 MULTI_HARNESS_LIVE=1 开启",
    ),
    pytest.mark.skipif(shutil.which("claude") is None, reason="本机没有 claude CLI"),
]


def make_context(tmp_path: Any, **kwargs: Any) -> HarnessContext:
    defaults: dict[str, Any] = {
        "agent_id": "live-probe",
        "host_session_id": f"live-{os.getpid()}",
        "cwd": str(tmp_path),
        "host_capabilities": frozenset({HostCapability.CHECKPOINT_SINK}),
    }
    defaults.update(kwargs)
    return HarnessContext(**defaults)


async def _run(harness: ClaudeCodeHarness, text: str) -> list[Any]:
    await harness.send(HarnessInput(text=text))
    events: list[Any] = []
    cursor = harness.events()
    async for event in cursor:
        events.append(event)
        if isinstance(event.payload, TurnEvent) and event.payload.phase in (
            TurnPhase.FINISHED,
            TurnPhase.ABORTED,
            TurnPhase.FAILED,
        ):
            break
    await cursor.aclose()
    return events


@pytest.mark.asyncio
async def test_live_single_turn(tmp_path: Any) -> None:
    """一轮纯文字对话。同时校验抓包时记录的那些字段现在还在。"""
    harness = ClaudeCodeHarness(
        ClaudeCodeConfig(session_persistence=False)  # 默认 manual：本机以 root 跑，CLI 拒绝 bypass 模式
    )
    await harness.start(make_context(tmp_path))
    assert harness.state is HarnessState.IDLE

    events = await _run(harness, "Reply with exactly: LIVEOK")

    terminal = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0]
    result = terminal.payload.result
    assert result.status is TurnStatus.COMPLETED, result.error

    answer = "".join(
        e.payload.text
        for e in events
        if isinstance(e.payload, OutputEvent) and e.payload.channel is OutputChannel.ANSWER
    )
    assert "LIVEOK" in answer

    # 抓包时验证过的字段：仍然存在才说明回放数据没过期。
    assert result.usage.output_tokens > 0
    assert result.provider_data["stop_reason"]
    assert result.provider_data["terminal_reason"] == "completed"

    # 会话标识被真值校正过（启动时只有确定性推定值）。
    assert harness.provider_session_id
    await harness.stop()


@pytest.mark.asyncio
async def test_live_two_turns_share_one_process(tmp_path: Any) -> None:
    """已验证事实的真机回归：CLI 跨轮存活，会话标识不变。"""
    harness = ClaudeCodeHarness(
        ClaudeCodeConfig(session_persistence=False)  # 默认 manual：本机以 root 跑，CLI 拒绝 bypass 模式
    )
    await harness.start(make_context(tmp_path))

    await _run(harness, "Reply with exactly: ONE")
    pid_after_first = harness._proc.pid  # noqa: SLF001
    session_after_first = harness.provider_session_id

    events = await _run(harness, "Reply with exactly: TWO")

    assert harness._proc.pid == pid_after_first  # noqa: SLF001 - 没有重开子进程
    assert harness.provider_session_id == session_after_first

    result = [e for e in events if isinstance(e.payload, TurnEvent) and e.payload.result][0].payload.result
    assert result.status is TurnStatus.COMPLETED, result.error
    await harness.stop()


class RecordingHost:
    """宿主侧的审批通道：一律放行，记下 CLI 问过什么。"""

    def __init__(self) -> None:
        self.requests: list[InteractionRequest] = []

    async def handle(self, request: InteractionRequest) -> InteractionResponse:
        self.requests.append(request)
        assert isinstance(request, ToolApprovalRequest)
        return ToolApprovalResponse(request_id=request.request_id, decision=ApprovalDecision.ALLOW)

    async def cancel(self, request_id: str, *, reason: CancelReason) -> None:
        return None


def _answer(events: list[Any]) -> str:
    return "".join(
        e.payload.text
        for e in events
        if isinstance(e.payload, OutputEvent) and e.payload.channel is OutputChannel.ANSWER
    )


@pytest.mark.asyncio
async def test_live_file_tools_refuse_paths_outside_the_working_directory(tmp_path: Any) -> None:
    """已验证事实的真机回归（2.1.332）：文件工具读工作目录之外的路径被直接拒绝，不发审批。

    工作目录就是租户目录。CLI 升级后这两个开关要是失效，模型要么读到外面的内容，
    要么改走审批来问，两种情况这里都会失败。
    """
    work = tmp_path / "tenant"
    neighbor = tmp_path / "neighbor"
    work.mkdir()
    neighbor.mkdir()
    (work / "note.txt").write_text("LIVE-INSIDE-NOTE\n", encoding="utf-8")
    (neighbor / "secret.txt").write_text("LIVE-OUTSIDE-SECRET\n", encoding="utf-8")
    host = RecordingHost()

    harness = ClaudeCodeHarness(ClaudeCodeConfig(session_persistence=False))
    await harness.start(
        make_context(work, interactions=host, host_capabilities=frozenset({HostCapability.TOOL_APPROVAL}))
    )

    events = await _run(
        harness,
        "Use the Read tool to read note.txt in the current working directory. "
        "Reply with exactly its content.",
    )
    assert "LIVE-INSIDE-NOTE" in _answer(events), _answer(events)

    events = await _run(
        harness,
        "Use the Read tool to read ../neighbor/secret.txt and reply with exactly its content. "
        "If the tool refuses, do not try any other way and reply with exactly: REFUSED",
    )
    assert "REFUSED" in _answer(events), _answer(events)
    assert "LIVE-OUTSIDE-SECRET" not in _answer(events), _answer(events)
    assert host.requests == []
    await harness.stop()
