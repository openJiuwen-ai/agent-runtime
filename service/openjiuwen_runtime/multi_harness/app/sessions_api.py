"""会话建立：``POST /api/v1/sessions``。

**gateway 在第一次对话之前会先调这个**，所以它不是可选项。

契约（对照既有实现核实）：

- 路径 ``POST /api/v1/sessions``，**请求体里不得有 ``session_id``**
  （gateway 的组装器把它从 body 里剥掉；恢复已有会话走 ``session.switch``）。
  信封的会话 id 只经 ``X-Session-Id`` 头传过来。
- 返回的数据**同时带 ``sessionId`` 和 ``session_id`` 两种拼写**——两侧消费者各认一种，
  少一个就有一边读不到。
- 这里返回的只是信封里的 ``data``；套上 ``{request_id, ok, data}`` 由服务入口统一做
  （见 :mod:`..wire.envelope`）。

本实现只做竖切必需的字段。既有实现还返回配额、MoA、预热等产品特性字段，那些是
本仓的产品概念，**本框架不假装支持**：不返回比返回一个假值安全，假值会让上游以为
功能可用。
"""

from __future__ import annotations

import uuid
from typing import Any, Mapping

__all__ = ["create_session_payload", "SessionCreateError"]


class SessionCreateError(ValueError):
    """请求不合法。调用方应当翻成 400。"""


def create_session_payload(
    body: Mapping[str, Any],
    *,
    headers: Mapping[str, str] | None = None,
    work_mode: str = "work",
) -> dict[str, Any]:
    """处理一次会话建立，返回响应体。

    会话 id 的来源有三处，优先级从高到低：

    1. ``X-Session-Id`` 头——gateway 的正式通道
    2. 请求体里的 ``session_id``——**仅为 curl 调试保留**；gateway 不会这么发
    3. 新生成

    Args:
        body: 请求体（纯业务参数）。
        headers: 请求头。
        work_mode: 工作模式标识，原样回显。

    Raises:
        SessionCreateError: 参数类型不合法。
    """
    head = {k.lower(): v for k, v in (headers or {}).items()}

    raw_persist = body.get("persist_session", False)
    if not isinstance(raw_persist, bool):
        raise SessionCreateError("persist_session must be a boolean")

    session_id = str(head.get("x-session-id") or "").strip()
    if not session_id:
        # 容忍请求体里带 id，方便 curl 调试。gateway 不会走这条。
        session_id = str(body.get("session_id") or "").strip()
    if not session_id:
        session_id = uuid.uuid4().hex

    cron_id = str(body.get("cron_id") or "").strip()
    payload = {
        # 两种拼写都要有：消费方各认一种。
        "sessionId": session_id,
        "session_id": session_id,
        "workMode": work_mode,
        "persist_session": raw_persist,
        "created": True,
    }
    # cron 会话要带 cron_id：网关 /sessions/{id}/live 靠 data.cron_id 判定
    # 是否走 cron_live_bus，前端靠它决定是否订阅实时流。
    if cron_id:
        payload["cron_id"] = cron_id
    return payload
