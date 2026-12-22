"""Codex app-server 适配器：三个钩子 + JSON-RPC 控制通道。

和 claudecode 的对称设计（长驻子进程 + 双向通信协议）。根本差异见 :mod:`.options`
和 :mod:`.mapping` 的文档。

**已验证的关键事实**（Codex 0.175.0 app-server，决定了本模块的形状）：

- app-server 是长驻子进程，跨轮存活。``_open_session`` 拉起进程并做 initialize →
  thread/start 握手；``_execute_turn`` 发 turn/start 读到终态；``_close_session``
  关进程。
- JSON-RPC 2.0 双向通信：stdin 写请求，stdout 读通知/响应/请求。
  NdjsonProcess 的按行 JSON 正好匹配 JSON-RPC 的消息格式。
- approval 是 Server → Client 的 JSON-RPC request（有 method + id），
  harness 必须发 response。这是 HITL 的基础。
- 答复里的 decision 要用 codex 自己的词（accept / decline / …），新旧协议各一套；
  宿主内部的 allow / deny 不能直接发出去（见 :func:`.options.build_approval_response`）。
- 另外四种 ServerRequest（申请额外权限、向用户提问、MCP 表单、动态工具调用）不是审批，
  宿主不支持，harness 直接回一个格式正确的拒绝（见 :func:`.options.build_refusal_response`）。
- 中断是 Client → Server 的 turn/interrupt 请求，codex 会发 turn/completed
  （status: interrupted）收尾。
- 审批答复里的 cancel（旧协议 abort）同样让 codex 把这一轮收尾，harness 不必再发中断。
- steer 是 Client → Server 的 turn/steer 请求，往正在进行的 turn 注入新输入。
- thread_id 由 codex 生成（thread/start 返回 result.thread.id），harness 存检查点，
  续跑用 thread/resume。
- 第三方端点走 config.toml（和 exec 模式一样）。

和 exec 模式的根本差异（决定了本模块的形状）：

- **长驻进程**：NdjsonProcess 管理双向通信，不再每轮拉新进程。
- **双向 JSON-RPC**：stdin 持续接收控制帧（approval 响应、steer、interrupt）。
- **approval 可交互**：on-request 策略下 codex 发 ServerRequest，harness 转发给前端。
- **steer 支持**：app-server 有 turn/steer，exec 模式无此能力。
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import re
import shutil
import tempfile
import time
from typing import Any, Mapping

from ...contract.card import Capability, HarnessCard, HostCapability, ResourceProfile
from ...contract.errors import HarnessStateError, ProtocolError, ProviderError
from ...contract.events import (
    DiagnosticEvent,
    DiagnosticLevel,
    TurnPhase,
)
from ...contract.interactions import (
    ApprovalDecision,
    ToolApprovalRequest,
    ToolApprovalResponse,
)
from ...contract.protocol import AbortMode, HarnessContext, ResumePolicy
from ...contract.results import TerminationKind, TurnResult
from ...kit.accumulator import TurnAccumulator
from ...kit.ndjson import DEFAULT_MAX_LINE_BYTES, NdjsonProcess
from ...kit.turn_runtime import PendingTurn, SerialTurnHarness
from . import mapping as wire
from .options import (
    CodexConfig,
    build_approval_response,
    build_refusal_response,
    build_argv,
    build_config_toml,
    build_env,
    build_initialize_request,
    build_thread_resume_request,
    build_thread_start_request,
    build_turn_interrupt_request,
    build_turn_start_request,
    build_turn_steer_request,
    mcp_overrides_for,
)

__all__ = ["CodexHarness", "CARD", "ABORT_GRACE_SECONDS"]

#: 租户目录名前缀。对齐 agentserver 的 ``profile_<tenant_key>`` 命名。
#: server.py 的 factory 用 ``f"{prefix}{tenant.key}"`` 拼租户目录名。
TENANT_DIR_PREFIX = "codex_"

CARD = HarnessCard(
    name="codex",
    implementation_version="0.2.0",
    capabilities=frozenset(
        {
            # app-server 是长驻子进程，会话跨轮存活。
            Capability.PERSISTENT_SESSION,
            Capability.CHECKPOINT,
            # GRACEFUL_ABORT：发 turn/interrupt 后 codex 会发 turn/completed
            # （status: interrupted）收尾，给用户已输出的部分内容。
            Capability.GRACEFUL_ABORT,
            # STEER：app-server 有 turn/steer，往正在进行的 turn 注入新输入。
            Capability.STEER,
            Capability.MCP_TOOLS,
            Capability.ENDPOINT_MODELS,
            Capability.MODEL_SELECTION,
        }
    ),
    optional_host_capabilities=frozenset(
        {
            # TOOL_APPROVAL：app-server 模式下 approval_policy=on-request 让 codex
            # 发 approval ServerRequest，harness 转发给前端（ToolApprovalRequest）。
            HostCapability.TOOL_APPROVAL,
            HostCapability.CHECKPOINT_SINK,
            HostCapability.MCP_SERVERS,
        }
    ),
    # 一个 app-server 子进程跨轮存活。和 claudecode 一样按"会话数"计量的
    # 资源闸门看不见并发轮次这件事。
    resource_profile=ResourceProfile(subprocesses=1, rss_mb=350),
    accepted_manifest_sections=frozenset({"prompt", "skills", "mcps", "model"}),
    tenant_dir_prefix=TENANT_DIR_PREFIX,
)

#: 发出中断后给 codex 多长时间自己收尾。超时就不等了：这一轮按中断结算，
#: codex 随后吐出的残余帧在下一轮开始前排干。实测中断到终态帧是几十毫秒。
ABORT_GRACE_SECONDS = 5.0

#: 下一轮开始前，等上一轮残余帧排干的时限。
DRAIN_TIMEOUT_SECONDS = 15.0

#: stdout 关闭之后等进程退出、读完 stderr 的时限。
SETTLE_TIMEOUT_SECONDS = 3.0

#: stderr 缓冲尾巴长度（外发诊断时截取最后这么多字符）。
_STDERR_TAIL_CHARS = 800

#: Pod 本地的临时 CODEX_HOME 目录名前缀（会话没有工作目录时才用）。
_CODEX_HOME_PREFIX = "codex-harness-"

#: CODEX_HOME 在会话工作目录下的子目录名。
_CODEX_HOME_DIRNAME = ".codex-home"



_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]+", re.IGNORECASE),
    re.compile(r"(https?://)[^:/\s]+:[^@/\s]+@", re.IGNORECASE),
)

#: stderr 里表示"thread 不存在"（续跑目标丢失）的模式。
#: codex 在 thread/resume 找不到 thread 时的报错信息。
_RESUME_NOT_FOUND_PATTERNS = (
    re.compile(r"thread.*not\s+found", re.IGNORECASE),
    re.compile(r"no\s+such\s+thread", re.IGNORECASE),
    re.compile(r"thread.*does\s+not\s+exist", re.IGNORECASE),
    re.compile(r"session.*not\s+found", re.IGNORECASE),
    re.compile(r"no\s+rollout\s+found", re.IGNORECASE),
    re.compile(r"rollout.*not\s+found", re.IGNORECASE),
)


def _sanitize_stderr(text: str) -> str:
    """脱敏 stderr 尾巴：移除 API key、Bearer token、URL 内嵌凭证。"""
    text = _SECRET_PATTERNS[0].sub("sk-***", text)
    text = _SECRET_PATTERNS[1].sub("Bearer ***", text)
    text = _SECRET_PATTERNS[2].sub(r"\1***:***@", text)
    return text


def _resume_not_found(stderr_tail: str) -> bool:
    """检查 stderr 尾巴是否表示续跑目标不存在。"""
    return any(p.search(stderr_tail) for p in _RESUME_NOT_FOUND_PATTERNS)


class _ProcessGone(Exception):
    """子进程在轮次中途退出了。

    Attributes:
        stderr_tail: 进程退出时的 stderr 尾巴。
        resume_lost: 续跑目标丢失（resume 后没收到 thread_id 就退出）。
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
        super().__init__("codex app-server exited mid-turn")
        self.stderr_tail = stderr_tail
        self.returncode = returncode
        self.resume_lost = resume_lost


_NO_FRAME = object()


def _consume_exception(task: "asyncio.Future[Any]") -> None:
    """没人取结果的取帧任务不留"异常未读取"的告警。"""
    if not task.cancelled():
        task.exception()


class CodexHarness(SerialTurnHarness):
    """驱动 Codex app-server 的适配器。

    直接驱动 ``codex app-server --stdio``，通过 JSON-RPC 2.0 双向通信。
    和 claudecode 对称：长驻子进程 + NdjsonProcess 管理双向通信。

    与 exec 模式的根本差异：app-server 是长驻进程，跨轮存活。
    ``_open_session`` 拉起进程并做 initialize → thread/start 握手；
    ``_execute_turn`` 发 turn/start 读到终态；``_close_session`` 关进程。

    第三方端点：``_open_session`` 时若 ``config.api_key`` 非空，创建 ``CODEX_HOME`` 写好
    config.toml（含 ``[model_providers.<id>]``）。会话有工作目录时它放在工作目录下的
    ``.codex-home/``（同租户共享，见 :meth:`_create_codex_home`），codex 的会话
    记录跟着租户走；没有工作目录时才是 Pod 本地的临时目录。
    """

    card = CARD

    def __init__(self, config: CodexConfig | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._config = config or CodexConfig()
        # NdjsonProcess 双向通信进程（长驻，跨轮存活）。
        self._proc: NdjsonProcess | None = None
        self._frames: Any = None
        # harness 管理的 CODEX_HOME（工作目录下的，或没有工作目录时的临时目录）。
        self._codex_home: str | None = None
        # 任务目录（projects/<date>/<host_session_id>/{work,outputs}）。
        # 子进程 cwd = work/，outputs/ 是最终交付物目录（按会话加为可写根）。
        self._work_dir: str | None = None
        self._outputs_dir: str | None = None
        # MCP 配置覆盖串。
        self._mcp_overrides: tuple[str, ...] = ()
        # 续跑目标 + 已取到的 thread_id / turn_id。
        self._thread_id: str | None = None
        self._turn_id: str | None = None
        self._resumed_from: str | None = None
        # 本会话内已批准的工具（ALLOW_FOR_SESSION 时加入，后续不再追问）。
        self._session_allow: set[str] = set()
        # 宿主是否装备了审批通道。
        self._host_approval = False
        # 上一轮没等到终态就放弃了，CLI 那边可能还在跑。
        self._stale = False
        # 跨调用的取帧任务（和 claudecode 同构：同一时刻只有一个在途的取帧）。
        self._pending_read: "asyncio.Future[Any] | None" = None
        # 永不触发的事件，用作 wait_next 的"永不超时"占位。
        self._never = asyncio.Event()

    # ---------- 钩子一：开会话 ----------

    def _validate_context(self, context: HarnessContext) -> None:
        if context.resume_policy is ResumePolicy.REQUIRE_RESUME:
            checkpoint = context.checkpoint
            if checkpoint is None or not checkpoint.data.get("thread_id"):
                raise ProtocolError(
                    "codex: REQUIRE_RESUME but the checkpoint carries no thread_id"
                )

    async def _open_session(self, context: HarnessContext) -> str | None:
        """拉起 app-server 进程，做 initialize → thread/start 握手。

        和 exec 模式的根本差异：这里拉起一个长驻子进程并做 JSON-RPC 握手，
        exec 模式不拉进程（每轮拉一个新的一次性进程）。

        返回 thread_id（续跑时从 checkpoint 取，新开时从 thread/start 响应取）。
        """
        self._host_approval = HostCapability.TOOL_APPROVAL in context.host_capabilities
        resume_id = self._resume_target(context)

        if context.mcp_servers:
            self._mcp_overrides = mcp_overrides_for(context.mcp_servers)

        # 第三方端点：建 CODEX_HOME 写 config.toml。
        if self._config.api_key or self._config.api_base:
            self._codex_home = self._create_codex_home(context)

        # 建任务目录 projects/<date>/<host_session_id>/{work,outputs}。
        self._prepare_task_dirs(context)

        await self._launch(context, resume_id)
        self._resumed_from = resume_id

        # 握手：initialize → thread/start（或 thread/resume）
        await self._handshake(context, resume_id)

        return self._thread_id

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

    def _create_codex_home(self, context: HarnessContext) -> str:
        """会话有工作目录（上下文的 ``cwd``，宿主按租户给的那个目录）时，把它放在工作目录下的
        :data:`_CODEX_HOME_DIRNAME` 里：``<cwd>/.codex-home/``。同租户的所有会话共享这一份
        CODEX_HOME——codex 的会话记录（rollout）、threads 索引库（``state_5.sqlite``）都在里面，
        新会话能查到同租户的历史 thread。工作目录在持久卷上，Pod 重建后还能续跑。

        按租户（而不是按会话）分目录：codex 的写锁是 per-thread 的
        （``thread-writer-locks/<thread_id>.lock``），不同会话写不同 thread，锁不冲突；
        同租户共享一份 CODEX_HOME 才能保留跨会话历史。跨租户隔离由 cwd 不同保证。"""
        home = (
            os.path.join(context.cwd, _CODEX_HOME_DIRNAME)
            if context.cwd
            else tempfile.mkdtemp(prefix=_CODEX_HOME_PREFIX)
        )
        os.makedirs(home, exist_ok=True)
        toml = build_config_toml(self._config, mcp_overrides=self._mcp_overrides)
        with open(os.path.join(home, "config.toml"), "w", encoding="utf-8") as f:
            f.write(toml)
        return home

    def _prepare_task_dirs(self, context: HarnessContext) -> None:
        """建任务目录 ``projects/<date>/<host_session_id>/{work,outputs}``。

        对齐 agentserver 的 ``ProjectlessTaskWorkspace`` 布局：
        ``<tenant-root>/projects/<YYYY-MM-DD>/<chat-id>/{work,outputs}``。

        - ``work/``：子进程 cwd（临时工作目录），sandbox 默认可写。
        - ``outputs/``：最终交付物目录，按会话追加为可写根（codex thread/start
          的 ``config`` 参数，已验证 0.175.0）。

        没有租户工作目录时（context.cwd 为 None）退化为不建任务目录，
        子进程 cwd 仍用 context.cwd（None 时 NdjsonProcess 用 /tmp）。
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
        追加"中间文件放 work、成品放 outputs"的引导。
        """
        parts: list[str] = [context.system_prompt] if context.system_prompt else []
        if self._work_dir and self._outputs_dir:
            parts.append(
                "\n中间文件放在 work，未指定位置的成品放在 outputs。"
            )
        return "".join(parts)

    async def _launch(self, context: HarnessContext, resume_id: str | None) -> None:
        """拉起 app-server 子进程。开会话、续不上重试共用这一段。"""
        task_cwd = self._work_dir or context.cwd
        argv = build_argv(self._config, cwd=task_cwd)
        env = build_env(self._config, context.env, codex_home=self._codex_home)
        self._proc = NdjsonProcess(
            argv,
            cwd=task_cwd,
            env=env,
            max_line_bytes=self._config.max_line_bytes or DEFAULT_MAX_LINE_BYTES,
        )
        await self._proc.start()
        self._frames = self._proc.frames()
        self._stale = False
        self._pending_read = None

    async def _handshake(self, context: HarnessContext, resume_id: str | None) -> None:
        """JSON-RPC 握手：initialize → thread/start（或 thread/resume）。

        已验证（Codex 0.175.0）：app-server 启动后第一个请求必须是 initialize。
        握手期间可能有 notification 交错（configWarning 等），需要跳过。
        """
        proc = self._proc
        if proc is None:
            raise ProviderError("codex: process not started", category="provider_crash")

        # 1. initialize
        init_req = build_initialize_request(
            client_name="multi-harness",
            client_version="0.1.0",
            host_approval=self._host_approval,
        )
        await proc.send(init_req)
        init_resp = await self._read_response(init_req["id"], timeout=10.0)
        if init_resp is None:
            raise ProviderError(
                "codex: initialize handshake timed out", category="provider_crash"
            )

        # 2. thread/start 或 thread/resume
        task_cwd = self._work_dir or context.cwd
        writable = (self._outputs_dir,) if self._outputs_dir else ()
        if resume_id:
            thread_req = build_thread_resume_request(
                resume_id, self._config, cwd=task_cwd, extra_writable_roots=writable
            )
        else:
            thread_req = build_thread_start_request(
                self._config,
                cwd=task_cwd,
                base_instructions=self._task_instructions(context),
                extra_writable_roots=writable,
            )
        await proc.send(thread_req)
        thread_resp = await self._read_response(thread_req["id"], timeout=10.0)
        if thread_resp is None:
            raise ProviderError(
                "codex: thread/start handshake timed out", category="provider_crash"
            )

        # 从响应取 thread_id
        thread_id = wire.thread_id_of(thread_resp)
        if thread_id is None:
            # 可能是 error response
            if "error" in thread_resp:
                error = thread_resp.get("error") or {}
                msg = str(error.get("message") or "thread/start failed")
                if resume_id and _resume_not_found(msg):
                    # 续跑目标不存在，兜底新开
                    await self._reopen_fresh()
                    return
                raise ProviderError(
                    f"codex: thread/start failed: {msg}", category="provider_crash"
                )
            raise ProviderError(
                "codex: thread/start returned no thread_id", category="provider_crash"
            )

        self._thread_id = thread_id
        self.set_provider_session_id(thread_id)
        await self._publish_checkpoint()

    async def _read_response(
        self, expected_id: int | str, *, timeout: float = 10.0
    ) -> Mapping[str, Any] | None:
        """读帧直到拿到指定 id 的 JSON-RPC response。

        握手期间 notification 会交错（configWarning 等），需要跳过。
        超时返回 None。
        """
        proc = self._proc
        if proc is None or self._frames is None:
            return None
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            frame = await self._read_frame_with_timeout(remaining)
            if frame is None:
                return None
            # JSON-RPC response（有 id 无 method）
            if wire.is_jsonrpc_response(frame) and frame.get("id") == expected_id:
                return frame
            # notification 或其他 response，跳过（握手期间不处理事件）

    async def _read_frame_with_timeout(self, timeout: float) -> Any:
        """带超时地读一帧。超时返回 None。"""
        if self._frames is None:
            return None
        try:
            frame = await asyncio.wait_for(
                self._frames.__anext__(), timeout=timeout
            )
            return frame
        except (asyncio.TimeoutError, StopAsyncIteration):
            return None

    # ---------- 钩子二：关会话 ----------

    async def _close_session(self) -> None:
        """关掉长驻子进程，清掉 Pod 本地的那份临时 CODEX_HOME。"""
        if self._proc is not None:
            await self._proc.close()
            self._proc = None
        self._frames = None
        self._pending_read = None
        await self._cleanup_codex_home()

    async def _cleanup_codex_home(self) -> None:
        """只删 Pod 本地的临时目录。

        工作目录下的那份不删：codex 的会话记录（rollout）在里面，会话被回收或 Pod 重建之后
        还要靠它续跑。它跟着租户目录走，删租户时才一起没。
        """
        path = self._codex_home
        self._codex_home = None
        if path is not None and os.path.basename(path).startswith(_CODEX_HOME_PREFIX):
            await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    # ---------- 钩子三：跑一轮 ----------

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        """发 turn/start，读事件流到终态。

        和 exec 模式的根本差异：这里复用长驻子进程发 JSON-RPC turn/start，
        exec 模式每轮拉一个新进程。approval ServerRequest 在读帧循环里处理。
        """
        if self._proc is None or self._frames is None:
            raise ProviderError("codex: session is not open", category="provider_crash")

        if self._stale:
            # 上一轮没等到终态就放弃了，CLI 那边可能还在跑。先把残余帧读到终态帧
            # 为止，否则那个迟到的 turn/completed 会被当成本轮的终态——本轮会瞬间"结束"。
            self._stale = False
            if not await self._drain_stale():
                raise ProviderError(
                    "codex did not settle after an abort", category="provider_crash"
                )

        acc = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
        try:
            return await self._run_turn(turn, acc, wire.TurnState())
        except _ProcessGone as exc:
            resumed = self._resumed_from
            self._resumed_from = None
            if exc.resume_lost or (resumed is not None and _resume_not_found(exc.stderr_tail)):
                # 续跑目标丢失（Pod 重建后 rollout 不在了）。丢掉旧身份，
                # 新开一个会话，把这一轮原样重跑。
                await self._reopen_fresh()
                retry = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
                try:
                    return await self._run_turn(turn, retry, wire.TurnState())
                except _ProcessGone as again:
                    exc = again
                    acc = retry
            return TurnPhase.FAILED, acc.build_failed(
                message=(
                    f"codex app-server exited mid-turn; stderr tail: "
                    f"{_sanitize_stderr(exc.stderr_tail[-_STDERR_TAIL_CHARS:])}"
                ),
                category="provider_crash",
            )

    async def _run_turn(
        self, turn: PendingTurn, acc: TurnAccumulator, state: wire.TurnState
    ) -> tuple[TurnPhase, TurnResult]:
        """发 turn/start，读帧到终态。"""
        assert self._proc is not None
        assert self._thread_id is not None

        # 发 turn/start
        turn_req = build_turn_start_request(
            self._thread_id,
            turn.content.text or "",
            approval_policy=self._config.approval_policy,
        )
        await self._proc.send(turn_req)

        abort_deadline: float | None = None
        while True:
            if turn.stop_requested:
                return self._abort_result(turn, acc)

            if turn.abort_requested and abort_deadline is None:
                abort_deadline = time.monotonic() + ABORT_GRACE_SECONDS

            frame = await self._next_frame(turn.abort_event, abort_deadline)
            if frame is _NO_FRAME:
                if (
                    turn.abort_requested
                    and abort_deadline is not None
                    and time.monotonic() >= abort_deadline
                ):
                    # 中断发出后 codex 没在宽限期内收尾。不再等，这一轮按中断结算。
                    self._stale = True
                    return self._abort_result(turn, acc)
                continue

            # turn/start 的 response：取 turn_id
            reported_turn = wire.turn_id_of(frame)
            if reported_turn is not None:
                self._turn_id = reported_turn

            # thread_id 可能在某些 notification 里更新（一般不会，但防御性处理）
            reported_thread = wire.thread_id_of(frame)
            if reported_thread is not None and reported_thread != self._thread_id:
                self._thread_id = reported_thread
                self.set_provider_session_id(reported_thread)
                await self._publish_checkpoint()

            mapped = wire.apply_frame(frame, acc, state)

            # approval ServerRequest
            if mapped.control_request is not None:
                await self._handle_control_request(mapped.control_request, turn)

            for payload in mapped.events:
                await self.emit(payload, turn_id=turn.turn_id)

            if mapped.terminal:
                if self._resumed_from is not None and wire.is_turn_failed(frame):
                    # 续跑后的第一轮就失败：看看是不是因为"要续的会话不存在"
                    # 退出的。
                    if self._proc is not None:
                        await self._proc.settle(SETTLE_TIMEOUT_SECONDS)
                    if _resume_not_found(self._stderr_tail()):
                        raise _ProcessGone(self._stderr_tail())
                self._resumed_from = None
                return self._finish(turn, acc, frame)

    async def _next_frame(
        self, abort_event: asyncio.Event, deadline: float | None
    ) -> Any:
        """取下一帧；中断信号或超时先到时返回 :data:`_NO_FRAME`。

        取帧任务在放弃等待后**保留**：异步生成器同一时刻只能有一个在途的取帧，
        下一轮（或排干残余帧时）接着等它，而不是另起一个。
        """
        if self._pending_read is None:
            if self._frames is None:
                raise _ProcessGone("")
            self._pending_read = asyncio.ensure_future(self._frames.__anext__())
            self._pending_read.add_done_callback(_consume_exception)
        read = self._pending_read

        if deadline is None:
            ready = await self.wait_next(read, abort_event)
        else:
            ready = await self.wait_next(
                read, self._never, timeout=max(0.0, deadline - time.monotonic())
            )
        if not ready:
            return _NO_FRAME

        self._pending_read = None
        try:
            return read.result()
        except StopAsyncIteration as exc:
            # stdout 关闭不等于 stderr 读完，而且为什么退出往往写在 stderr 的最后几行。
            proc = self._proc
            if proc is not None:
                await proc.settle(SETTLE_TIMEOUT_SECONDS)
            raise _ProcessGone(self._stderr_tail()) from exc

    async def _drain_stale(self) -> bool:
        """把上一轮的残余帧读到终态帧为止。

        Returns:
            是否读到了终态帧。进程已经退出也算——那种情况下一轮会以进程退出收尾。
        """
        deadline = time.monotonic() + DRAIN_TIMEOUT_SECONDS
        while True:
            frame = await self._next_frame(self._never, deadline)
            if frame is _NO_FRAME:
                return False
            try:
                if wire.is_turn_terminal(frame):
                    return True
                # 残余帧里夹着待答复的请求：会话正在被中断，不能放行，也不能不回。
                if wire.is_control_request(frame):
                    await self._refuse_without_host(frame, reason="turn aborted")
            except _ProcessGone:
                return True

    def _finish(
        self,
        turn: PendingTurn,
        acc: TurnAccumulator,
        frame: Mapping[str, Any],
    ) -> tuple[TurnPhase, TurnResult]:
        """根据终态帧判定轮次结果。"""
        kind, detail = wire.result_to_outcome(frame)

        if kind == "completed":
            return TurnPhase.FINISHED, acc.build_completed()
        if kind == "interrupted":
            return TurnPhase.ABORTED, acc.build_interrupted(
                kind=TerminationKind.USER_ABORT,
                reason=detail.get("reason"),
            )
        # failed
        return TurnPhase.FAILED, acc.build_failed(
            message=str(detail.get("message") or "codex failed"),
            category=str(detail.get("category") or "unknown"),
            code=detail.get("code"),
        )

    def _abort_result(
        self, turn: PendingTurn, acc: TurnAccumulator
    ) -> tuple[TurnPhase, TurnResult]:
        kind = (
            TerminationKind.HARNESS_STOP if turn.stop_requested else TerminationKind.USER_ABORT
        )
        return TurnPhase.ABORTED, acc.build_interrupted(kind=kind)

    # ---------- 可选能力：中断 ----------

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        """请求中断（已验证）。

        发 turn/interrupt JSON-RPC，codex 会在几十毫秒内发 turn/completed
        （status: interrupted）收尾。读循环随后在宽限期内等终态帧。
        """
        proc = self._proc
        if proc is None or self._thread_id is None or self._turn_id is None:
            return
        try:
            await proc.send(
                build_turn_interrupt_request(self._thread_id, self._turn_id)
            )
        except ProviderError:
            # 进程已经没了。这一轮会以"进程中途退出"收尾，不用再做什么。
            return

    # ---------- 可选能力：STEER ----------

    async def _steer(
        self, turn: PendingTurn, content: Any, *, message_id: str
    ) -> bool:
        """执行中插话（已验证）。

        发 turn/steer JSON-RPC，往正在进行的 turn 注入新输入。
        codex 会把新输入并入当前 turn 的上下文，不会中断当前 turn。

        送不出去就抛错，**不能静默返回**：宿主看到这里正常返回，就会给前端回"已
        接收"；悄悄丢掉的话，页面上那句插话永远等不到下文。codex 还没报 turn/started
        的那个窗口里 ``_turn_id`` 是空的，按"这一轮已经结束"处理，宿主会改把它排到
        下一轮。
        """
        proc = self._proc
        if proc is None or self._thread_id is None or self._turn_id is None:
            raise HarnessStateError("codex: the turn is not ready to take a steer")
        text = ""
        if hasattr(content, "text"):
            text = content.text or ""
        elif isinstance(content, str):
            text = content
        if not text:
            raise ProviderError("codex: steer needs text", category="invalid_request")
        await proc.send(
            build_turn_steer_request(self._thread_id, self._turn_id, text)
        )
        # 已并入当前轮：回复继续出在当前轮的流上（真 steer）。
        return True

    # ---------- 控制通道：工具审批 ----------

    async def _refuse_without_host(self, frame: Mapping[str, Any], *, reason: str) -> None:
        """不经过宿主，直接回绝一个 ServerRequest（审批，或宿主不支持的交互）。

        用于两种情形：这一轮正在中止，以及上一轮遗留下来、还没答复的请求。两种情形下都
        不能放行，也不能不回——codex 还在等这一条。
        """
        proc = self._proc
        request_id = frame.get("id")
        if proc is None or request_id is None:
            return
        method = str(frame.get("method") or "")
        if wire.is_approval_request(frame):
            response = build_approval_response(
                request_id, ApprovalDecision.DENY, method=method, reason=reason
            )
        else:
            response = build_refusal_response(request_id, method=method, message=reason)
        await proc.send(response)

    async def _handle_control_request(
        self, frame: Mapping[str, Any], turn: PendingTurn
    ) -> None:
        """接住 codex 的 ServerRequest 并回答。

        审批请求（命令执行、文件修改）转给宿主：codex 问的是"这个工具/命令能不能用"，
        宿主的答案是允许、拒绝或"本会话内都放行"。答复必须翻译成 codex 认得的词
        （见 :func:`build_approval_response`）。

        其余四种（申请额外权限、向用户提问、MCP 表单、动态工具调用）不是审批，宿主的
        审批卡片回答不了。它们同样必须回——不回 codex 就一直等——所以按各自的格式
        回一个拒绝，并产出一条诊断事件。
        """
        proc = self._proc
        if proc is None:
            return

        request_id = frame.get("id")
        if request_id is None:
            return

        method = str(frame.get("method") or "")

        # 这一轮已经在中止：不再打扰宿主（用户点了停止之后，不该再冒出一张审批卡片），直接回绝。
        if turn.abort_requested or turn.stop_requested:
            await self._refuse_without_host(frame, reason="turn aborted")
            return

        if not wire.is_approval_request(frame):
            await self.emit(
                DiagnosticEvent(
                    level=DiagnosticLevel.WARNING,
                    message=f"codex {method}: this host cannot answer it; declining",
                    data={"request_id": request_id},
                ),
                turn_id=turn.turn_id,
            )
            await proc.send(build_refusal_response(request_id, method=method))
            return

        parsed = wire.parse_approval_request(frame)
        tool_name = str(parsed.get("tool_name") or "")
        arguments = parsed.get("arguments") or {}
        kind = str(parsed.get("kind") or "unknown")

        # 本会话已批准的工具，直接放行
        if tool_name and tool_name in self._session_allow:
            await proc.send(
                build_approval_response(request_id, ApprovalDecision.ALLOW, method=method)
            )
            return

        # 构造 ToolApprovalRequest 转发给宿主
        response = await self.request_interaction(
            ToolApprovalRequest(
                request_id=str(request_id),
                turn_id=turn.turn_id,
                tool_name=tool_name,
                arguments=dict(arguments) if isinstance(arguments, Mapping) else {},
                call_id=None,
                title=str(parsed.get("title") or tool_name),
                description=str(parsed.get("description") or ""),
                provider_data={
                    "kind": kind,
                    "method": parsed.get("method"),
                    "raw_params": parsed.get("raw_params"),
                },
            )
        )

        if response is None:
            # 宿主没装审批通道。不能当成批准——这正是治理被旁路的根因。
            await self.emit(
                DiagnosticEvent(
                    level=DiagnosticLevel.WARNING,
                    message=f"no host approval channel; denying {kind} {tool_name!r}",
                ),
                turn_id=turn.turn_id,
            )
            await proc.send(
                build_approval_response(
                    request_id,
                    ApprovalDecision.DENY,
                    method=method,
                    reason="no host approval channel",
                )
            )
            return

        assert isinstance(response, ToolApprovalResponse)
        decision = response.decision

        # 把宿主的决定翻译成 codex 认得的词（按请求的 method 选新旧协议）
        if decision in (ApprovalDecision.ALLOW, ApprovalDecision.ALLOW_FOR_SESSION):
            if decision is ApprovalDecision.ALLOW_FOR_SESSION and tool_name:
                self._session_allow.add(tool_name)
            await proc.send(build_approval_response(request_id, decision, method=method))
            return

        # DENY 或 ABORT
        await proc.send(
            build_approval_response(
                request_id, decision, method=method, reason=response.reason
            )
        )
        if decision is ApprovalDecision.ABORT:
            # "拒绝并中止整轮"。答复里的 cancel（旧协议是 abort）本身就会让 codex 把这一轮
            # 以 interrupted 收尾，这里不再补发 turn/interrupt：那一轮可能已经结束，codex 会对
            # 多余的中断回一个错误响应，这条响应没人读，会被下一轮当成自己的第一帧。
            # 只记下"这一轮在中止"，读循环据此留出宽限期；codex 没在宽限期内收尾就按中断结算。
            turn.abort_requested = True
            turn.abort_mode = AbortMode.GRACEFUL
            turn.abort_event.set()

    # ---------- 续跑兜底 ----------

    async def _reopen_fresh(self) -> None:
        """丢掉续不上的旧身份，新开一个会话。

        和 exec 模式不同：app-server 要重新拉起进程 + 重新握手。
        """
        context = self.context
        if context is None:
            raise ProviderError("codex: session context is missing", category="provider_crash")
        await self._close_session()
        self._resumed_from = None
        self._thread_id = None
        self._turn_id = None
        # 重新建 CODEX_HOME（旧的可能已经不在了）
        if self._config.api_key or self._config.api_base:
            self._codex_home = self._create_codex_home(context)
        self._prepare_task_dirs(context)
        await self._launch(context, None)
        await self._handshake(context, None)

    # ---------- 检查点 ----------

    def _checkpoint_data(self) -> Mapping[str, Any] | None:
        """只存 thread_id——codex 的对话状态在 rollout 文件里。

        rollout 文件在 ``CODEX_HOME`` 下。``CODEX_HOME`` 按会话放在工作目录下（见
        :meth:`_create_codex_home`），工作目录在持久卷上时换副本也能续跑；不在的话换了副本
        就找不到 rollout 文件，续跑会退化成新开一个会话。无论哪种情况，``_execute_turn``
        都会在续不上时兜底新开。
        """
        if self._thread_id is None:
            return None
        return {"thread_id": self._thread_id}

    def _stderr_tail(self) -> str:
        """stderr 尾巴。*外发给用户前必须脱敏**——子进程环境里有凭证。"""
        return self._proc.stderr_tail()[-_STDERR_TAIL_CHARS:] if self._proc is not None else ""
