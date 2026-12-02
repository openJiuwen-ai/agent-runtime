"""协议事件 → 对外 chat 事件。

**这是竖切里唯一必须对齐外部词表的地方。** 框架内部的事件模型是中立的，但 Web 前端
按一组固定的 ``chat.*`` 名字分支渲染，不在它认识的名单里的事件会在接入层被降级成
一句话、静默消失——排查起来非常难受。所以这一层的职责就是：**把中立事件翻成前端
认的名字，一个不漏、一个不多。**

本模块只做最小集（纯文字对话所需）：

==================  ========================================
协议事件             对外事件
==================  ========================================
OutputEvent(answer)  ``chat.delta`` / ``chat.final``
OutputEvent(reason)  ``chat.reasoning``
TurnEvent(终态)      ``chat.final`` / ``chat.error``
DiagnosticEvent      ``chat.processing_status``（仅 warning 及以上）
==================  ========================================

工具条目、待办、子任务这些**故意先不映射**——界面上就是少几个面板，不是坏；等竖切
跑通再逐个加。宁可少映射，不能映射错。

对外帧的形状是 gateway 约定的（已核对）：
``{"request_id", "channel_id", "payload", "is_complete", "metadata", "sequence"}``，
其中 ``payload.event_type`` 就是上表右列的名字。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ..contract.events import (
    DiagnosticEvent,
    DiagnosticLevel,
    HarnessEvent,
    OutputChannel,
    OutputEvent,
    OutputOperation,
    TurnEvent,
    TurnPhase,
)
from ..contract.results import TurnStatus

__all__ = ["ChatFrame", "project_event", "final_frame", "error_frame", "PUSH_READY"]

#: SSE 推送通道的首帧。gateway 收到它才认为通道就绪，不发它会卡在连接阶段。
PUSH_READY = {"event_type": "gateway.push_ready"}


@dataclass(frozen=True, slots=True)
class ChatFrame:
    """一条对外事件。

    ``is_complete`` 为真表示这一轮结束，接入层据此关闭 SSE 流。
    """

    event_type: str
    payload: dict[str, Any]
    is_complete: bool = False

    def to_wire(
        self,
        *,
        request_id: str,
        channel_id: str,
        sequence: int,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """按 gateway 约定的形状编码。"""
        body = {"event_type": self.event_type, **self.payload}
        return {
            "request_id": request_id,
            "channel_id": channel_id,
            "payload": body,
            "is_complete": self.is_complete,
            "metadata": dict(metadata or {}),
            "sequence": sequence,
        }


def project_event(event: HarnessEvent) -> ChatFrame | None:
    """把一个协议事件翻成对外事件；不需要外发的返回 ``None``。

    返回 ``None`` 是正常路径而不是错误：状态迁移、用量更新这些是给宿主看的，
    不该推给浏览器。
    """
    payload = event.payload

    if isinstance(payload, OutputEvent):
        return _project_output(payload)

    if isinstance(payload, TurnEvent):
        return _project_turn(payload)

    if isinstance(payload, DiagnosticEvent):
        # 只外发 warning 及以上。debug/info 是给运维看的，推给用户只会制造噪音。
        if payload.level in (DiagnosticLevel.WARNING, DiagnosticLevel.ERROR):
            return ChatFrame(
                "chat.processing_status",
                {"current_task": payload.message, "level": payload.level.value},
            )
        return None

    return None


def _project_output(payload: OutputEvent) -> ChatFrame | None:
    if payload.channel is OutputChannel.REASONING:
        return ChatFrame("chat.reasoning", {"content": payload.text})

    if payload.operation is OutputOperation.DELTA:
        return ChatFrame("chat.delta", {"content": payload.text})

    # 快照与终值：累加器已经做过去重，到这里的都是该发的。
    # 不标 is_complete——一轮的结束由 TurnEvent 决定，而不是某个输出块的结束。
    return ChatFrame("chat.delta", {"content": payload.text})


def _project_turn(payload: TurnEvent) -> ChatFrame | None:
    if payload.phase is TurnPhase.STARTED:
        return ChatFrame("chat.processing_status", {"current_task": "thinking"})

    result = payload.result
    if result is None:
        return None

    if result.status is TurnStatus.FAILED:
        error = result.error
        return error_frame(
            message=error.message if error else "turn failed",
            category=error.category if error else "unknown",
        )

    if result.status is TurnStatus.INTERRUPTED:
        termination = result.termination
        return ChatFrame(
            "chat.final",
            {
                "content": _text_of(result),
                "interrupted": True,
                "reason": termination.kind.value if termination else None,
            },
            is_complete=True,
        )

    return final_frame(_text_of(result))


def final_frame(content: str) -> ChatFrame:
    """一轮正常结束。"""
    return ChatFrame("chat.final", {"content": content}, is_complete=True)


def error_frame(*, message: str, category: str = "unknown") -> ChatFrame:
    """一轮失败。

    ``message`` 会被展示给用户，**调用方必须先脱敏**——它可能来自子进程 stderr，
    那里会回显环境变量里的凭据。
    """
    return ChatFrame(
        "chat.error", {"error": message, "category": category}, is_complete=True
    )


def _text_of(result: Any) -> str:
    """从终态结果里取出可展示的文本。"""
    for message in getattr(result, "messages", ()) or ():
        for block in getattr(message, "blocks", ()) or ():
            if getattr(block, "kind", "") == "text" and block.content:
                return str(block.content)
    return ""
