"""可启动的服务进程：把竖切接成一个真实的 ASGI 应用。

三个端点与既有 AgentServer 对齐，所以 gateway 不用改代码：

- ``GET  /api/v1/health``         → 200
- ``GET  /api/v1/events/stream``  → SSE，首帧 ``gateway.push_ready``
- ``POST /api/v1/chat``           → ``is_stream`` 为真则返 SSE

同时满足上层编排的三条硬约束（端口命名为 ``sse``、探针走 httpGet、健康路径返 200），
所以不需要改编排层一行就能被拉起。

环境变量：

==========================  ================================================
``MULTI_HARNESS_PROVIDER``   大厨名，默认 ``claudecode``
``MULTI_HARNESS_HOST``       监听地址，默认 ``0.0.0.0``
``MULTI_HARNESS_PORT``       监听端口，默认 ``8080``
``MULTI_HARNESS_WORKSPACE``  会话工作目录根，默认临时目录
``GATEWAY_DB_*``             共享检查点库；未配则退化为进程内（不耐重启）
``MULTI_HARNESS_MAX_SUBPROC`` 子进程预算，外挂 CLI 型大厨的真实约束
==========================  ================================================

本模块用 ``starlette``（``fastapi`` 的底座，服务框架已经依赖它），框架核心仍保持
零外部依赖——只有这个可选的入口模块需要它。
"""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path
from typing import Any

from ..contract.card import HostCapability
from ..contract.protocol import HarnessContext, ResumePolicy
from ..host.checkpoint_store import build_checkpoint_sink
from ..host.sessions import SessionLimits, SessionRegistry
from .chat_service import API_PREFIX, ChatService
from .sessions_api import SessionCreateError, create_session_payload

__all__ = ["build_app", "main"]

logger = logging.getLogger(__name__)


def _provider():
    """按名字取大厨。

    目前只内置一个。新增一家就在这里加一行——或者等 Tier B 的声明式层做完，
    连这一行都不用加。
    """
    name = os.getenv("MULTI_HARNESS_PROVIDER", "claudecode").strip()
    if name == "claudecode":
        from ..providers.claudecode import ClaudeCodeProvider

        return ClaudeCodeProvider()
    raise RuntimeError(f"unknown provider {name!r}")


def _workspace_root() -> Path:
    raw = os.getenv("MULTI_HARNESS_WORKSPACE", "").strip()
    root = Path(raw) if raw else Path(os.getenv("TMPDIR", "/tmp")) / "multi-harness"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _limits() -> SessionLimits:
    def _int(name: str, default: int) -> int:
        raw = os.getenv(name, "").strip()
        return int(raw) if raw.isdigit() else default

    return SessionLimits(
        max_sessions=_int("MULTI_HARNESS_MAX_SESSIONS", 64),
        max_subprocesses=_int("MULTI_HARNESS_MAX_SUBPROC", 32),
        max_rss_mb=_int("MULTI_HARNESS_MAX_RSS_MB", 16 * 1024),
        idle_ttl_seconds=float(_int("MULTI_HARNESS_IDLE_TTL", 30 * 60)),
    )


def build_app() -> Any:
    """构造 ASGI 应用。"""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, StreamingResponse
    from starlette.routing import Route

    provider = _provider()
    sink = build_checkpoint_sink()
    workspace = _workspace_root()
    agent_id = os.getenv("MULTI_HARNESS_AGENT_ID", "multi-harness").strip() or "multi-harness"

    if not getattr(sink, "durable", False):
        logger.warning(
            "checkpoint storage is process-local; sessions will not resume after a restart "
            "or on another replica. Set GATEWAY_DB_HOST for shared storage."
        )

    async def factory(session_id: str):
        cwd = workspace / session_id
        cwd.mkdir(parents=True, exist_ok=True)

        checkpoint = None
        loader = getattr(sink, "load", None)
        if loader is not None:
            checkpoint = await loader(
                provider=provider.card.name, agent_id=agent_id, host_session_id=session_id
            )

        harness = provider.create({})
        context = HarnessContext(
            agent_id=agent_id,
            host_session_id=session_id,
            cwd=str(cwd),
            host_capabilities=frozenset({HostCapability.CHECKPOINT_SINK}),
            checkpoint_sink=sink,
            checkpoint=checkpoint,
            resume_policy=(
                ResumePolicy.RESUME_IF_AVAILABLE if checkpoint else ResumePolicy.NEW
            ),
        )
        return harness, context

    registry = SessionRegistry(factory, limits=_limits())
    service = ChatService(registry)

    async def health(_: Request) -> JSONResponse:
        return JSONResponse(service.health())

    async def events_stream(_: Request) -> StreamingResponse:
        return StreamingResponse(service.events_stream(), media_type="text/event-stream")

    async def chat(request: Request):
        """对话端点。

        **流式与否看 ``Accept`` 头，不看请求体。** 这是 gateway 组装器的约定：它对
        流式请求发 ``Accept: text/event-stream``，请求体里并没有 ``is_stream``。
        同时兼容请求体里带 ``is_stream``，便于 curl 调试。
        """
        body = await request.json()
        accept = request.headers.get("accept") or ""
        wants_stream = "text/event-stream" in accept or bool(body.get("is_stream"))
        if not wants_stream:
            # 竖切只做流式。非流式等有真实调用方再加，不先写没人用的分支。
            return JSONResponse(
                {"error": "this runtime serves streaming chat only for now"}, status_code=400
            )
        return StreamingResponse(
            service.chat_stream(body, headers=dict(request.headers)),
            media_type="text/event-stream",
        )

    async def session_create(request: Request) -> JSONResponse:
        """gateway 在第一次对话之前会先调这个，不是可选项。"""
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        try:
            payload = create_session_payload(body, headers=dict(request.headers))
        except SessionCreateError as exc:
            return JSONResponse({"error": str(exc), "code": "BAD_REQUEST"}, status_code=400)
        return JSONResponse(payload)

    async def session_delete(request: Request) -> JSONResponse:
        """关闭会话并释放它占的子进程。

        不实现这个，被关掉的会话会一直占着资源预算，直到空闲回收才放——而闸门是按
        子进程数算的，占着就意味着新会话被拒。
        """
        session_id = request.path_params.get("session_id", "")
        await registry.release(str(session_id))
        return JSONResponse({"session_id": session_id, "deleted": True})

    # 用 lifespan 而不是 on_shutdown：后者在较新的 starlette 里已移除。
    @contextlib.asynccontextmanager
    async def lifespan(_app: Any):
        try:
            yield
        finally:
            await registry.close()

    app = Starlette(
        routes=[
            Route(f"{API_PREFIX}/health", health, methods=["GET"]),
            Route(f"{API_PREFIX}/events/stream", events_stream, methods=["GET"]),
            # gateway 的 chat.send 打 /chat/completions、chat.resume 打
            # /chat/resume（已核对其路由表）；/chat 是本仓另一条非 runtime 路径的
            # 形状，一并挂上便于调试。
            # gateway 在第一次对话前先调 session.create（POST /sessions）。
            Route(f"{API_PREFIX}/sessions", session_create, methods=["POST"]),
            Route(
                f"{API_PREFIX}/sessions/{{session_id}}", session_delete, methods=["DELETE"]
            ),
            Route(f"{API_PREFIX}/chat/completions", chat, methods=["POST"]),
            Route(f"{API_PREFIX}/chat/resume", chat, methods=["POST"]),
            Route(f"{API_PREFIX}/chat", chat, methods=["POST"]),
        ],
        lifespan=lifespan,
    )
    app.state.registry = registry
    app.state.service = service
    return app


def main() -> None:
    """进程入口。"""
    import uvicorn

    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    uvicorn.run(
        build_app(),
        host=os.getenv("MULTI_HARNESS_HOST", "0.0.0.0"),
        port=int(os.getenv("MULTI_HARNESS_PORT", "8080")),
        log_level=os.getenv("LOG_LEVEL", "info").lower(),
    )


if __name__ == "__main__":
    main()
