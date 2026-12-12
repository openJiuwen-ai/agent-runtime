"""Codex 适配器：三个钩子 + 中断。

和 claudecode 的根本差异（决定了本模块的形状）：

- **一次性进程模型**：codex exec 每轮跑完退出。``_open_session`` 不拉进程，
  只做准备；``_execute_turn`` 每轮拉一个新进程；``_close_session`` 无进程可关。
  续跑靠 ``codex exec resume <thread_id>``，不是 ``--resume`` 参数。
- **prompt 走 stdin**：已验证（Codex 0.175.0）：非 TTY 环境下 codex exec 忽略
  命令行位置参数，改从 stdin 读 prompt（打印 "Reading additional input from
  stdin..."）。所以 prompt 写到子进程 stdin 后立即关闭，命令行只放 flag。
  这意味着不需要 ``NdjsonProcess`` 的双向通信——codex 是单向的：写一次 stdin，
  关 stdin，读 stdout 直到 EOF。
- **无 stdin 控制通道**：codex exec 不接收 stdin 上的控制帧。审批由 config 的
  ``approval_policy`` 控制（默认 ``never``），中断只能 terminate 进程。
  所以不需要 claudecode 的 ``_handle_control_request`` / 宽限期 / 残余帧排干。
- **thread_id 由 codex 生成**：不像 claude 可以 ``--session-id`` 指定新会话 id。
  ``_open_session`` 返回 None（或 checkpoint 里的 thread_id），第一轮从
  ``thread.started`` 事件取真值，存检查点。
- **第三方端点走 config.toml**：已验证 codex 不认 ``OPENAI_BASE_URL`` 环境变量，
  必须在 config.toml 里定义 ``[model_providers.<id>]``。harness 在
  ``_open_session`` 时创建临时 ``CODEX_HOME`` 写好 config.toml，``_close_session``
  时清理。

和 claudecode 相比，本模块**显著更简单**，原因全在一次性进程模型：

- 不需要 ``_pending_read`` 持久化（每轮新进程，无跨轮取帧任务）
- 不需要 ``_drain_stale``（每轮进程跑完退出，无跨轮残余帧）
- 不需要 ``_handle_control_request``（无审批通道）
- 不需要 ``ABORT_GRACE_SECONDS`` 宽限期（中断直接 kill）
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from collections import deque
from typing import Any, Mapping

from ...contract.card import Capability, HarnessCard, HostCapability, ResourceProfile
from ...contract.errors import ProtocolError, ProviderError
from ...contract.events import TurnPhase
from ...contract.protocol import AbortMode, HarnessContext, ResumePolicy
from ...contract.results import TerminationKind, TurnResult
from ...kit.accumulator import TurnAccumulator
from ...kit.turn_runtime import PendingTurn, SerialTurnHarness
from . import mapping as wire
from .options import CodexConfig, build_argv, build_config_toml, build_env, mcp_overrides_for

__all__ = ["CodexHarness", "CARD"]

CARD = HarnessCard(
    name="codex",
    implementation_version="0.1.0",
    capabilities=frozenset(
        {
            # 注意：不声明 PERSISTENT_SESSION——codex exec 每轮新进程，会话不跨轮
            # 存活在进程层面。但 thread_id 可续跑，所以逻辑上会话是持久的（靠检查点）。
            Capability.CHECKPOINT,
            # GRACEFUL_ABORT：中断后能给出终态结果（acc 里已累计的输出），
            # 虽然实现上是 kill 进程——但从框架角度，用户看到的是部分输出 + 中断状态，
            # 不是硬错误。这与 claudecode 的"往 stdin 写 interrupt 帧让 CLI 自己收尾"
            # 实现不同，但框架语义一致。
            Capability.GRACEFUL_ABORT,
            Capability.MCP_TOOLS,
            Capability.ENDPOINT_MODELS,
            Capability.MODEL_SELECTION,
        }
    ),
    optional_host_capabilities=frozenset(
        {
            HostCapability.CHECKPOINT_SINK,
            HostCapability.MCP_SERVERS,
            # 注意：不声明 TOOL_APPROVAL——codex exec 模式默认 approval_policy=never，
            # 不走交互审批通道。需要审批的部署方自己改配置。
        }
    ),
    # 每轮一个 codex exec 子进程。但不像 claudecode 是一个长驻进程，
    # 这里是 N 个短命进程（每轮一个）。资源闸门按"并发轮次"计。
    resource_profile=ResourceProfile(subprocesses=1, rss_mb=300),
    accepted_manifest_sections=frozenset({"prompt", "skills", "mcps", "model"}),
)

#: 中断后 terminate 前等进程退出的宽限时间。codex exec 不读 stdin，关 stdin 没用，
#: 所以直接 terminate/kill。
KILL_GRACE_SECONDS = 2.0

#: stdout 关闭之后等进程退出、读完 stderr 的时限。
SETTLE_TIMEOUT_SECONDS = 3.0

#: stderr 缓冲尾巴长度（外发诊断时截取最后这么多字符）。
_STDERR_TAIL_CHARS = 800

#: 临时 CODEX_HOME 目录名前缀。
_CODEX_HOME_PREFIX = "codex-harness-"

#: StreamReader 单行上限默认值。codex 的 command_execution 单条 JSON 行可达 64KiB+，
#: 默认 64KiB 会抛 ValueError。1 MiB 足够覆盖。可被 config.max_line_bytes 覆盖。
_DEFAULT_LINE_LIMIT = 1024 * 1024

#: stderr 脱敏正则：API key（sk-...）、Bearer token、URL 内嵌凭据。
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]+", re.IGNORECASE),
    re.compile(r"(https?://)[^:/\s]+:[^@/\s]+@", re.IGNORECASE),
)


def _sanitize_stderr(text: str) -> str:
    """脱敏 stderr 尾巴：移除 API key、Bearer token、URL 内嵌凭据。

    stderr 是非结构化输出，可能包含调试日志里的凭据（如 ``sk-...`` key、
    ``Authorization: Bearer ...`` header）。外发给用户前必须过这道筛。
    """
    text = _SECRET_PATTERNS[0].sub("sk-***", text)
    text = _SECRET_PATTERNS[1].sub("Bearer ***", text)
    text = _SECRET_PATTERNS[2].sub(r"\1***:***@", text)
    return text


class _ProcessGone(Exception):
    """子进程在轮次中途退出了。

    Attributes:
        resume_lost: 续跑目标丢失（resume 后没收到 thread.started 就退出）。
            True 时 _execute_turn 会兜底新开会话；False 时只标记本轮失败，
            保留会话身份供下一轮续跑。
    """

    def __init__(
        self,
        stderr_tail: str,
        returncode: int | None = None,
        *,
        resume_lost: bool = False,
    ) -> None:
        super().__init__("codex exited mid-turn")
        self.stderr_tail = stderr_tail
        self.returncode = returncode
        self.resume_lost = resume_lost


class CodexHarness(SerialTurnHarness):
    """驱动 Codex CLI 的适配器。

    直接驱动 ``codex exec --json``，不经过 SDK。每轮一个新进程：prompt 写到
    子进程 stdin 后关闭，JSONL 事件从 stdout 读。续跑用
    ``codex exec resume <thread_id>``。

    与 claudecode 的根本差异：codex exec 是**一次性进程**（每轮跑完退出），
    不是长驻子进程跨轮存活。所以 ``_open_session`` 不拉进程、``_close_session``
    无进程可关，每轮的进程在 ``_execute_turn`` 里拉起和清理。

    第三方端点：``_open_session`` 时若 ``config.api_key`` 非空，创建临时
    ``CODEX_HOME`` 写好 config.toml（含 ``[model_providers.<id>]``），让 codex
    连接第三方 OpenAI-compatible 端点。``_close_session`` 时清理。
    """

    card = CARD

    def __init__(self, config: CodexConfig | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._config = config or CodexConfig()
        # 本轮的子进程（每轮拉起、跑完退出、清理）。
        self._proc: asyncio.subprocess.Process | None = None
        # stdout 异步行读取器。每轮拉进程时建，清理时关。
        self._stdout_lines: asyncio.StreamReader | None = None
        # stderr 后台读取任务 + 累积缓冲（用于诊断 _ProcessGone）。
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_buf: deque[str] = deque(maxlen=200)
        # harness 管理的临时 CODEX_HOME（_open_session 建，_close_session 删）。
        self._codex_home: str | None = None
        # 续跑目标 + 已取到的 thread_id。
        self._thread_id: str | None = None
        self._resumed_from: str | None = None
        self._mcp_overrides: tuple[str, ...] = ()

    # ---------- 钩子一：开会话 ----------

    def _validate_context(self, context: HarnessContext) -> None:
        if context.resume_policy is ResumePolicy.REQUIRE_RESUME:
            checkpoint = context.checkpoint
            if checkpoint is None or not checkpoint.data.get("thread_id"):
                raise ProtocolError(
                    "codex: REQUIRE_RESUME but the checkpoint carries no thread_id"
                )

    async def _open_session(self, context: HarnessContext) -> str | None:
        """准备会话。不拉进程——codex exec 每轮一个新进程，在 _execute_turn 里拉。

        返回 checkpoint 里的 thread_id（续跑时）或 None（新开时）。
        thread_id 的真值在第一轮从 ``thread.started`` 事件取。

        和 claudecode 不同：claudecode 这里拉起一个长驻子进程并返回确定性派生的
        session_id；codex 不拉进程，返回的也不是"新会话 id"（codex 不接受外部指定
        thread_id），而是续跑目标（从检查点取）或 None。

        若 ``config.api_key`` 非空，创建临时 ``CODEX_HOME`` 写好 config.toml——
        codex 不认 ``OPENAI_BASE_URL`` 环境变量，第三方端点必须走 config.toml 的
        ``[model_providers.<id>]``。rollout 文件也落在 CODEX_HOME 下，所以同一个
        harness 实例的续跑能找到 rollout；跨实例（Pod 重建）找不到则续跑失败兜底新开。
        """
        resume_id = self._resume_target(context)
        self._resumed_from = resume_id

        if context.mcp_servers:
            self._mcp_overrides = mcp_overrides_for(context.mcp_servers)

        # 第三方端点：建临时 CODEX_HOME 写 config.toml。
        # 即使没有 api_base，有 api_key 也建一个——保证环境干净、不继承宿主的 ~/.codex。
        if self._config.api_key or self._config.api_base:
            self._codex_home = self._create_codex_home()

        return resume_id

    def _create_codex_home(self) -> str:
        """建临时 CODEX_HOME 并写 config.toml。"""
        home = tempfile.mkdtemp(prefix=_CODEX_HOME_PREFIX)
        toml = build_config_toml(self._config)
        with open(os.path.join(home, "config.toml"), "w", encoding="utf-8") as f:
            f.write(toml)
        return home

    def _resume_target(self, context: HarnessContext) -> str | None:
        if context.resume_policy is ResumePolicy.NEW:
            return None
        checkpoint = context.checkpoint
        if checkpoint is None:
            return None
        if not checkpoint.in_scope_of(
            agent_id=context.agent_id,
            host_session_id=context.host_session_id,
            provider=self.card.name,
        ):
            return None
        value = checkpoint.data.get("thread_id")
        return str(value) if value else None

    # ---------- 钩子二：关会话 ----------

    async def _close_session(self) -> None:
        """无长驻进程可关。每轮的进程在 _execute_turn 结束时已经清理了。

        清理临时 CODEX_HOME（含 rollout 文件）。
        """
        await self._cleanup_proc()
        await self._cleanup_codex_home()

    async def _cleanup_codex_home(self) -> None:
        if self._codex_home is not None:
            path = self._codex_home
            self._codex_home = None
            # 在线程池里删，避免阻塞事件循环（目录里可能有大的 rollout 文件）。
            await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    # ---------- 钩子三：跑一轮 ----------

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        """每轮拉一个新 codex exec 进程，读 JSONL 到终态。

        和 claudecode 的根本差异：这里每轮都 ``_launch`` 一个新进程，
        而不是复用一个长驻子进程。进程在 turn 结束时自然退出（codex exec 跑完即退出）。
        """
        acc = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
        try:
            return await self._run_turn(turn, acc, wire.TurnState())
        except _ProcessGone as exc:
            self._resumed_from = None
            if exc.resume_lost:
                # 续跑目标丢失（resume 后没收到 thread.started 就退出）：
                # 可能是 thread 不存在（Pod 重建后 rollout 丢失）。
                # 新开一个会话，把这一轮原样重跑。代价是之前的上下文没了，但比这个
                # 会话从此每次发消息都以同样方式失败强。
                #
                # 其他崩溃（mid-turn 进程退出、网络断开）不走这里——它们保留会话
                # 身份，避免白白丢掉一个还能续上的 thread。已落盘的副作用（写文件、
                # 执行命令）不会被重复执行。
                await self._reopen_fresh()
                retry = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
                try:
                    return await self._run_turn(turn, retry, wire.TurnState())
                except _ProcessGone as again:
                    exc = again
                    acc = retry
            return TurnPhase.FAILED, acc.build_failed(
                message=(
                    f"codex exited mid-turn; stderr tail: "
                    f"{_sanitize_stderr(exc.stderr_tail[-_STDERR_TAIL_CHARS:])}"
                ),
                category="provider_crash",
            )

    async def _run_turn(
        self, turn: PendingTurn, acc: TurnAccumulator, state: wire.TurnState
    ) -> tuple[TurnPhase, TurnResult]:
        """拉起一个 codex exec 进程，读 JSONL 到终态。"""
        context = self.context
        if context is None:
            raise ProviderError("codex: session context is missing", category="provider_crash")

        got_thread_id = False
        # 进程退出时的诊断信息（在 finally 清理前保存）。
        exit_stderr = ""
        exit_returncode: int | None = None
        try:
            # _launch 在 try 块内：如果启动后立即退出（BrokenPipeError），
            # _ProcessGone 会带着诊断信息抛出，finally 里的 _cleanup_proc 负责清理。
            await self._launch(turn, context)

            while True:
                if turn.stop_requested:
                    await self._kill_proc()
                    return self._abort_result(turn, acc)

                frame = await self._next_frame(turn)
                if frame is None:
                    if turn.abort_event.is_set():
                        # 用户中止：abort 信号先于 stdout EOF 到达。
                        await self._kill_proc()
                        return self._abort_result(turn, acc)
                    # stdout 关闭（进程退出）。在清理前保存诊断信息。
                    exit_returncode = await self._settle_proc()
                    exit_stderr = self._stderr_tail()
                    break

                # thread.started：取 thread_id（codex 内部生成，不可外部指定）。
                reported = wire.thread_id_of(frame)
                if reported is not None:
                    got_thread_id = True
                    self._thread_id = reported
                    self.set_provider_session_id(reported)
                    await self._publish_checkpoint()

                mapped = wire.apply_event(frame, acc, state)

                for payload in mapped.events:
                    await self.emit(payload, turn_id=turn.turn_id)

                if mapped.terminal:
                    # 成功后保留 thread_id 供下一轮 resume。codex exec 每轮新进程，
                    # 不像 claudecode 复用长驻子进程——所以每轮都要 resume 上一轮的
                    # thread_id 才能续上上下文。
                    self._resumed_from = self._thread_id
                    return self._finish(turn, acc, frame)
        finally:
            await self._cleanup_proc()

        # 进程退出但没收到终态事件（turn.completed/turn.failed）。
        # 续跑且没收到 thread.started → 续跑目标丢失（resume_lost=True 触发兜底新开）。
        # 其他情况 → 普通崩溃（resume_lost=False，保留会话身份）。
        if self._resumed_from is not None and not got_thread_id:
            raise _ProcessGone(exit_stderr, exit_returncode, resume_lost=True)
        raise _ProcessGone(exit_stderr, exit_returncode)

    async def _launch(self, turn: PendingTurn, context: HarnessContext) -> None:
        """拉起一个 codex exec 子进程，prompt 写 stdin 后关闭。

        和 claudecode 的根本差异：claudecode 拉起长驻子进程后双向 NDJSON 通信；
        codex 是一次性进程——写 prompt 到 stdin、关 stdin、读 stdout 直到进程退出。
        所以用 ``asyncio.create_subprocess_exec`` 而非 ``NdjsonProcess``。
        """
        prompt = turn.content.text or ""
        codex_home = self._codex_home
        argv = build_argv(
            self._config,
            resume_thread_id=self._resumed_from,
            cwd=context.cwd,
            mcp_overrides=self._mcp_overrides,
            codex_home_managed=codex_home is not None,
        )
        env = build_env(self._config, context.env, codex_home=codex_home)

        # max_line_bytes 控制 StreamReader 单行上限。默认 64KiB 太小（codex 的
        # command_execution 单条 JSON 行可达 64KiB+），会抛 ValueError。
        limit = (
            self._config.max_line_bytes
            if self._config.max_line_bytes is not None
            else _DEFAULT_LINE_LIMIT
        )
        self._proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=context.cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=limit,
        )
        self._stdout_lines = self._proc.stdout

        # 先启动 stderr 读取器，即使进程立即退出也能捕获 stderr 诊断。
        self._stderr_buf.clear()
        self._stderr_task = asyncio.create_task(self._read_stderr())

        # 写 prompt 到 stdin 后关闭——codex exec 读完 stdin 的 prompt 就开始干活。
        # 进程可能在读 stdin 前就退出（如参数错误、resume 目标不存在），
        # 此时 write/drain 抛 BrokenPipeError。转为 _ProcessGone 让 _execute_turn 处理。
        assert self._proc.stdin is not None
        try:
            self._proc.stdin.write(prompt.encode("utf-8"))
            await self._proc.stdin.drain()
            self._proc.stdin.close()
            # 等 stdin 关闭完成，避免某些平台上的 race。
            try:
                await self._proc.stdin.wait_closed()
            except (AttributeError, RuntimeError):
                # wait_closed 在旧 Python 版本或非 Linux 平台可能不可用。
                pass
        except (BrokenPipeError, ConnectionResetError):
            # 进程在读 stdin 前就退出了。续跑时可能是 thread 不存在。
            returncode = await self._settle_proc()
            raise _ProcessGone(
                self._stderr_tail(),
                returncode,
                resume_lost=self._resumed_from is not None,
            )

    async def _read_stderr(self) -> None:
        """后台读 stderr 到 deque，避免 stderr 缓冲区满导致子进程阻塞。"""
        if self._proc is None or self._proc.stderr is None:
            return
        try:
            while True:
                line = await self._proc.stderr.readline()
                if not line:
                    break
                self._stderr_buf.append(line.decode("utf-8", errors="replace").rstrip("\n"))
        except Exception:
            # 读 stderr 失败不致命——诊断信息丢了就丢了，主流程靠 stdout。
            pass

    async def _next_frame(self, turn: PendingTurn) -> Any:
        """取下一帧 JSON 事件。中止信号先到时返回 None。

        和 claudecode 不同：claudecode 用 NdjsonProcess.frames()（async generator）；
        codex 直接 readline + json.loads，因为进程模型是一次性的，不需要 NDJSON
        协议层的复杂度。

        调用方据 ``turn.abort_event`` 区分中止（None 但 abort 已 set）与 stdout EOF。
        """
        if self._stdout_lines is None:
            return None
        read = asyncio.ensure_future(self._stdout_lines.readline())
        ready = await self.wait_next(read, turn.abort_event)
        if not ready:
            read.cancel()
            return None
        try:
            raw = read.result()
        except (StopAsyncIteration, asyncio.IncompleteReadError):
            return None
        except ValueError:
            # 行超过 StreamReader limit（max_line_bytes）。当诊断事件透传，
            # 不让一条超长行毁掉整轮。
            return {"type": "error", "message": "stdout line exceeded max_line_bytes limit"}
        if not raw:
            # readline 返回空 bytes = EOF（stdout 关闭）。
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            # 非 JSON 行：codex 偶尔在 stdout 打印非 JSON 噪音。当诊断事件透传，
            # 不让一条坏行毁掉整轮。
            return {"type": "error", "message": f"non-JSON stdout line: {e}: {raw[:200]!r}"}

    async def _kill_proc(self) -> None:
        """terminate 子进程。codex exec 无优雅中止通道，直接 kill。

        和 claudecode 不同：claude 往 stdin 写 interrupt 帧让 CLI 自己收尾；
        codex 只能直接 kill（先 SIGTERM，宽限期后 SIGKILL）。
        """
        if self._proc is None or self._proc.returncode is not None:
            return
        try:
            self._proc.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(self._proc.wait(), timeout=KILL_GRACE_SECONDS)
        except asyncio.TimeoutError:
            try:
                self._proc.kill()
            except ProcessLookupError:
                pass

    async def _settle_proc(self) -> int | None:
        """等子进程退出并返回退出码。stdout EOF 后调。"""
        if self._proc is None:
            return None
        try:
            await asyncio.wait_for(self._proc.wait(), timeout=SETTLE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            # 进程还没退，强制 kill。
            try:
                self._proc.kill()
            except ProcessLookupError:
                pass
            await self._proc.wait()
        # 等 stderr 读取完毕（进程退出后 stderr 也 EOF）。
        if self._stderr_task is not None:
            try:
                await asyncio.wait_for(self._stderr_task, timeout=1.0)
            except asyncio.TimeoutError:
                self._stderr_task.cancel()
        return self._proc.returncode

    async def _cleanup_proc(self) -> None:
        """清理本轮的进程引用。每轮结束时调（finally 里），幂等。"""
        if self._proc is not None:
            if self._proc.returncode is None:
                await self._kill_proc()
            self._proc = None
        self._stdout_lines = None
        if self._stderr_task is not None:
            if not self._stderr_task.done():
                self._stderr_task.cancel()
            self._stderr_task = None

    def _finish(
        self,
        turn: PendingTurn,
        acc: TurnAccumulator,
        frame: Mapping[str, Any],
    ) -> tuple[TurnPhase, TurnResult]:
        """根据终态帧判定轮次结果。

        codex 的终态是 ``turn.completed``（成功）或 ``turn.failed``（失败），
        不像 claudecode 的 ``result`` 帧需要先判中断再判 error（codex 的中断靠
        kill 进程，不走 turn.failed 路径）。
        """
        if wire.is_turn_failed(frame):
            _, detail = wire.outcome_of_turn_failed(frame, acc)
            return TurnPhase.FAILED, acc.build_failed(
                message=str(detail.get("message") or "codex failed"),
                category=str(detail.get("category") or "unknown"),
                code=detail.get("code"),
            )
        # turn.completed
        return TurnPhase.FINISHED, acc.build_completed()

    def _abort_result(
        self, turn: PendingTurn, acc: TurnAccumulator
    ) -> tuple[TurnPhase, TurnResult]:
        kind = (
            TerminationKind.HARNESS_STOP if turn.stop_requested else TerminationKind.USER_ABORT
        )
        return TurnPhase.ABORTED, acc.build_interrupted(kind=kind)

    # ---------- 可选能力：中止 ----------

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        """中断 = kill 进程。codex exec 无优雅中止通道。

        和 claudecode 不同：claude 往 stdin 写 interrupt 帧让 CLI 自己收尾，
        然后在宽限期内等 result 帧；codex 只能直接 kill。进程退出后
        _run_turn 的取帧循环以 None 收尾，然后按中断结算。
        """
        await self._kill_proc()

    # ---------- 续跑兜底 ----------

    async def _reopen_fresh(self) -> None:
        """丢掉续不上的旧 thread_id，新开一个会话。

        和 claudecode 的 _reopen_fresh 不同：claudecode 要重新拉起一个长驻子进程；
        codex 不需要——下一轮 _execute_turn 会以新开模式（_resumed_from=None）
        拉一个新进程。新 thread_id 从那一轮的 thread.started 事件取。
        """
        self._resumed_from = None
        self._thread_id = None
        await self._cleanup_proc()

    # ---------- 检查点 ----------

    def _checkpoint_data(self) -> Mapping[str, Any] | None:
        """只存 thread_id——codex 的对话状态在 rollout 文件里。

        和 claudecode 存 session_id 同理：thread_id 是续跑的唯一凭据。
        rollout 文件在 CODEX_HOME 下，Pod 重建后可能丢失——这时续跑会失败，
        _execute_turn 会兜底新开一个会话。

        这也意味着**会话亲和是硬要求**：换了副本就找不到 rollout 文件，
        续跑会退化成新开。和 claudecode 一样。
        """
        if self._thread_id is None:
            return None
        return {"thread_id": self._thread_id}

    def _stderr_tail(self) -> str:
        """stderr 尾巴。**外发给用户前必须脱敏**——子进程环境里有凭据。"""
        return "".join(self._stderr_buf)[-_STDERR_TAIL_CHARS:]
