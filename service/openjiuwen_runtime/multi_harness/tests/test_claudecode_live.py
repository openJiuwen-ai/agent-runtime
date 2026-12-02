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
    HarnessContext,
    HarnessInput,
    HarnessState,
    HostCapability,
    OutputChannel,
    OutputEvent,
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
    assert result.status is TurnStatus.COMPLETED
    await harness.stop()
