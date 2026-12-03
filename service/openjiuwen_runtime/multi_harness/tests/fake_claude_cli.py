"""假 Claude Code CLI：按脚本回放帧，供确定性测试使用。

回放的帧和控制通道的行为都来自对真实二进制（2.1.332）的抓包，所以这里的"假"只假在
不联网，协议行为是真的。

行为由环境变量控制（全部由测试设置）：

=====================  ==========================================================
``FAKE_TURNS``         要回放的帧，每个元素是一轮的帧列表
``FAKE_FRAMES``        单轮的简写
``FAKE_CONTROL_AFTER`` 第几帧之后发一个工具审批请求并等应答；``-1`` 表示不发
``FAKE_INTERRUPT``     收到中断请求时的反应，见 :func:`hold_for_interrupt`
``FAKE_RESUME_FAILS``  置位后，带 ``--resume`` 启动就模拟"要续的对话不存在"
=====================  ==========================================================
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, TextIO


def emit(frame: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(frame) + "\n")
    sys.stdout.flush()


def note(message: str) -> None:
    """往 stderr 记一笔，测试通过 stderr 尾部观察这里走到了哪一步。"""
    sys.stderr.write(message + "\n")
    sys.stderr.flush()


def hold_for_interrupt(stdin: TextIO, mode: str) -> bool:
    """停在终态帧之前，等 stdin 上的指令。

    Returns:
        是否继续把这一轮剩下的帧吐完。``False`` 表示 stdin 关了。
    """
    note("FAKE-READY")
    while True:
        line = stdin.readline()
        if not line:
            return False
        try:
            frame = json.loads(line)
        except json.JSONDecodeError:
            continue
        if frame.get("release"):
            note("FAKE-RELEASED")
            return True
        request = frame.get("request") or {}
        if frame.get("type") != "control_request" or request.get("subtype") != "interrupt":
            continue
        note("FAKE-GOT-INTERRUPT")
        if mode != "honor":
            continue
        emit({
            "type": "control_response",
            "response": {
                "subtype": "success",
                "request_id": frame.get("request_id"),
                "response": {"still_queued": []},
            },
        })
        return True


def run_turn(stdin: TextIO, frames: list[dict[str, Any]], control_after: int, interrupt: str) -> bool:
    hold_at = len(frames) - 1 if interrupt else -1
    for index, frame in enumerate(frames):
        if index == hold_at and not hold_for_interrupt(stdin, interrupt):
            return False
        emit(frame)
        if index == control_after:
            emit({
                "type": "control_request",
                "request_id": "req-1",
                # 抓包原文的形状（值换成了本脚本回放的那次调用）。
                "request": {
                    "subtype": "can_use_tool",
                    "tool_name": "Bash",
                    "display_name": "Bash",
                    "input": {"command": "echo hello", "description": "Print hello"},
                    "description": "Print hello",
                    "decision_reason_type": "rule",
                    "decision_reason_rule_source": "flagSettings",
                    "server_policy_ask_only": False,
                    "tool_use_id": "call-1",
                },
            })
            answer = stdin.readline()
            note("got-control-response: " + answer.strip()[:200])
    return True


def main() -> int:
    argv = sys.argv[1:]

    # 已验证的真实行为：续一个不存在的会话，CLI 吐一个出错的 result 帧，
    # 把原因写在 stderr 上，以 1 退出。
    if os.environ.get("FAKE_RESUME_FAILS") and "--resume" in argv:
        resume_id = argv[argv.index("--resume") + 1]
        emit({
            "type": "result",
            "subtype": "error_during_execution",
            "is_error": True,
            "num_turns": 0,
            "duration_ms": 0,
            "stop_reason": None,
            "session_id": resume_id,
            "permission_denials": [],
        })
        note(f"No conversation found with session ID: {resume_id}")
        return 1

    if "FAKE_TURNS" in os.environ:
        turns = json.loads(os.environ["FAKE_TURNS"])
    else:
        turns = [json.loads(os.environ["FAKE_FRAMES"])]
    control_after = int(os.environ.get("FAKE_CONTROL_AFTER", "-1"))
    interrupt = os.environ.get("FAKE_INTERRUPT", "")

    first = True
    while turns:
        # 已验证：真实 CLI 读到第一条输入才开始输出，所以这里也先等输入。
        if not sys.stdin.readline():
            return 0
        # "停下来等中断"只作用于第一轮：测试关心的是被中断的那一轮，后面的轮次正常回放。
        if not run_turn(sys.stdin, turns.pop(0), control_after, interrupt if first else ""):
            return 0
        first = False
    return 0


if __name__ == "__main__":
    sys.exit(main())
