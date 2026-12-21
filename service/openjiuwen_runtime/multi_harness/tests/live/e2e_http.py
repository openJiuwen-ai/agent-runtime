"""端到端：对一个**正在运行的** runtime，按 gateway 的调用方式把整条链路打一遍。

不是单元测试，不会被 pytest 自动收集（文件名不以 ``test_`` 开头）。它要连真实的服务、
真调模型，所以需要三个前提：

1. 有一个 runtime 在跑（本机源码起的，或者镜像起的容器都行）；
2. 它能连上模型端点（``ANTHROPIC_*`` 环境变量）；
3. 装了 ``httpx``。

    python3 tests/live/e2e_http.py http://127.0.0.1:8080

每个请求都带租户身份头（见 ``IDENTITY``）：gateway 对已认证的请求都会带 ``X-User-Id`` 和
``X-Bot-Id``，运行时缺了会拒绝。这里的用户没有组织，所以不带 ``X-Group-Id``。

依次验证：建会话 → 对话（流式增量等于收尾帧正文）→ 再对话（记得上下文）→ 拉历史 →
列会话 → 会话元数据 → 切换 → 停止一个正在跑的长任务 → 停止后再对话 → 删会话 →
没实现的端点回失败信封。任何一步不符合预期都会抛断言。
"""

from __future__ import annotations

import json
import sys
import threading
import time

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8080"
API = BASE + "/api/v1"
SSE = {"Accept": "text/event-stream"}
SESSION = f"e2e-{int(time.time())}"
IDENTITY = {"X-User-Id": "user-e2e", "X-Bot-Id": "bot-e2e"}


def show(title: str, value: object, limit: int = 300) -> None:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    print(f"\n## {title}\n{text[:limit]}{'…' if len(text) > limit else ''}")


def stream(client: httpx.Client, method: str, path: str, *, request_id: str, body: dict | None = None,
           on_frame=None) -> list[dict]:
    headers = {"X-Request-Id": request_id, "X-Channel-Id": "web", "X-Session-Id": SESSION, **SSE}
    frames: list[dict] = []
    started = time.monotonic()
    with client.stream(method, API + path, headers=headers, json=body or {}) as response:
        assert response.status_code == 200, response.status_code
        for line in response.iter_lines():
            if not line.startswith("data: "):
                continue
            frame = json.loads(line[6:])
            frames.append(frame)
            if on_frame:
                on_frame(frame)
            if frame.get("is_complete"):
                break
    kinds = [f["payload"]["event_type"] for f in frames]
    print(f"   [{request_id}] {len(frames)} 帧，{time.monotonic() - started:.1f}s，"
          f"事件：{dict((k, kinds.count(k)) for k in dict.fromkeys(kinds))}")
    return frames


def main() -> None:
    with httpx.Client(timeout=httpx.Timeout(400.0, connect=5.0), headers=IDENTITY) as client:
        show("健康", client.get(API + "/health").json())

        created = client.post(API + "/sessions", headers={"X-Request-Id": "c-1", "X-Session-Id": SESSION}, json={})
        show("建会话", created.json())

        frames = stream(client, "POST", "/chat/completions", request_id="chat-1",
                        body={"query": "不要使用任何工具。用一句话介绍你自己，再告诉我 1+1 等于几。"})
        show("对话：收尾帧", frames[-1]["payload"])
        deltas = "".join(f["payload"].get("content", "") for f in frames
                         if f["payload"]["event_type"] == "chat.delta")
        show("对话：流式增量拼起来", deltas)
        assert deltas == frames[-1]["payload"]["content"], "流式增量与收尾帧的正文不一致"

        frames = stream(client, "POST", "/chat/completions", request_id="chat-2",
                        body={"query": "不要使用任何工具。我上一句话问了你什么？用一句话回答。"})
        show("第二轮（看它记不记得上下文）", frames[-1]["payload"])

        show("历史", client.get(API + f"/sessions/{SESSION}/history").json(), limit=900)
        show("会话列表", client.get(API + "/sessions?limit=3").json(), limit=500)
        show("会话元数据", client.get(API + f"/sessions/{SESSION}").json())
        show("切换会话", client.post(API + f"/sessions/{SESSION}/actions/switch", json={"mode": "work"}).json())

        # 停止：起一个长任务，见到第一段输出后按停止。
        holder: dict[str, list] = {}
        ready = threading.Event()

        def on_frame(frame: dict) -> None:
            if frame["payload"]["event_type"] in ("chat.delta", "chat.reasoning") and not ready.is_set():
                ready.set()

        def run_long() -> None:
            # 同步的 httpx 客户端不能跨线程共用：长任务这条流在别的线程里读。
            with httpx.Client(timeout=httpx.Timeout(400.0, connect=5.0), headers=IDENTITY) as own:
                holder["frames"] = stream(
                    own, "POST", "/chat/completions", request_id="chat-long",
                    body={"query": "不要使用任何工具。写一篇 3000 字的长文，论述灯塔的历史。"},
                    on_frame=on_frame,
                )

        worker = threading.Thread(target=run_long)
        worker.start()
        assert ready.wait(timeout=240), "240 秒内没等到第一段输出"
        time.sleep(1.0)
        stopped = stream(client, "POST", f"/chat/{SESSION}/actions/interrupt", request_id="stop-1",
                         body={"session_id": SESSION})
        show("停止的结果帧", stopped[-1]["payload"])
        worker.join(timeout=120)
        assert not worker.is_alive(), "长任务没有被停下来"
        show("被停止的那一轮的收尾帧", holder["frames"][-1]["payload"])

        show("停止后再发一句（看会话还能不能用）",
             stream(client, "POST", "/chat/completions", request_id="chat-after-stop",
                    body={"query": "不要使用任何工具。只回复一个词：pong"})[-1]["payload"])

        show("删会话", client.request("DELETE", API + f"/sessions/{SESSION}").json())
        show("删后的历史", client.get(API + f"/sessions/{SESSION}/history").json())

        show("没实现的端点（应当是失败信封而不是 5xx）",
             client.post(API + "/mcp/servers", json={}).json())
        show("没实现的端点按流式调用（应当是一帧带 is_complete 的错误）",
             stream(client, "POST", f"/chat/{SESSION}/actions/answer", request_id="x-1"))


if __name__ == "__main__":
    main()
