"""极简的 ASGI 测试客户端：直接调应用，不开端口。

不用 ``TestClient``：它每个请求换一个事件循环，而会话注册表里的锁、子进程这些
asyncio 对象绑定在循环上，换个循环就报错。这里与应用跑在同一个循环里。

两种用法：:func:`request` 等响应完整再返回；:func:`open_request` 立刻返回一个
"会自己填满"的 :class:`Response`，用来测一个请求还在跑时另一个请求进来。

gateway 对每个已认证的请求都带租户身份头，这里默认带一份（:data:`DEFAULT_IDENTITY`），
免得每个用例都写一遍。要换租户就传同名的头；传空串等于不带这个头。这个用户没有组织，
所以默认不带 ``X-Group-Id``，和线上的演示用户一样。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

__all__ = ["Response", "request", "open_request", "DEFAULT_IDENTITY"]

#: 默认的租户身份：用户 ``user1``，机器人 ``bot1``。
DEFAULT_IDENTITY = {"X-User-Id": "user1", "X-Bot-Id": "bot1"}


@dataclass
class Response:
    """一次响应。用 :func:`open_request` 发出时，字段随帧陆续填入。"""

    status: int = 0
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    #: 应用在发出响应之后又抛出来的异常（没被接住的处理器异常属于这一种）。
    raised: BaseException | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    #: 调 :meth:`disconnect` 之后置位，表示客户端断开了连接。
    _disconnected: asyncio.Event = field(default_factory=asyncio.Event)

    def disconnect(self) -> None:
        """模拟客户端断开连接。只对 :func:`open_request` 发出的请求有意义。"""
        self._disconnected.set()

    def json(self) -> Any:
        return json.loads(self.body)

    def sse(self) -> list[dict[str, Any]]:
        """按 SSE 解码 ``data:`` 帧，忽略保活注释行。"""
        frames: list[dict[str, Any]] = []
        for block in self.body.decode("utf-8").split("\n\n"):
            block = block.strip()
            if block.startswith("data: "):
                frames.append(json.loads(block[len("data: ") :]))
        return frames


async def request(
    app: Any,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    raw_body: bytes | None = None,
) -> Response:
    """发一次请求，等它结束。``json_body`` 非 ``None`` 时按 JSON 发送。"""
    response = Response()
    await _drive(app, response, method, path, headers, json_body, raw_body)
    return response


def open_request(
    app: Any,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
) -> Response:
    """发一个请求并立刻返回；``response.done`` 置位时它才结束。"""
    response = Response()
    response.task = asyncio.ensure_future(  # type: ignore[attr-defined]
        _drive(app, response, method, path, headers, json_body, None)
    )
    return response


async def _drive(
    app: Any,
    response: Response,
    method: str,
    path: str,
    headers: dict[str, str] | None,
    json_body: Any,
    raw_body: bytes | None,
) -> None:
    split = urlsplit(path)
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": split.path,
        "raw_path": split.path.encode("utf-8"),
        "query_string": split.query.encode("utf-8"),
        "root_path": "",
        "headers": [
            (name.lower().encode("utf-8"), value.encode("utf-8"))
            for name, value in {**DEFAULT_IDENTITY, **(headers or {})}.items()
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    if raw_body is None and json_body is not None:
        raw_body = json.dumps(json_body).encode("utf-8")
    body = raw_body or b""
    received = False

    async def receive() -> dict[str, Any]:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": body, "more_body": False}
        # 真实服务器里，读完请求体之后再收消息会一直阻塞到客户端真的断开。流式响应
        # 靠它感知断连——这里要是立刻回"已断开"，响应头一发完流就被取消了。
        # 响应结束后这个等待会被取消，不会泄漏。
        await response._disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            response.status = message["status"]
            response.headers = {
                name.decode("latin-1"): value.decode("latin-1")
                for name, value in message.get("headers", [])
            }
        elif message["type"] == "http.response.body":
            response.body += message.get("body", b"")

    try:
        await app(scope, receive, send)
    except Exception as exc:  # noqa: BLE001 - 服务中间件发完响应后会把异常重新抛出
        response.raised = exc
    finally:
        response.done.set()
