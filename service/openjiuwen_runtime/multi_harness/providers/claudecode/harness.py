"""Claude Code 适配器：三个钩子 + 控制通道。

对照"接一个大厨要写什么"：本模块就是那三个必须实现的钩子，其余全在框架里。
事件翻译在 :mod:`.mapping`，命令行拼装在 :mod:`.options`——那两块是不可压缩的
厂商知识，这里只做编排。

**已验证的关键事实**（Claude Code 2.1.332，决定了本模块的形状）：

- CLI 跨轮存活，``session_id`` 不变，每轮以一个 ``result`` 帧结束。所以
  :meth:`_open_session` 只拉起一次子进程，:meth:`_execute_turn` 写一帧输入然后读到
  ``result`` 为止。
- 助手消息帧与流式增量内容重复，必须经累加器去重。
- 工具审批是 stdout 上的 ``control_request``（``subtype=can_use_tool``），宿主经 stdin
  回 ``control_response``；放行之后工具才真的执行。
- 中断是 stdin 上的 ``control_request``（``subtype=interrupt``），CLI 几十毫秒内让
  这一轮以 ``result`` 帧收尾。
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
from ...contract.errors import ProtocolError, ProviderError
from ...contract.events import (
    DiagnosticEvent,
    DiagnosticLevel,
    ProviderEvent,
    TurnPhase,
)
from ...contract.interactions import (
    ApprovalDecision,
    ToolApprovalRequest,
    ToolApprovalResponse,
)
from ...contract.protocol import AbortMode, HarnessContext, HarnessInput, ResumePolicy
from ...contract.results import TerminationKind, TurnResult
from ...kit.accumulator import TurnAccumulator
from ...kit.ndjson import DEFAULT_MAX_LINE_BYTES, NdjsonProcess
from ...kit.turn_runtime import PendingTurn, SerialTurnHarness
from . import mapping as wire
from .options import (
    ClaudeCodeConfig,
    build_argv,
    build_env,
    derive_session_id,
    mcp_config_payload,
)

__all__ = ["ClaudeCodeHarness", "CARD", "ABORT_GRACE_SECONDS"]

#: 租户目录名前缀。对齐 agentserver 的 ``profile_<tenant_key>`` 命名。
#: server.py 的 factory 用 ``f"{prefix}{tenant.key}"`` 拼租户目录名。
TENANT_DIR_PREFIX = "claude_"

CARD = HarnessCard(
    name="claudecode",
    implementation_version="0.2.0",
    capabilities=frozenset(
        {
            Capability.PERSISTENT_SESSION,
            Capability.CHECKPOINT,
            Capability.GRACEFUL_ABORT,
            Capability.STEER,  # 伪 steer：先停再发
            Capability.MCP_TOOLS,
            Capability.ENDPOINT_MODELS,
            Capability.MODEL_SELECTION,
        }
    ),
    optional_host_capabilities=frozenset(
        {
            HostCapability.TOOL_APPROVAL,
            HostCapability.CHECKPOINT_SINK,
            HostCapability.MCP_SERVERS,
        }
    ),
    # 已验证：每个会话拖一个 CLI 子进程。会话层的资源闸门按这个算进程内上限——
    # 100 个并发会话就是 100 个 node 进程，按"会话数"计量的闸门看不见这件事。
    resource_profile=ResourceProfile(subprocesses=1, rss_mb=350),
    accepted_manifest_sections=frozenset({"prompt", "skills", "mcps", "model"}),
    tenant_dir_prefix=TENANT_DIR_PREFIX,
)

#: 发出中断后给 CLI 多长时间自己收尾。超时就不等了：这一轮按中断结算，CLI 随后
#: 吐出的残余帧在下一轮开始前排干。实测中断到终态帧是几十毫秒，所以这个值只在
#: CLI 已经不听话时才会用到。
ABORT_GRACE_SECONDS = 5.0

#: 下一轮开始前，等上一轮残余帧排干的时限。
DRAIN_TIMEOUT_SECONDS = 15.0

#: stdout 关闭之后等进程退出、读完 stderr 的时限。
SETTLE_TIMEOUT_SECONDS = 2.0

#: Pod 本地的临时配置目录名前缀（会话没有工作目录时才用）。
_CLAUDE_CONFIG_PREFIX = "claude-harness-"

#: 配置目录在会话工作目录下的子目录名。
_CLAUDE_CONFIG_DIRNAME = ".claude-home"





class _ProcessGone(Exception):
    """子进程在轮次中途退出了。"""

    def __init__(self, stderr_tail: str) -> None:
        super().__init__("claude code exited mid-turn")
        self.stderr_tail = stderr_tail


_NO_FRAME = object()


def _consume_exception(task: "asyncio.Future[Any]") -> None:
    """没人取结果的取帧任务不留"异常未被读取"的告警。"""
    if not task.cancelled():
        task.exception()


class ClaudeCodeHarness(SerialTurnHarness):
    """驱动 Claude Code CLI 的适配器。

    直接说 CLI 的 ``stream-json`` 双向协议，不经过厂商 SDK：不把一个巨大的平台相关
    依赖包带进服务镜像，CLI 版本由镜像显式钉住，子进程的环境变量和配置来源也完全
    由这里掌控。代价是审批和中断这两条控制通道要自己接——帧形状都已对真实二进制
    验证（见 :mod:`.mapping`）。
    """

    card = CARD

    def __init__(self, config: ClaudeCodeConfig | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._config = config or ClaudeCodeConfig()
        self._proc: NdjsonProcess | None = None
        self._frames: Any = None
        self._mcp_file: str | None = None
        # harness 管理的 CLAUDE_CONFIG_DIR（工作目录下的，或没有工作目录时的临时目录）。
        self._config_dir: str | None = None
        # 任务目录（projects/<date>/<host_session_id>/{work,outputs}）。
        # 子进程 cwd = work/，outputs/ 是最终交付物目录（--add-dir 加为可写根）。
        self._work_dir: str | None = None
        self._outputs_dir: str | None = None
        self._session_allow: set[str] = set()
        self._host_approval = False
        self._resumed_from: str | None = None
        self._stale = False
        #: 正在执行的轮次的累加器（_execute_turn 里维护）。伪 steer 要在打断当前轮
        #: 之前给它标记输入边界，见 _steer。
        self._active_acc: TurnAccumulator | None = None
        self._pending_read: "asyncio.Future[Any] | None" = None
        self._never = asyncio.Event()

    # ---------- 钩子一：开会话 ----------

    def _validate_context(self, context: HarnessContext) -> None:
        if context.resume_policy is ResumePolicy.REQUIRE_RESUME:
            checkpoint = context.checkpoint
            if checkpoint is None or not checkpoint.data.get("provider_session_id"):
                raise ProtocolError(
                    "claudecode: REQUIRE_RESUME but the checkpoint carries no session id"
                )

    async def _open_session(self, context: HarnessContext) -> str | None:
        self._host_approval = HostCapability.TOOL_APPROVAL in context.host_capabilities
        resume_id = self._resume_target(context)
        self._config_dir = self._create_config_dir(context)
        self._prepare_task_dirs(context)
        await self._launch(context, resume_id)
        self._resumed_from = resume_id

        # **已验证**：这家 CLI 在收到第一条输入之前不输出任何东西——包括 system/init。
        # 所以这里不能等 init，否则就是"适配器等 init、CLI 等输入"的死锁。
        # 先返回确定性派生的标识（这正是派生要确定性的原因），等第一轮读到 init
        # 帧再用真值校正（见 _run_turn）。
        if resume_id:
            return resume_id
        return derive_session_id(
            host_session_id=context.host_session_id, agent_id=context.agent_id
        )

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
        value = checkpoint.data.get("provider_session_id")
        return str(value) if value else None

    def _create_config_dir(self, context: HarnessContext) -> str:
        """会话有工作目录（上下文的 ``cwd``，宿主按租户给的那个目录）时，把它放在工作
        目录下的 :data:`_CLAUDE_CONFIG_DIRNAME` 里：``<cwd>/.claude-home/``。
        同租户的所有会话共享这一份 CLAUDE_CONFIG_DIR——对话记录、技能、MCP 配置都在里面，
        新会话能查到同租户的历史。工作目录在持久卷上，Pod 重建后还能续跑。"""
        home = (
            os.path.join(context.cwd, _CLAUDE_CONFIG_DIRNAME)
            if context.cwd
            else tempfile.mkdtemp(prefix=_CLAUDE_CONFIG_PREFIX)
        )
        os.makedirs(home, exist_ok=True)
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
        追加"中间文件放 work、成品放 outputs"的引导。
        """
        parts: list[str] = [context.system_prompt] if context.system_prompt else []
        if self._work_dir and self._outputs_dir:
            parts.append(
                "\n中间文件放在 work，未指定位置的成品放在 outputs。"
            )
        return "".join(parts)

    async def _launch(self, context: HarnessContext, resume_id: str | None) -> None:
        """拉起子进程。开会话与"续不上、新开重试"共用这一段。"""
        fresh_id = (
            None
            if resume_id
            else derive_session_id(
                host_session_id=context.host_session_id, agent_id=context.agent_id
            )
        )
        if context.mcp_servers and self._mcp_file is None:
            self._mcp_file = self._write_mcp_config(context)

        task_cwd = self._work_dir or context.cwd
        extra_dirs = (self._outputs_dir,) if self._outputs_dir else ()
        argv = build_argv(
            self._config,
            session_id=fresh_id,
            resume_session_id=resume_id,
            system_prompt=self._task_instructions(context),
            mcp_config_file=self._mcp_file,
            host_approval=self._host_approval,
            extra_add_dirs=extra_dirs,
        )
        self._proc = NdjsonProcess(
            argv,
            cwd=task_cwd,
            env=build_env(self._config, context.env, config_dir=self._config_dir),
            max_line_bytes=self._config.max_line_bytes or DEFAULT_MAX_LINE_BYTES,
        )
        await self._proc.start()
        self._frames = self._proc.frames()
        self._stale = False
        self._pending_read = None

    def _write_mcp_config(self, context: HarnessContext) -> str:
        payload = mcp_config_payload(context.mcp_servers)
        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".mcp.json", delete=False, encoding="utf-8"
        )
        with handle:
            json.dump(payload, handle, ensure_ascii=False)
        return handle.name

    # ---------- 钩子二：关会话 ----------

    async def _close_session(self) -> None:
        if self._proc is not None:
            await self._proc.close()
            self._proc = None
        self._frames = None
        self._pending_read = None
        if self._mcp_file:
            try:
                os.unlink(self._mcp_file)
            except OSError:
                pass
            self._mcp_file = None
        await self._cleanup_config_dir()

    async def _cleanup_config_dir(self) -> None:
        """只删 Pod 本地的临时目录。

        工作目录下的那份不删：对话记录在里面，会话被回收或 Pod 重建之后还要靠它续跑。
        """
        path = self._config_dir
        self._config_dir = None
        if path is not None and os.path.basename(path).startswith(_CLAUDE_CONFIG_PREFIX):
            await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    # ---------- 钩子三：跑一轮 ----------

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        if self._proc is None or self._frames is None:
            raise ProviderError("claudecode: session is not open", category="provider_crash")

        if self._stale:
            # 上一轮没等到终态就放弃了，CLI 那边可能还在跑。先把残余帧读到终态帧
            # 为止，否则那个迟到的 result 会被当成本轮的终态——本轮会瞬间"结束"。
            self._stale = False
            if not await self._drain_stale():
                raise ProviderError(
                    "claude code did not settle after an abort", category="provider_crash"
                )

        acc = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
        self._active_acc = acc
        try:
            return await self._run_turn(turn, acc, wire.TurnState())
        except _ProcessGone as exc:
            resumed = self._resumed_from
            self._resumed_from = None
            if resumed is not None and wire.resume_not_found(exc.stderr_tail):
                # 检查点指向的对话在这台机器上已经不在了（Pod 重建过）。丢掉旧身份，
                # 新开一个会话，把这一轮原样重跑。代价是之前的上下文没了，但比这个
                # 会话从此每次发消息都以同样方式失败强。
                #
                # 只有确认是这个原因才新开：别的崩溃如果也走这里，会白白丢掉一个
                # 还能续上的会话身份。
                await self._reopen_fresh()
                retry = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
                self._active_acc = retry
                try:
                    return await self._run_turn(turn, retry, wire.TurnState())
                except _ProcessGone as again:
                    exc = again
                    acc = retry
            return TurnPhase.FAILED, acc.build_failed(
                message=f"claude code exited mid-turn; stderr tail: {exc.stderr_tail[-800:]}",
                category="provider_crash",
            )
        finally:
            self._active_acc = None

    async def _run_turn(
        self, turn: PendingTurn, acc: TurnAccumulator, state: wire.TurnState
    ) -> tuple[TurnPhase, TurnResult]:
        assert self._proc is not None
        await self._proc.send(wire.user_input_frame(turn.content.text, turn.content.blocks))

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
                    # 中断发出后 CLI 没在宽限期内收尾。不再等，这一轮按中断结算。
                    self._stale = True
                    return self._abort_result(turn, acc)
                continue

            # 已验证：CLI 的 system/init 随第一轮一起来，带真实会话标识。
            reported = wire.session_id_of(frame)
            if reported is not None and reported != self.provider_session_id:
                self.set_provider_session_id(reported)
                await self._publish_checkpoint()

            mapped = wire.apply_frame(frame, acc, state)

            if mapped.control_request is not None:
                await self._handle_control_request(mapped.control_request, turn)

            for payload in mapped.events:
                await self.emit(payload, turn_id=turn.turn_id)

            if mapped.terminal:
                if self._resumed_from is not None and self._turn_failed(frame):
                    # 续跑后的第一轮就失败：看一眼进程是不是因为"要续的对话不存在"
                    # 退出的（已验证：这种情况 CLI 先吐一个出错的 result 帧再退出，
                    # 原因只写在 stderr 上）。标记要留给 _execute_turn 判断，不能先清。
                    await self._proc.settle(SETTLE_TIMEOUT_SECONDS)
                    if wire.resume_not_found(self._stderr_tail()):
                        raise _ProcessGone(self._stderr_tail())
                self._resumed_from = None
                return self._finish(turn, acc, frame)

    @staticmethod
    def _turn_failed(frame: Mapping[str, Any]) -> bool:
        outcome, _ = wire.result_to_outcome(frame)
        return outcome == "failed"

    async def _next_frame(
        self, abort_event: asyncio.Event, deadline: float | None
    ) -> Any:
        """取下一帧；中止信号或超时先到时返回 :data:`_NO_FRAME`。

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
            # stdout 关闭不等于 stderr 读完，而"为什么退出"写在 stderr 的最后几行。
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
                request_id = str(frame.get("request_id") or "")
                if frame.get("type") == "control_request" and request_id:
                    # 残余帧里夹着审批请求：会话正在被中止，不能放行。
                    await self._proc.send(  # type: ignore[union-attr]
                        wire.control_response_frame(
                            request_id, {"behavior": "deny", "message": "turn aborted"}
                        )
                    )
            except _ProcessGone:
                return True

    def _finish(
        self,
        turn: PendingTurn,
        acc: TurnAccumulator,
        frame: Mapping[str, Any],
    ) -> tuple[TurnPhase, TurnResult]:
        outcome, detail = wire.result_to_outcome(frame)
        # CLI 的 result 字段只是**最后一段**文字，留作排查用。这一轮的完整回答是流式
        # 累计出来的全部段落：界面收尾时会用它整体替换正在显示的气泡，所以只能给全的。
        acc.note(cli_result=detail.get("final_text"))

        if outcome == "completed":
            return TurnPhase.FINISHED, acc.build_completed()
        if outcome == "interrupted":
            # 中断时把已经输出的半截文字带出去，界面上不留一个空气泡。
            return TurnPhase.ABORTED, acc.build_interrupted(
                kind=detail.get("kind", TerminationKind.PROVIDER),
                reason=detail.get("reason"),
            )
        return TurnPhase.FAILED, acc.build_failed(
            message=str(detail.get("message") or "claude code failed"),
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

    # ---------- 可选能力：STEER（伪 steer：先停再发）----------

    async def _steer(
        self, turn: PendingTurn, content: HarnessInput, *, message_id: str
    ) -> bool:
        """执行中插话（伪 steer）。

        Claude Code CLI 不支持往进行中的 turn 注入输入（实测确认：第二帧
        ``user_input`` 被排队成下一个 turn，不会并入当前 turn）。这里用"先停再发"
        模拟 steer 的用户可见效果：

        1. 先给当前轮的累加器标记输入边界——已产出的回答属于插话前的气泡，
           interrupted 终态不得把它们拼进插话后的回复（与 codex 侧在 userMessage
           时调 ``mark_input_boundary`` 同理）。
        2. 优雅中断当前轮——CLI 自己收尾，给已生成的部分输出（interrupted 终态）。

        基类 ``send(STEER)`` 在本方法返回后会 ``emit InputEvent(turn_id=turn.turn_id)``
        ——也就是当前轮的事件流。所以插话会以 ``chat.input_received`` 帧出现在当前轮
        的 SSE 流里（在 interrupted 终态帧之前），前端据此把插话画成用户气泡。

        与 codex 真 steer 的差异：codex 把插话并入当前轮（返回 ``True``），回复继续
        出在当前轮的流上；这里插话不由本 Harness 落地——返回 ``False``，宿主会把
        这句插话登记为**父请求的待回落轮次**：父请求在本轮终态后接棒把它提交成新轮，
        回复仍从父请求那条流里出（前端只渲染父流；若从插话请求自己的流出，线上实测
        用户看不到任何输出）。所以这里**不能**自己往 ``_queue`` 排队，否则宿主再提交
        一次就是两轮。

        送不出去就抛错，不能静默返回：宿主看到正常返回就会给前端回"已接收"。
        """
        text = ""
        if hasattr(content, "text"):
            text = content.text or ""
        elif isinstance(content, str):
            text = content
        if not text:
            raise ProviderError("claudecode: steer needs text", category="invalid_request")

        acc = self._active_acc
        if acc is not None:
            acc.mark_input_boundary()

        # 优雅中断当前轮：设状态 + 往 stdin 写 interrupt 帧。
        # _interrupt_turn 不需要 _lock（只写一帧 stdin），在 _steer（持锁）里调它是安全的。
        turn.abort_requested = True
        turn.abort_mode = AbortMode.GRACEFUL
        turn.abort_event.set()
        await self._interrupt_turn(turn, AbortMode.GRACEFUL)
        return False

    # ---------- 可选能力：中止 ----------

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        """请求中止（已验证）。

        让 CLI 自己把这一轮收尾，而不是宿主单方面宣布结束：后者会把 CLI 正在生成的
        内容留到下一轮，污染那一轮的输出。读循环随后在宽限期内等它的终态帧。
        """
        proc = self._proc
        if proc is None:
            return
        try:
            await proc.send(wire.interrupt_request_frame(f"abort-{turn.turn_id}"))
        except ProviderError:
            # 进程已经没了。这一轮会以"进程中途退出"收尾，不用再做什么。
            return

    # ---------- 控制通道：工具审批 ----------

    async def _handle_control_request(
        self, frame: Mapping[str, Any], turn: PendingTurn
    ) -> None:
        """接住 CLI 的控制请求并回答（帧形状已验证）。

        CLI 问的是"这个工具能不能用"，宿主的答复是放行、拒绝或"本次会话内都放行"。
        认不出的控制请求一律拒绝并产出一个诊断事件：没认出帧就默认放行，等于绕过
        宿主的全部权限治理。
        """
        proc = self._proc
        if proc is None:
            return

        request_id = str(frame.get("request_id") or "")
        request = frame.get("request")
        subtype = ""
        if isinstance(request, Mapping):
            subtype = str(request.get("subtype") or frame.get("subtype") or "")

        if not request_id or not isinstance(request, Mapping) or subtype != "can_use_tool":
            await self.emit(
                DiagnosticEvent(
                    level=DiagnosticLevel.WARNING,
                    message=f"unrecognised control_request (subtype={subtype!r}); denying",
                    data={"request_id": request_id},
                ),
                turn_id=turn.turn_id,
            )
            await self.emit(ProviderEvent(provider=self.card.name, event_type="control_request", payload=dict(frame)))
            if request_id:
                await proc.send(
                    wire.control_response_frame(
                        request_id, {"behavior": "deny", "message": "host could not parse the request"}
                    )
                )
            return

        tool_name = str(request.get("tool_name") or request.get("name") or "")
        arguments = request.get("input") if isinstance(request.get("input"), Mapping) else {}

        if tool_name and tool_name in self._session_allow:
            await proc.send(
                wire.control_response_frame(
                    request_id, {"behavior": "allow", "updatedInput": dict(arguments)}
                )
            )
            return

        response = await self.request_interaction(
            ToolApprovalRequest(
                request_id=request_id,
                turn_id=turn.turn_id,
                tool_name=tool_name,
                arguments=dict(arguments),
                call_id=str(request.get("tool_use_id") or "") or None,
                title=str(request.get("description") or tool_name),
                description=str(request.get("description") or ""),
                provider_data={
                    "display_name": request.get("display_name"),
                    "blocked_path": request.get("blocked_path"),
                    "permission_suggestions": request.get("permission_suggestions"),
                },
            )
        )

        if response is None:
            # 宿主没装审批通道。不能当成批准——这正是治理被旁路的根因。
            await self.emit(
                DiagnosticEvent(
                    level=DiagnosticLevel.WARNING,
                    message=f"no host approval channel; denying tool {tool_name!r}",
                ),
                turn_id=turn.turn_id,
            )
            await proc.send(
                wire.control_response_frame(
                    request_id, {"behavior": "deny", "message": "no host approval channel"}
                )
            )
            return

        assert isinstance(response, ToolApprovalResponse)
        decision = response.decision
        if decision is ApprovalDecision.ALLOW_FOR_SESSION and tool_name:
            self._session_allow.add(tool_name)

        if decision in (ApprovalDecision.ALLOW, ApprovalDecision.ALLOW_FOR_SESSION):
            updated = (
                dict(response.updated_arguments)
                if response.updated_arguments is not None
                else dict(arguments)
            )
            await proc.send(
                wire.control_response_frame(request_id, {"behavior": "allow", "updatedInput": updated})
            )
            return

        await proc.send(
            wire.control_response_frame(
                request_id,
                {"behavior": "deny", "message": response.reason or "denied by host policy"},
            )
        )
        if decision is ApprovalDecision.ABORT:
            # "拒绝并中止整轮"：先回拒绝，再让 CLI 把这一轮收尾。
            turn.abort_requested = True
            turn.abort_mode = AbortMode.GRACEFUL
            turn.abort_event.set()
            await self._interrupt_turn(turn, AbortMode.GRACEFUL)

    # ---------- 续跑兜底 ----------

    async def _reopen_fresh(self) -> None:
        """丢掉续不上的旧身份，新开一个会话并立刻落检查点。"""
        context = self.context
        if context is None:
            raise ProviderError("claudecode: session context is missing", category="provider_crash")
        await self._close_session()
        self._resumed_from = None
        # 重新建配置目录（旧的可能已经不在了）
        self._config_dir = self._create_config_dir(context)
        self._prepare_task_dirs(context)
        await self._launch(context, None)
        self.set_provider_session_id(
            derive_session_id(host_session_id=context.host_session_id, agent_id=context.agent_id)
        )
        await self._publish_checkpoint()

    # ---------- 检查点 ----------

    def _checkpoint_data(self) -> Mapping[str, Any] | None:
        """只需要存会话标识——这家 CLI 的对话状态在它自己的本地记录里。

        对话记录在 ``CLAUDE_CONFIG_DIR`` 下，按会话放在工作目录下（见
        :meth:`_create_config_dir`），工作目录在持久卷上时换副本也能续跑；不在的话
        换了副本就找不到记录，续跑会退化成新开。
        """
        if self.provider_session_id is None:
            return None
        return {"provider_session_id": self.provider_session_id}

    def _stderr_tail(self) -> str:
        """stderr 尾巴。**外发给用户前必须脱敏**——子进程环境里有凭据。"""
        return self._proc.stderr_tail()[-800:] if self._proc is not None else ""
