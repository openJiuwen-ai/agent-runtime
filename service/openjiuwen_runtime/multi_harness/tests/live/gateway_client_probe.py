"""用 gateway **真实的 Pod 客户端代码**调本运行时。

不是对着源码推断，而是把 gateway 里这几个真实实现跑一遍：
请求组装（pod_rest_map）、HTTP 客户端（HttpSseAgentServerClient）、一元响应的信封解析、
流式 SSE 帧解析、推送通道的就绪等待、停止结果的等待逻辑（HttpJsonOutbound.wait_response）。

不是单元测试，不会被 pytest 自动收集。它依赖 gateway 的包（``agent_gateway`` / ``e2a``），
而那些不在本仓的依赖里——用装了 gateway 的那个环境来跑，比如 jiuwenswarm 仓的开发环境：

    <jiuwenswarm 仓>/.venv/bin/python tests/live/gateway_client_probe.py http://127.0.0.1:8080

逐项打印 ok / FAIL，最后给 RESULT；有失败时退出码为 1。
"""

from __future__ import annotations

import asyncio
import logging
import sys
import uuid
from typing import Any

from e2a.models import E2AEnvelope, E2AProvenance

from agent_gateway.channel_manager.web.outbound import HttpJsonOutbound
from agent_gateway.extensions.runtime_management_extension.pod_http_client import (
    HttpSseAgentServerClient,
)

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"
SESSION = f"gw-{uuid.uuid4().hex[:10]}"
#: gateway 从信封的 ``channel_context.routing`` 取机器人 id。不带的话它不发 ``X-Bot-Id``，
#: 运行时认不出租户，会拒绝。
PROBE_ROUTING = {"bot_id": "gw-probe-bot"}
FAILURES: list[str] = []


def check(condition: bool, what: str) -> None:
    print(f"   {'ok  ' if condition else 'FAIL'} {what}")
    if not condition:
        FAILURES.append(what)


def envelope(method: str, params: dict[str, Any], *, session_id: str | None = None,
             is_stream: bool = False) -> E2AEnvelope:
    return E2AEnvelope(
        provenance=E2AProvenance(details={}),
        request_id=f"r-{uuid.uuid4().hex[:8]}",
        session_id=session_id,
        channel="web",
        user_id="user2",
        method=method,
        params=params,
        is_stream=is_stream,
        expected_output_modes=[],
        channel_context={"routing": PROBE_ROUTING},
        a2a_metadata={},
        acp_meta={},
    )


async def unary(client: HttpSseAgentServerClient, title: str, *args: Any, **kwargs: Any) -> Any:
    env = envelope(*args, **kwargs)
    response = await client.send_request(env, base_url=BASE)
    print(f"\n## {title}  [{env.method}] ok={response.ok}")
    return response


async def stream(client: HttpSseAgentServerClient, env: E2AEnvelope) -> list[Any]:
    return [chunk async for chunk in client.send_request_stream(env, base_url=BASE)]


def types_of(chunks: list[Any]) -> list[str]:
    return [str((c.payload or {}).get("event_type") or ("res" if c.is_complete else "?")) for c in chunks]


async def main() -> None:
    logging.basicConfig(level=logging.ERROR)
    pushes: list[dict[str, Any]] = []

    async def on_push(frame: dict[str, Any]) -> None:
        pushes.append(frame)

    client = HttpSseAgentServerClient()
    client.set_server_push_handler(on_push)

    print("## 连接（gateway 的健康检查：状态码 < 400 且响应体 ok 为真）")
    await client.connect(BASE)
    check(client.server_ready, "connect() 通过健康检查")
    try:
        await asyncio.wait_for(client.wait_push_ready(), timeout=10)
        check(True, "推送通道就绪（gateway 收到了它认的首帧）")
    except asyncio.TimeoutError:
        check(False, "推送通道就绪")

    created = await unary(client, "建会话", "session.create", {}, session_id=SESSION)
    check(created.ok and created.payload.get("sessionId") == SESSION, "建会话返回 ok，且读到 sessionId")
    check(created.payload.get("session_id") == SESSION, "session_id 也在")

    rid = uuid.uuid4().hex[:8]
    chat_env = envelope("chat.send", {"query": "不要使用任何工具。只回复一个词：pong"}, session_id=SESSION, is_stream=True)
    chat_env.request_id = rid
    chunks = await stream(client, chat_env)
    print(f"\n## 对话  帧：{types_of(chunks)}")
    check(all(c.request_id == rid for c in chunks), "每个分块的 request_id 都与请求一致")
    check(all(c.channel_id == "web" for c in chunks), "每个分块的 channel_id 都是 web")
    check(chunks[-1].is_complete, "最后一个分块带 is_complete")
    check("pong" in str((chunks[-1].payload or {}).get("content", "")).lower(), "回答是 pong")
    streamed = "".join(str((c.payload or {}).get("content") or "") for c in chunks
                       if (c.payload or {}).get("event_type") == "chat.delta")
    check(streamed == str((chunks[-1].payload or {}).get("content") or ""), "流式增量拼起来等于收尾帧正文")

    second = await stream(client, envelope("chat.send", {"query": "不要使用任何工具。我上一句话让你回复什么？"},
                                            session_id=SESSION, is_stream=True))
    check("pong" in str((second[-1].payload or {}).get("content", "")).lower(), "第二轮记得上一句")

    hist_chunks = await stream(client, envelope("history.get", {}, session_id=SESSION, is_stream=True))
    print(f"\n## 历史（流式）  帧：{types_of(hist_chunks)}")
    check((hist_chunks[-1].payload or {}).get("status") == "done" and hist_chunks[-1].is_complete, "以 done 帧收尾")
    roles = [((c.payload or {}).get("message") or {}).get("role") for c in hist_chunks if (c.payload or {}).get("message")]
    check(roles == ["user", "assistant", "user", "assistant"], f"记录顺序 {roles}")

    hist_json = await unary(client, "历史（一元）", "history.get", {}, session_id=SESSION)
    check(hist_json.ok and len(hist_json.payload.get("messages") or []) == 4, "一元历史返回 4 条记录")

    meta = await unary(client, "会话元数据", "session.get_metadata", {"session_id": SESSION})
    check(meta.ok and meta.payload.get("session_id") == SESSION and meta.payload.get("title"), "元数据 ok 且有标题")
    listed = await unary(client, "会话列表", "session.list", {"limit": 5})
    check(listed.ok and any(s.get("session_id") == SESSION for s in listed.payload.get("sessions") or []),
          "列表里有这个会话")
    switched = await unary(client, "切换会话", "session.switch", {"session_id": SESSION})
    check(switched.ok and switched.payload.get("switched") is True, "切换 ok")
    unsupported = await unary(client, "没实现的方法", "mcp.list", {})
    check((not unsupported.ok) and (unsupported.payload or {}).get("code") == "METHOD_NOT_SUPPORTED",
          "没实现的方法回失败信封（不是 5xx，不触发换副本）")

    print("\n## 停止")
    long_env = envelope("chat.send", {"query": "不要使用任何工具。写一篇 3000 字的长文，论述灯塔的历史。"},
                        session_id=SESSION, is_stream=True)
    # 等这一轮真的跑起来（见到第一个分块）再停。
    first_chunk = asyncio.Event()
    long_chunks: list[Any] = []

    async def run_long() -> None:
        async for chunk in client.send_request_stream(long_env, base_url=BASE):
            long_chunks.append(chunk)
            first_chunk.set()

    long_task = asyncio.ensure_future(run_long())
    await asyncio.wait_for(first_chunk.wait(), timeout=240)
    await asyncio.sleep(1.0)
    stop_env = envelope("chat.interrupt", {"session_id": SESSION}, session_id=SESSION, is_stream=True)
    stop_chunks = await stream(client, stop_env)
    print(f"   帧：{types_of(stop_chunks)}")
    stop_payload = stop_chunks[-1].payload or {}
    check(len(stop_chunks) == 1 and stop_chunks[0].is_complete, "停止只回一个分块且带 is_complete")
    check(stop_payload.get("event_type") == "chat.interrupt_result", "分块是 chat.interrupt_result")
    check(stop_payload.get("session_id") == SESSION, "payload 里有 session_id（gateway 靠它核对归属）")
    check(stop_payload.get("success") is True, "success 为真")
    check(stop_chunks[0].request_id == stop_env.request_id, "request_id 与请求一致")

    # gateway 等停止结果的逻辑：把最后一个分块按它的方式包成 res 帧，喂给真实的 wait_response。
    outbound = HttpJsonOutbound(session_id=SESSION)
    outbound.accept_frame({"type": "res", "id": stop_env.request_id, "ok": True, "payload": dict(stop_payload)})
    settled = await asyncio.wait_for(
        outbound.wait_response(stop_env.request_id, timeout=5, result_event="chat.interrupt_result"), timeout=8
    )
    check(settled.get("ok") is True, "gateway 的 wait_response 立刻拿到了停止结果（没有等到超时）")

    await asyncio.wait_for(long_task, timeout=60)
    last = long_chunks[-1].payload or {}
    print(f"   被停止的那一轮  帧：{types_of(long_chunks)}")
    check(long_chunks[-1].is_complete and last.get("interrupted") is True, "正在跑的那一轮以 interrupted 收尾")

    after = await stream(client, envelope("chat.send", {"query": "不要使用任何工具。只回复一个词：again"},
                                          session_id=SESSION, is_stream=True))
    check("again" in str((after[-1].payload or {}).get("content", "")).lower(), "停止后会话还能用")

    deleted = await unary(client, "删会话", "session.delete", {"session_id": SESSION})
    check(deleted.ok and deleted.payload.get("deleted") is True, "删除 ok")
    await client.disconnect()

    print(f"\n推送通道上收到 {len(pushes)} 帧")
    print("\nRESULT:", "全部通过" if not FAILURES else f"{len(FAILURES)} 项失败：" + "；".join(FAILURES))
    raise SystemExit(1 if FAILURES else 0)


asyncio.run(main())
