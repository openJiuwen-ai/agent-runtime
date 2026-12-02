"""Claude Code 适配器：三个钩子 + 控制通道。

对照"接一个大厨要写什么"：本模块就是那三个必须实现的钩子，其余全在框架里。
事件翻译在 :mod:`.mapping`，命令行拼装在 :mod:`.options`——那两块是不可压缩的
厂商知识，这里只做编排。

**已验证的两个关键事实**（决定了本模块的形状）：

- CLI 跨轮存活，``session_id`` 不变，每轮以一个 ``result`` 帧结束。所以
  :meth:`_open_session` 只拉起一次子进程，:meth:`_execute_turn` 写一帧输入然后读到
  ``result`` 为止。
- 助手消息帧与流式增量内容重复，必须经累加器去重。
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import uuid
from typing import Any, Mapping

from ...contract.card import Capability, HarnessCard, HostCapability, ResourceProfile
from ...contract.errors import ProtocolError, ProviderError, UnsupportedCapability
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
from ...contract.protocol import (
    AbortMode,
    HarnessContext,
    HarnessInput,
    ResumePolicy,
)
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

__all__ = ["ClaudeCodeHarness", "CARD"]

CARD = HarnessCard(
    name="claudecode",
    implementation_version="0.1.0",
    capabilities=frozenset(
        {
            Capability.PERSISTENT_SESSION,
            Capability.CHECKPOINT,
            Capability.GRACEFUL_ABORT,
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
)


class ClaudeCodeHarness(SerialTurnHarness):
    """驱动 Claude Code CLI 的适配器。

    走 CLI 的 ``stream-json`` 双向协议而不是语言 SDK：企业集群本来就按 npm 包分发
    这个 CLI，而 SDK 的平台相关产物在 Linux 上缺货。代价是权限控制通道要自己接
    （见 :meth:`_handle_control_request`）。
    """

    card = CARD

    def __init__(self, config: ClaudeCodeConfig | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._config = config or ClaudeCodeConfig()
        self._proc: NdjsonProcess | None = None
        self._frames: Any = None
        self._mcp_file: str | None = None
        self._session_allow: set[str] = set()
        self._init_frame: Mapping[str, Any] | None = None

    # ---------- 钩子一：开会话 ----------

    def _validate_context(self, context: HarnessContext) -> None:
        if context.resume_policy is ResumePolicy.REQUIRE_RESUME:
            checkpoint = context.checkpoint
            if checkpoint is None or not checkpoint.data.get("provider_session_id"):
                raise ProtocolError(
                    "claudecode: REQUIRE_RESUME but the checkpoint carries no session id"
                )

    async def _open_session(self, context: HarnessContext) -> str | None:
        resume_id = self._resume_target(context)
        fresh_id = None if resume_id else derive_session_id(
            host_session_id=context.host_session_id, agent_id=context.agent_id
        )

        if context.mcp_servers:
            self._mcp_file = self._write_mcp_config(context)

        argv = build_argv(
            self._config,
            session_id=fresh_id,
            resume_session_id=resume_id,
            system_prompt=context.system_prompt,
            mcp_config_file=self._mcp_file,
        )
        self._proc = NdjsonProcess(
            argv,
            cwd=context.cwd,
            env=build_env(self._config, context.env),
            max_line_bytes=self._config.max_line_bytes or DEFAULT_MAX_LINE_BYTES,
        )
        await self._proc.start()
        self._frames = self._proc.frames()

        # **已验证**：这家 CLI 在收到第一条输入之前不输出任何东西——包括 system/init。
        # 所以这里不能等 init，否则就是"适配器等 init、CLI 等输入"的死锁。
        # 先返回确定性派生的标识（这正是派生要确定性的原因），等第一轮读到 init
        # 帧再用真值校正（见 _execute_turn）。
        return fresh_id or resume_id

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
        if self._mcp_file:
            try:
                os.unlink(self._mcp_file)
            except OSError:
                pass
            self._mcp_file = None

    # ---------- 钩子三：跑一轮 ----------

    async def _execute_turn(self, turn: PendingTurn) -> tuple[TurnPhase, TurnResult]:
        proc = self._proc
        if proc is None or self._frames is None:
            raise ProviderError("claudecode: session is not open", category="provider_crash")

        acc = TurnAccumulator(turn.turn_id, started_at=turn.started_at)
        await proc.send(wire.user_input_frame(turn.content.text, turn.content.blocks))

        while True:
            if turn.abort_requested or turn.stop_requested:
                return self._abort_result(turn, acc)

            try:
                frame = await self._frames.__anext__()
            except StopAsyncIteration:
                # stdout 关闭：子进程没了。这一轮必须有终态，否则宿主会一直等。
                return TurnPhase.FAILED, acc.build_failed(
                    message=f"claude code exited mid-turn; stderr tail: {self._stderr_tail()}",
                    category="provider_crash",
                )

            # 已验证：CLI 的 system/init 随第一轮一起来，带真实会话标识。
            reported = wire.session_id_of(frame)
            if reported is not None and reported != self.provider_session_id:
                self.set_provider_session_id(reported)
                await self._publish_checkpoint()

            mapped = wire.apply_frame(frame, acc)

            if mapped.control_request is not None:
                await self._handle_control_request(mapped.control_request, turn)

            for payload in mapped.events:
                await self.emit(payload, turn_id=turn.turn_id)

            if mapped.terminal:
                return self._finish(turn, acc, frame)

    def _finish(
        self,
        turn: PendingTurn,
        acc: TurnAccumulator,
        frame: Mapping[str, Any],
    ) -> tuple[TurnPhase, TurnResult]:
        outcome, detail = wire.result_to_outcome(frame)
        final_text = detail.get("final_text")

        if outcome == "completed":
            return TurnPhase.FINISHED, acc.build_completed(final_text=final_text)
        if outcome == "interrupted":
            return TurnPhase.ABORTED, acc.build_interrupted(
                kind=detail.get("kind", TerminationKind.PROVIDER),
                reason=detail.get("reason"),
                final_text=final_text,
            )
        return TurnPhase.FAILED, acc.build_failed(
            message=str(detail.get("message") or "claude code failed"),
            category=str(detail.get("category") or "unknown"),
            code=detail.get("code"),
            final_text=final_text,
        )

    def _abort_result(
        self, turn: PendingTurn, acc: TurnAccumulator
    ) -> tuple[TurnPhase, TurnResult]:
        kind = (
            TerminationKind.HARNESS_STOP if turn.stop_requested else TerminationKind.USER_ABORT
        )
        return TurnPhase.ABORTED, acc.build_interrupted(kind=kind)

    # ---------- 可选能力：中止 ----------

    async def _interrupt_turn(self, turn: PendingTurn, mode: AbortMode) -> None:
        """请求中止。

        这家 CLI 在 ``stream-json`` 模式下**没有验证过的带内中断帧**，所以优雅中止
        的实现是：置标记让读循环在下一帧处返回中断终态，子进程留给 ``stop`` 收尾。
        强制中止没有声明，调用会被框架挡住。
        """
        await self.emit(
            DiagnosticEvent(
                level=DiagnosticLevel.INFO,
                message=f"abort requested ({mode.value}); will settle on the next frame",
            ),
            turn_id=turn.turn_id,
        )

    # ---------- 控制通道：工具审批 ----------

    async def _handle_control_request(
        self, frame: Mapping[str, Any], turn: PendingTurn
    ) -> None:
        """接住 CLI 的控制请求并回答。

        **未验证**：本机的本地设置预授权了工具，无法触发真实的权限请求，所以这里的
        帧形状来自 ``--permission-prompts host`` 的文档约定，不是抓包所得。

        因此采取**保守失败**：认不出来的控制请求一律拒绝，并产出一个诊断事件。
        宁可让一次工具调用被拒（用户会看到原因），也不能因为没认出帧而默认放行——
        那等于绕过宿主的全部权限治理。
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
                title=tool_name,
                provider_data={"subtype": subtype},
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
            turn.abort_requested = True
            turn.abort_mode = AbortMode.GRACEFUL

    # ---------- 检查点 ----------

    def _checkpoint_data(self) -> Mapping[str, Any] | None:
        """只需要存会话标识——这家 CLI 的对话状态在它自己的本地记录里。

        这也意味着**会话亲和是硬要求**：换了副本就找不到本地记录，续跑会退化成新开。
        """
        if self.provider_session_id is None:
            return None
        return {"provider_session_id": self.provider_session_id}

    def _stderr_tail(self) -> str:
        """stderr 尾巴。**外发给用户前必须脱敏**——子进程环境里有凭据。"""
        return self._proc.stderr_tail()[-800:] if self._proc is not None else ""
