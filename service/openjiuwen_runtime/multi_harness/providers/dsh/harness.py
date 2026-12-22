"""DSH 适配器：三个钩子 + 中断。

和 codex 的根本差异（决定了本模块的形状）:

- **一次性进程模型**：dsh headless 每轮跑完退出。``_open_session`` 不拉进程，
  只做准备；``_execute_turn`` 每轮拉一个新进程；``_close_session`` 无进程可关。
  续跑靠 ``--session-id <id>``，不是 ``resume`` 子命令。
- **prompt 走 stdin**：已验证（DSH 0.2.2-rc.5）：非 TTY 环境下 dsh headless
  从 stdin 读 task。所以 prompt 写到子进程 stdin 后关闭。
- **无 stdin 控制通道**：dsh headless 不接收 stdin 上的控制帧。审批用 config 的
  ``--approval-policy`` 控制（默认 ``never``），中断只能 terminate 进程。
  所以不需要 codex/claudecode 的 ``_handle_control_request`` / 宽限期 / 残余帧排干。
- **session_id 由 DSH 生成**：新会话时不传 ``--session-id``，从首个 ``session`` 事件取。
  续跑时传 checkpoint 里的 session_id。
- **第三方端点走环境变量**：DSH 认 ``DEEPSEEK_API_KEY`` + ``DEEPSEEK_BASE_URL``。
  model 靠 cordis.patch.yml 覆盖。harness 在 ``_open_session`` 时创建临时
  DSH_HOME 写好 cordis.patch.yml，``_close_session`` 时清理。

和 codex 相比，本模块**显著更简单**，原因全在一次性进程模型：

- 不需要 ``_pending_read`` 持久化（每轮新进程，无跨轮取帧任务）
- 不需要 ``_drain_stale``（每轮进程跑完退出，无跨轮残余帧）
- 不需要 ``_handle_control_request``（无审批通道）
- 不需要 ``ABORT_GRACE_SECONDS`` 宽限期（中断直接 kill）
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import re
import shutil
import tempfile
from collections import deque
from typing import Any, Mapping

from ...contract.card import Capability, HarnessCard, HostCapability, ResourceProfile
from ...contract.errors import ProtocolError, ProviderError
from ...contract.events import OutputChannel, TurnPhase
from ...contract.protocol import AbortMode, HarnessContext, ResumePolicy
from ...contract.results import TerminationKind, TurnResult
from ...kit.accumulator import TurnAccumulator
from ...kit.turn_runtime import PendingTurn, SerialTurnHarness
from . import mapping as wire
from .options import DshConfig, build_argv, build_cordis_patch, build_env

__all__ = ["DshHarness", "CARD"]

#: 租户目录名前缀。对齐 agentserver 的 ``profile_<tenant_key>`` 命名。
#: server.py 的 factory 用 ``f"{prefix}{tenant.key}"`` 拼租户目录名。
TENANT_DIR_PREFIX = "dsh_"

CARD = HarnessCard(
    name="dsh",
    implementation_version="0.1.0",
    capabilities=frozenset(
        {
            # 注意：不声明 PERSISTENT_SESSION——dsh headless 每轮新进程，会话不跨轮
            # 存活在进程层面。但 session_id 可续跑，所以逻辑上会话是持久的（靠检查点）。
            Capability.CHECKPOINT,
            # GRACEFUL_ABORT：中断后能给出终态结果（acc 里已累计的输出）。
            # 虽然实现上是 kill 进程——但从框架角度，用户看到的是部分输出 + 中断状态，
            # 不是硬错误。这个和 codex 的实现不同（codex 也是 kill），但框架语义一致。
            Capability.GRACEFUL_ABORT,
            Capability.ENDPOINT_MODELS,
            Capability.MODEL_SELECTION,
        }
    ),
    optional_host_capabilities=frozenset(
        {
            HostCapability.CHECKPOINT_SINK,
            # 注意：不声明 MCP_TOOLS——DSH 的 MCP 走 cordis.patch.yml 的 plugin 注入，
            # 需要额外 plugin 包（@deepseek-ai/dsh-mcp-client），尚未实测验证。
            # 验证后再加。
        }
    ),
    # 每轮一个 dsh headless 子进程。资源门槛按"并发轮次"计。
    resource_profile=ResourceProfile(subprocesses=1, rss_mb=300),
    accepted_manifest_sections=frozenset({"prompt", "skills", "model"}),
    tenant_dir_prefix=TENANT_DIR_PREFIX,
)

#: 中断后 terminate 前等进程退出的宽限时间。dsh headless 不读 stdin，关 stdin 没用，
#: 所以直接 terminate/kill。
KILL_GRACE_SECONDS = 2.0

#: stdout 关闭后等进程退出、读完 stderr 的时间。
SETTLE_TIMEOUT_SECONDS = 3.0

#: stderr 缓冲尾巴长度（外发诊断时截取最后这么多字符）。
_STDERR_TAIL_CHARS = 800

#: 临时 DSH_HOME 目录名前缀（会话没有工作目录时才用）。
_DSH_HOME_PREFIX = "dsh-harness-"

#: DSH_HOME 在会话工作目录下的子目录名。
_DSH_HOME_DIRNAME = ".dsh-home"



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
        resume_lost: 续跑目标丢失（resume 后没收到 session 事件就退出）。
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
        super().__init__("dsh exited mid-turn")
        self.stderr_tail = stderr_tail
        self.returncode = returncode
        self.resume_lost = resume_lost


class DshHarness(SerialTurnHarness):
    """驱动 DSH CLI 的适配器。

    直接驱动 ``dsh --profile headless --json``，不经过 SDK。每轮一个新进程：prompt 写到
    子进程 stdin 后关闭，JSONL 事件从 stdout 读。续跑用 ``--session-id <id>``。

    和 codex 的根本差异：dsh headless 是 *一次性进程*（每轮跑完退出），
    不是长驻子进程跨轮存活。所以 ``_open_session`` 不拉进程、``_close_session``
    无进程可关，每轮的进程在 ``_execute_turn`` 里拉起和清理。

    第三方端点：``_open_session`` 时若 ``config.api_key`` 或 ``config.api_base`` 非空，
    创建临时 DSH_HOME 写好 cordis.patch.yml（覆盖 model）+ 通过环境变量注入
    DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL。``_close_session`` 时清理。
    """

    card = CARD

    def __init__(self, config: DshConfig | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._config = config or DshConfig()
        # 本轮的子进程（每轮拉起、跑完退出、清理）。
        self._proc: asyncio.subprocess.Process | None = None
        # stdout 异步行读取器。每轮拉进程时建，清理时关。
        self._stdout_lines: asyncio.StreamReader | None = None
        # stderr 后台读取任务 + 累积缓冲（用于诊断 _ProcessGone）。
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_buf: deque[str] = deque(maxlen=200)
        # harness 管理的临时 DSH_HOME（_open_session 建，_close_session 删）。
        self._dsh_home: str | None = None
        # 任务目录（projects/<date>/<host_session_id>/{work,outputs}）。
        # 子进程 cwd = work/，outputs/ 是最终交付物目录（--add-dir 加为可写根）。
        self._work_dir: str | None = None
        self._outputs_dir: str | None = None
        # 续跑目标 + 已取到的 session_id。
        self._session_id: str | None = None
        self._resumed_from: str | None = None

    # ---------- 钩子一：开会话 ----------

    def _validate_context(self, context: HarnessContext) -> None:
        if context.resume_policy is ResumePolicy.REQUIRE_RESUME:
            checkpoint = context.checkpoint
            if checkpoint is None or not checkpoint.data.get("session_id"):
                raise ProtocolError(
                    "dsh: REQUIRE_RESUME but the checkpoint carries no session_id"
                )

    async def _open_session(self, context: HarnessContext) -> str | None:
        """准备会话。不拉进程——dsh headless 每轮一个新进程，在 _execute_turn 里拉。

        返回 checkpoint 里的 session_id（续跑时）或 None（新开时）。
        session_id 的真值在首轮从 ``session`` 事件取。

        和 codex 不同：codex 这里拉起一个长驻子进程并返回确定性派生的 thread_id；
        dsh 不拉进程，返回的也不是"新会话 id"（dsh 不接受外部指定 session_id），
        而是续跑目标（从检查点取）或 None。

        若 ``config.api_key`` 或 ``config.api_base`` 非空，创建 DSH_HOME 写好
        cordis.patch.yml——DSH 的 model 覆盖靠这个文件。
        """
        resume_id = self._resume_target(context)
        self._resumed_from = resume_id

        # 建任务目录 projects/<date>/<host_session_id>/{work,outputs}。
        self._prepare_task_dirs(context)

        # 第三方端点：建 DSH_HOME 写 cordis.patch.yml。
        # 即使没有 api_base，有 api_key 也建一个——保证环境干净、不继承宿主的 ~/.dsh。
        if self._config.api_key or self._config.api_base:
            self._dsh_home = self._create_dsh_home(context)

        return resume_id

    def _create_dsh_home(self, context: HarnessContext) -> str:
        """会话有工作目录（上下文的 ``cwd``，宿主按租户给的那个目录）时，把它放在工
        作目录下的 :data:`_DSH_HOME_DIRNAME` 里：``<cwd>/.dsh-home/``。
        同租户的所有会话共享这一份 DSH_HOME——会话记录都在里面，新会话能查到同租户的历史。
        工作目录在持久卷上，Pod 重建后还能续跑。没有工作目录时退回 Pod 本地的临时目录。"""
        home = (
            os.path.join(context.cwd, _DSH_HOME_DIRNAME)
            if context.cwd
            else tempfile.mkdtemp(prefix=_DSH_HOME_PREFIX)
        )
        os.makedirs(home, exist_ok=True)
        # DSH 的 headless profile 配置在 profiles/headless/cordis.patch.yml
        profiles_dir = os.path.join(home, "profiles", "headless")
        os.makedirs(profiles_dir, exist_ok=True)
        patch = build_cordis_patch(self._config, system_prompt=self._task_instructions(context))
        with open(os.path.join(profiles_dir, "cordis.patch.yml"), "w", encoding="utf-8") as f:
            f.write(patch)
        return home

    def _prepare_task_dirs(self, context: HarnessContext) -> None:
        """建任务目录 ``projects/<date>/<host_session_id>/{work,outputs}``。

        对齐 agentserver 的 ``ProjectlessTaskWorkspace`` 布局。
        ``work/`` 是子进程 cwd；``outputs/`` 是最终交付物目录，经 ``--add-dir``
        加为可写根。没有租户工作目录时不建。
        """
        if not context.cwd:
            return
        date_str = datetime.date.today().isoformat()
        safe_session = re.sub(
            r"[^A-Za-z0-9_.-]+", "_", context.host_session_id
        ).strip("._-")
        if not safe_session:
            safe_session = "session"
        base = os.path.join(context.cwd, "projects", date_str, safe_session)
        work_dir = os.path.join(base, "work")
        outputs_dir = os.path.join(base, "outputs")
        os.makedirs(work_dir, exist_ok=True)
        os.makedirs(outputs_dir, exist_ok=True)
        self._work_dir = work_dir
        self._outputs_dir = outputs_dir

    def _task_instructions(self, context: HarnessContext) -> str:
        """把系统提示和产物引导拼起来。

        参照 agentserver ``runtime_prompt_rail.py``：有 task work/outputs 目录时
        追加"中间文件放 work、成品放 outputs"的引导。dsh 没有 system prompt
        命令行参数，这段经 ``cordis.patch.yml`` 的 ``system-prompt.personaPrefix``
        注入。
        """
        parts: list[str] = [context.system_prompt] if context.system_prompt else []
        if self._work_dir and self._outputs_dir:
            parts.append(
                "\n中间文件放在 work，未指定位置的成品放在 outputs。"
            )
        return "".join(parts)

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
        value = checkpoint.data.get("session_id")
        return str(value) if value else None

    # ---------- 钩子二：关会话 ----------

    async def _close_session(self) -> None:
        """无长驻进程可关。每轮的进程在 _execute_turn 结束时已清理了。

        清理 Pod 本地的临时 DSH_HOME。工作目录下的那份不删，续跑要靠它。
        """
        await self._cleanup_proc()
        await self._cleanup_dsh_home()

    async def _cleanup_dsh_home(self) -> None:
        """只删 Pod 本地的临时目录。

        工作目录下的那份不删：会话记录在里面，会话被回收或 Pod 重建之后还要靠它续跑。
        """
        path = self._dsh_home
        self._dsh_home = None
        if path is not None and os.path.basename(path).startswith(_DSH_HOME_PREFIX):
            # 在线程池里删，避免阻塞事件循环（目录里可能有大的 session 文件）。
            await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    # ---------- 钩子三：跑一轮 ----------

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        """每轮拉一个新 dsh headless 进程，读 JSONL 到终态。

        和 codex 的根本差异：这里每轮都 ``_launch`` 一个新进程，
        而不是复用一个长驻子进程。进程在 turn 结束时自然退出（dsh headless 跑完即退出）。
        """
        acc = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
        try:
            return await self._run_turn(turn, acc, wire.TurnState())
        except _ProcessGone as exc:
            self._resumed_from = None
            if exc.resume_lost:
                # 续跑目标丢失（resume 后没收到 session 事件就退出）：
                # 可能是 session 不存在（Pod 重建后 DSH_HOME 丢失）。
                # 新开一个会话，把这一轮原样重跑。代价是之前的上下文没了，但比这
                # 会话从此每次发消息都以同样方式失败强。
                #
                # 其他崩溃（mid-turn 进程退出、网络断开）不走这里——它们保留会话
                # 身份，避免白白丢掉一个还能续上的 session。已落盘的副作用不会被重复执行。
                await self._reopen_fresh()
                retry = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
                try:
                    return await self._run_turn(turn, retry, wire.TurnState())
                except _ProcessGone as again:
                    exc = again
                    acc = retry
            return TurnPhase.FAILED, acc.build_failed(
                message=(
                    f"dsh exited mid-turn; stderr tail: "
                    f"{_sanitize_stderr(exc.stderr_tail[-_STDERR_TAIL_CHARS:])}"
                ),
                category="provider_crash",
            )

    async def _run_turn(
        self, turn: PendingTurn, acc: TurnAccumulator, state: wire.TurnState
    ) -> tuple[TurnPhase, TurnResult]:
        """拉起一个 dsh headless 进程，读 JSONL 到终态。"""
        context = self.context
        if context is None:
            raise ProviderError("dsh: session context is missing", category="provider_crash")

        got_session_id = False
        # 进程退出时的诊断信息（在 finally 清理前保存）。
        exit_stderr = ""
        exit_returncode: int | None = None
        try:
            # _launch 在 try 块内：如果启动后立即退出（BrokenPipeError），
            # _ProcessGone 会带着诊断信息抛出，finally 里的 _cleanup_proc 负责清理。
            await self._launch(turn, context, acc)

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

                # session 事件：取 session_id（DSH 内部生成，不可外部指定）。
                reported = wire.session_id_of(frame)
                if reported is not None:
                    got_session_id = True
                    self._session_id = reported
                    self.set_provider_session_id(reported)
                    await self._publish_checkpoint()

                mapped = wire.apply_event(frame, acc, state)

                for payload in mapped.events:
                    await self.emit(payload, turn_id=turn.turn_id)

                if mapped.terminal:
                    # 成功后保留 session_id 供下一轮 resume。dsh headless 每轮新进程，
                    # 不像 codex 复用长驻子进程——所以每轮都要 resume 上一轮的
                    # session_id 才能续上下文。
                    self._resumed_from = self._session_id
                    return self._finish(turn, acc, frame)
        finally:
            await self._cleanup_proc()

        # 进程退出但没收到终态事件（final）。
        # 续跑且没收到 session 事件 → 续跑目标丢失（resume_lost=True 触发兜底新开）。
        # 其他情况 → 普通崩溃（resume_lost=False，保留会话身份）。
        if self._resumed_from is not None and not got_session_id:
            raise _ProcessGone(exit_stderr, exit_returncode, resume_lost=True)
        raise _ProcessGone(exit_stderr, exit_returncode)

    async def _launch(self, turn: PendingTurn, context: HarnessContext, acc: TurnAccumulator) -> None:
        """拉起一个 dsh headless 子进程，prompt 写 stdin 后关闭。

        和 codex 的根本差异：codex 用 ``NdjsonProcess`` 双向通信；dsh 是一次性进程——
        写 prompt 到 stdin、关 stdin、读 stdout 直到进程退出。所以用
        ``asyncio.create_subprocess_exec``。
        """
        prompt = turn.content.text or ""
        dsh_home = self._dsh_home
        extra_dirs = (self._outputs_dir,) if self._outputs_dir else ()
        argv = build_argv(
            self._config,
            resume_session_id=self._resumed_from,
            dsh_home_managed=dsh_home is not None,
            extra_add_dirs=extra_dirs,
        )
        env = build_env(self._config, context.env, dsh_home=dsh_home)

        # max_line_bytes 控制 StreamReader 单行上限。默认 64KiB 太小（dsh 的
        # tool_result 单条 JSON 行可达 64KiB+），会抛 ValueError。
        limit = (
            self._config.max_line_bytes
            if self._config.max_line_bytes is not None
            else _DEFAULT_LINE_LIMIT
        )
        self._proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=self._work_dir or context.cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=limit,
        )
        self._stdout_lines = self._proc.stdout

        # 先启动 stderr 读取器，即使进程立即退出也能捕获 stderr 诊断。
        self._stderr_buf.clear()
        self._stderr_task = asyncio.create_task(self._read_stderr_reasoning(acc, turn.turn_id))

        # 写 prompt 到 stdin 后关闭——dsh headless 读完 stdin 的 task 就开始干活。
        # 用 "-" 作为位置参数让它明确从 stdin 读。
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
            # 进程在读 stdin 前就退出了。续跑时可能是 session 不存在。
            returncode = await self._settle_proc()
            raise _ProcessGone(
                self._stderr_tail(),
                returncode,
                resume_lost=self._resumed_from is not None,
            )

    async def _read_stderr_reasoning(
        self, acc: TurnAccumulator, turn_id: str
    ) -> None:
        """Read stderr in the background: stream reasoning deltas, buffer diagnostics.

        DSH headless writes reasoning-delta chunks to stderr with a "dsh: reasoning:"
        prefix (text-delta is dropped by the CLI). This parses the prefix and emits
        reasoning increments via acc.text_delta so the frontend sees streamed
        reasoning as it arrives. Non-reasoning lines stay in _stderr_buf for
        diagnostics (used by error messages and _stderr_tail).
        """
        if self._proc is None or self._proc.stderr is None:
            return
        prefix = "dsh: reasoning:"
        in_reasoning = False
        pending = ""
        try:
            while True:
                chunk = await self._proc.stderr.read(4096)
                if not chunk:
                    break
                pending += chunk.decode("utf-8", errors="replace")
                # Process complete lines (delimited by \n)
                while "\n" in pending:
                    line, pending = pending.split("\n", 1)
                    line = line.rstrip("\r")
                    if not in_reasoning:
                        if line == prefix:
                            in_reasoning = True
                        elif line:
                            self._stderr_buf.append(line)
                    else:
                        # In reasoning mode: a "dsh: " line signals end of reasoning
                        if line.startswith("dsh: "):
                            in_reasoning = False
                            self._stderr_buf.append(line)
                        elif line:
                            ev = acc.text_delta(
                                key="reasoning",
                                text=line + "\n",
                                channel=OutputChannel.REASONING,
                            )
                            if ev is not None:
                                await self.emit(ev, turn_id=turn_id)
                # Handle the incomplete tail (no newline yet)
                if pending:
                    if not in_reasoning:
                        idx = pending.find(prefix)
                        if idx >= 0:
                            diag = pending[:idx]
                            if diag:
                                for ln in diag.split("\n"):
                                    ln = ln.rstrip("\r")
                                    if ln:
                                        self._stderr_buf.append(ln)
                            rest = pending[idx + len(prefix):]
                            if rest.startswith("\n"):
                                rest = rest[1:]
                            pending = rest
                            in_reasoning = True
                        # else: incomplete line, wait for more data
                    if in_reasoning and pending:
                        if pending.startswith("dsh: "):
                            # Possibly a diagnostic line start, wait for newline
                            pass
                        else:
                            ev = acc.text_delta(
                                key="reasoning",
                                text=pending,
                                channel=OutputChannel.REASONING,
                            )
                            if ev is not None:
                                await self.emit(ev, turn_id=turn_id)
                            pending = ""
        except Exception:
            pass
        if pending:
            if in_reasoning and not pending.startswith("dsh: "):
                ev = acc.text_delta(
                    key="reasoning",
                    text=pending,
                    channel=OutputChannel.REASONING,
                )
                if ev is not None:
                    await self.emit(ev, turn_id=turn_id)
            else:
                for ln in pending.split("\n"):
                    ln = ln.rstrip("\r")
                    if ln:
                        self._stderr_buf.append(ln)
    async def _next_frame(self, turn: PendingTurn) -> Any:
        """取下一帧 JSON 事件。中止信号先到时返回 None。

        和 codex 一样：直接 readline + json.loads，因为进程模型是一次性的，不需要
        NDJSON 协议层的复杂度。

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
            # 非 JSON 行：dsh 偶尔在 stdout 打印非 JSON 噪音。当诊断事件透传，
            # 不让一条坏行毁掉整轮。
            return {"type": "error", "message": f"non-JSON stdout line: {e}: {raw[:200]!r}"}

    async def _kill_proc(self) -> None:
        """terminate 子进程。dsh headless 无优雅中断通道，直接 kill。

        和 codex 一样：先 SIGTERM，宽限期后 SIGKILL。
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

        DSH 的终态是 ``final`` 事件，``reason.kind`` 区分成功（``completed``）/失败（``error``）。
        不像 codex 的 ``turn.completed``/``turn.failed`` 两种事件。
        """
        if wire.is_turn_failed(frame):
            _, detail = wire.outcome_of_final(frame, acc)
            return TurnPhase.FAILED, acc.build_failed(
                message=str(detail.get("message") or "dsh failed"),
                category=str(detail.get("category") or "unknown"),
                code=detail.get("code"),
            )
        # final with reason.kind == "completed"
        return TurnPhase.FINISHED, acc.build_completed()

    def _abort_result(
        self, turn: PendingTurn, acc: TurnAccumulator
    ) -> tuple[TurnPhase, TurnResult]:
        kind = (
            TerminationKind.HARNESS_STOP if turn.stop_requested else TerminationKind.USER_ABORT
        )
        return TurnPhase.ABORTED, acc.build_interrupted(kind=kind)

    # ---------- 可选能力：中断 ----------

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        """中断 = kill 进程。dsh headless 无优雅中断通道。

        和 codex 一样：进程退出后 _run_turn 的取帧循环以 None 收尾，然后按中断结算。
        """
        await self._kill_proc()

    # ---------- 续跑兜底 ----------

    async def _reopen_fresh(self) -> None:
        """丢掉续不上的旧 session_id，新开一个会话。

        和 codex 一样：下一轮 _execute_turn 会以新开模式（resumed_from=None）
        拉一个新进程。新 session_id 从那一轮的 session 事件取。
        """
        self._resumed_from = None
        self._session_id = None
        await self._cleanup_proc()
        # 先清掉旧的 DSH_HOME：无 cwd 时是临时目录要删掉，免得泄漏；有 cwd 时是 no-op
        await self._cleanup_dsh_home()
        # 重新建 DSH_HOME（旧的可能已经不在了）
        context = self.context
        if context is not None:
            self._prepare_task_dirs(context)
            if self._config.api_key or self._config.api_base:
                self._dsh_home = self._create_dsh_home(context)

    # ---------- 检查点 ----------

    def _checkpoint_data(self) -> Mapping[str, Any] | None:
        """只存 session_id——DSH 的对话状态在 DSH_HOME 下的 session 文件里。

        和 codex 存 thread_id 同理：session_id 是续跑的唯一凭证。
        session 文件在 ``DSH_HOME`` 下。``DSH_HOME`` 按会话放在工作目录下（见
        :meth:`_create_dsh_home`），工作目录在持久卷上时换副本也能续跑；不在的话换了
        副本就找不到 session 文件，续跑会退化成新开。无论哪种情况，``_execute_turn``
        都会在续不上时兜底新开。
        """
        if self._session_id is None:
            return None
        return {"session_id": self._session_id}

    def _stderr_tail(self) -> str:
        """stderr 尾巴。*外发给用户前必须脱敏**——子进程环境里有凭证。"""
        return "".join(self._stderr_buf)[-_STDERR_TAIL_CHARS:]
