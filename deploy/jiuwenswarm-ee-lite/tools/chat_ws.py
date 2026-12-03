# coding: utf-8
"""经用户面前端反代发一轮聊天,校验全链(WS → 前端隧道 → 后端 → gateway → pod → LLM)。

用法:
  python chat_ws.py --ws-url "ws://127.0.0.1:19012/ws?user_id=user1&bot_id=<bot>&group_id=<jid>" \
      --token <user1 surface token> --content "固定台词" [--timeout 300]
"""

import argparse
import asyncio
import json

import websockets


async def run(ws_url: str, token: str, content: str, session_id: str, req_id: str,
              timeout: float, jid: str = "") -> int:
    headers = {"Authorization": f"Bearer {token}"}
    if jid:
        # 新旧 cookie 名都发:tip 的 _CLUSTER_COOKIE 已改为 cluster_id,
        # 旧名 jiuwenclaw_id 仅部分路径兼容
        headers["Cookie"] = f"cluster_id={jid}; jiuwenclaw_id={jid}"
    async with websockets.connect(ws_url, open_timeout=30, additional_headers=headers) as ws:
        await ws.send(json.dumps({
            "type": "req", "id": req_id, "method": "chat.send",
            "params": {"session_id": session_id, "messages": [{"role": "user", "content": content}]},
        }, ensure_ascii=False))
        final = None
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            raw = await asyncio.wait_for(ws.recv(), timeout=max(1.0, deadline - loop.time()))
            frame = json.loads(raw)
            if frame.get("type") == "res":
                if not frame.get("ok"):
                    print(f"[chat] 请求被拒: {frame}")
                    return 1
            payload = frame.get("payload") or {}
            etype = payload.get("event_type") or frame.get("event") or ""
            if etype == "chat.error":
                print(f"[chat] chat.error: {payload}")
                return 1
            if etype == "chat.final":
                final = frame
                break
        if final is None:
            print("[chat] 超时未收到 chat.final")
            return 1
        content_out = (final.get("payload") or {}).get("content", "")
        print(f"[chat] final content: {content_out[:80]}")
        return 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws-url", required=True)
    ap.add_argument("--token", required=True)
    ap.add_argument("--jid", default="", help="jiuwenclaw_id;设置时以 Cookie 传给用户面后端做准入")
    ap.add_argument("--content", default="你好,请原样回复:OK")
    ap.add_argument("--session-id", default="sess-shell-1")
    ap.add_argument("--req-id", default="req-shell-1")

    ap.add_argument("--timeout", type=float, default=300.0)
    a = ap.parse_args()
    raise SystemExit(asyncio.run(run(a.ws_url, a.token, a.content, a.session_id, a.req_id, a.timeout, a.jid)))


if __name__ == "__main__":
    main()
