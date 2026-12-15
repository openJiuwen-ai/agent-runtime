"""假 codex app-server：按脚本回放 JSON-RPC 消息，供确定性测试使用。

用法和 :mod:`.fake_claude_cli` 一样：测试写一个启动器指向本脚本，把启动器路径填进
``CodexConfig.cli_path``，harness 就像驱动真 codex 一样驱动本脚本。脚本不联网，只做三件事：

1. 应答握手（initialize → thread/start / thread/resume），收到 turn/start 后按脚本吐出这一轮的消息；
2. 脚本里的 ``ask`` 步骤照真实 codex 的做法：发出一个 ServerRequest（审批等）后**停下来等
   客户端的 response**，收到之前不再吐任何消息。所以这一轮不会自己往下走，
   harness 写来什么，测试都能在它继续之前看到；
3. 把 stdin 上收到的每一条消息、自己吐出的每一条消息都记进 ``FAKE_LOG`` 指向的文件，
   一行一条（``{"dir": "rx" | "tx", "msg": …}``）。测试核对的是这份记录，不是 harness 的内部状态。

消息的形状按 Codex 0.175.0 导出的协议定义（``codex app-server generate-json-schema``）构造，
字段名与适配器读取的一致。审批答复的语义也照协议：答复是 cancel（旧协议 abort）时，
这一轮立刻以 interrupted 收尾。

环境变量（全部由测试设置）：

===========================  ====================================================================
``FAKE_TURNS``               JSON 对象：键是这一轮的用户输入原文，值是这一轮的步骤列表
``FAKE_LOG``                 消息记录文件；不设则不记录
``FAKE_INTERRUPT``          收到 turn/interrupt 时的反应，见下表
===========================  ====================================================================

``FAKE_INTERRUPT`` 的取值（默认 ``wait``）::

    wait    回一个成功的 response，然后该等什么还等什么（等审批答复、等 release）
    end     回一个成功的 response，并立刻让这一轮以 interrupted 收尾

步骤的写法::

    {"emit": <一帧>}                       原样吐出
    {"ask": {"method": …, "params": …}}    发一个 ServerRequest，等客户端答复后再继续
    {"hold": true}                         停在这里，直到客户端发来 {"release": true}

一轮的步骤跑完后，除非脚本已经吐过终态帧，脚本补一个 turn/completed（completed）。
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, TextIO

#: 假 app-server 的会话标识。thread/start 和 thread/resume 都回它。
THREAD_ID = "th-fake-0001"

#: 终态帧的方法名（与适配器的 is_turn_terminal 一致）。
_TERMINAL_METHODS = ("turn/completed", "turn/failed")


class _Fake:
    def __init__(self, stdin: TextIO) -> None:
        self._stdin = stdin
        self._turns: dict[str, Any] = json.loads(os.environ.get("FAKE_TURNS", "{}"))
        self._log_path = os.environ.get("FAKE_LOG", "")
        self._on_interrupt = os.environ.get("FAKE_INTERRUPT", "wait")
        self._ask_seq = 0
        self._turn_seq = 0
        #: 进行中的轮次标识；None 表示没有进行中的轮次。
        self._turn: str | None = None
        #: 当前这一轮是否已经吐过终态帧。
        self._ended = False

    # ------------------------------------------------------------------ 记录与输出

    def _log(self, direction: str, msg: Any) -> None:
        if self._log_path:
            with open(self._log_path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"dir": direction, "msg": msg}, ensure_ascii=False) + "\n")

    def _emit(self, frame: dict[str, Any]) -> None:
        self._log("tx", frame)
        sys.stdout.write(json.dumps(frame) + "\n")
        sys.stdout.flush()

    def _reply(self, request_id: Any, result: dict[str, Any]) -> None:
        self._emit({"jsonrpc": "2.0", "id": request_id, "result": result})

    def _reply_error(self, request_id: Any, message: str) -> None:
        error = {"code": -32000, "message": message}
        self._emit({"jsonrpc": "2.0", "id": request_id, "error": error})

    def _read(self) -> dict[str, Any] | None:
        """读一条客户端消息。stdin 关了返回 None。"""
        line = self._stdin.readline()
        if not line:
            return None
        try:
            frame = json.loads(line)
        except ValueError:
            return {}
        self._log("rx", frame)
        return frame

    # ------------------------------------------------------------------ 轮次

    def _end_turn(self, status: str) -> None:
        self._emit(
            {
                "method": "turn/completed",
                "params": {"threadId": THREAD_ID, "turn": {"id": self._turn, "status": status}},
            }
        )
        self._turn = None
        self._ended = True

    def _interrupt(self, request: dict[str, Any]) -> None:
        if self._turn is None:
            self._reply_error(request.get("id"), "no active turn for thread " + THREAD_ID)
            return
        self._reply(request.get("id"), {})
        if self._on_interrupt == "end":
            self._end_turn("interrupted")

    def _start_turn(self, request: dict[str, Any]) -> None:
        self._turn_seq += 1
        self._turn = "turn-fake-%d" % self._turn_seq
        self._ended = False
        params = request.get("params") or {}
        inputs = params.get("input") or [{}]
        text = str((inputs[0] if isinstance(inputs[0], dict) else {}).get("text") or "")
        self._emit(
            {
                "method": "turn/started",
                "params": {"threadId": THREAD_ID, "turn": {"id": self._turn}},
            }
        )
        self._reply(request.get("id"), {"turn": {"id": self._turn}})
        steps = self._turns.get(text)
        if steps is None:
            # 没有脚本的轮次立刻失败，并且把原因写到 stderr：忘了写脚本的测试应当看得见原因，
            # 而不是一直挂着。
            sys.stderr.write("fake codex: no script for the turn %r\n" % text)
            sys.stderr.flush()
            self._emit(
                {
                    "method": "turn/failed",
                    "params": {
                        "threadId": THREAD_ID,
                        "turn": {"id": self._turn},
                        "error": {"message": "fake codex: no script for this turn"},
                    },
                }
            )
            self._turn = None
            return
        self._run_script(steps)

    def _run_script(self, steps: list[dict[str, Any]]) -> None:
        for step in steps:
            if "ask" in step:
                if not self._ask(step["ask"]):
                    return
            elif step.get("hold"):
                if self._hold():
                    return
            else:
                self._emit(step["emit"])
                if step["emit"].get("method") in _TERMINAL_METHODS:
                    self._turn = None
                    self._ended = True
                    return
        if not self._ended:
            self._end_turn("completed")

    def _ask(self, ask: dict[str, Any]) -> bool:
        """发一个 ServerRequest，等客户端答复。

        Returns:
            这一轮是否还在进行。stdin 关了，或者答复让这一轮收尾了，返回 False。
        """
        self._ask_seq += 1
        ask_id = 900 + self._ask_seq
        self._emit({"method": ask["method"], "id": ask_id, "params": ask.get("params") or {}})
        answer = self._wait_for(lambda frame: frame.get("id") == ask_id and "method" not in frame)
        if answer is None:
            raise EOFError
        if self._ended:
            # 等答复期间这一轮已经被中断收尾（FAKE_INTERRUPT=end）。
            return False
        # 协议语义：审批答复是 cancel（旧协议 abort）时，这一轮立刻以 interrupted 收尾。
        result = answer.get("result")
        decision = result.get("decision") if isinstance(result, dict) else None
        if decision in ("cancel", "abort"):
            self._end_turn("interrupted")
            return False
        return True

    def _wait_for(self, done) -> dict[str, Any] | None:
        """一直读到 ``done(frame)`` 为真，返回那一帧；期间照常处理中断等其他消息。

        stdin 关了返回 None。
        """
        while True:
            frame = self._read()
            if frame is None:
                return None
            if done(frame):
                return frame
            self._dispatch(frame)

    def _hold(self) -> bool:
        """停住，直到客户端发来 ``{"release": true}``；期间收到的中断照 FAKE_INTERRUPT 处理。

        Returns:
            这一轮是否已经被中断收尾（FAKE_INTERRUPT=end）。stdin 关了抛 EOFError。
        """
        sys.stderr.write("FAKE-HOLDING\n")
        sys.stderr.flush()
        while True:
            frame = self._read()
            if frame is None:
                raise EOFError
            if frame.get("release"):
                return False
            self._dispatch(frame)
            if self._ended:
                return True

    # ------------------------------------------------------------------ 客户端请求

    def _dispatch(self, frame: dict[str, Any] | None) -> bool:
        """处理一条客户端消息。stdin 关了返回 False。"""
        if frame is None:
            return False
        method = frame.get("method")
        request_id = frame.get("id")
        if method == "initialize":
            self._reply(request_id, {"userAgent": "fake-codex"})
        elif method in ("thread/start", "thread/resume"):
            self._reply(request_id, {"thread": {"id": THREAD_ID}})
        elif method == "turn/start":
            self._start_turn(frame)
        elif method == "turn/interrupt":
            self._interrupt(frame)
        elif method == "turn/steer":
            self._reply(request_id, {})
        elif method is not None:
            self._reply_error(request_id, "fake codex: unknown method %s" % method)
        # response（客户端对某个 ServerRequest 的答复）在这里出现，说明它所答复的请求已经
        # 不用等了：忽略。
        return True


def main() -> int:
    # harness 写进来的是 UTF-8（系统提示里有中文），不随容器的 locale 变；显式指定，免得解码出错。
    sys.stdin.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    fake = _Fake(sys.stdin)
    try:
        while fake._dispatch(fake._read()):  # noqa: SLF001 - 脚本自己的入口
            pass
    except EOFError:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
