"""可启动的服务进程：把框架接成一个真实的 ASGI 应用。

端点清单见 :mod:`.chat_service`。这里只做三件事：读环境变量、把请求转给服务、
保证**任何**错误都以 gateway 认可的方式回去——

- 一元请求：HTTP 200 + 失败信封
- 流式请求（``Accept: text/event-stream``）：一帧带 ``is_complete`` 的 ``chat.error``

包括没实现的端点和处理器里没料到的异常。gateway 见到 5xx 或 429 就会判定"这个副本
坏了"并换一个重来，所以这里不能漏出任何一个。

同时满足上层编排的硬约束（端口命名为 ``sse``、探针走 httpGet、健康路径返 200 且
``ok`` 为真），所以不需要改编排层一行就能被拉起。

环境变量：

===============================  ==================================================
``MULTI_HARNESS_PROVIDER``        大厨名，默认 ``claudecode``
``MULTI_HARNESS_PROVIDER_OPTIONS`` 大厨的私有配置，一段 JSON 对象；拼错键会在
                                  启动时报错，不会被静默丢掉
``MULTI_HARNESS_AGENT_ID``        本进程服务的逻辑智能体，默认 ``multi-harness``
``MULTI_HARNESS_HOST``            监听地址，默认 ``0.0.0.0``
``MULTI_HARNESS_PORT``            监听端口，默认 ``8080``
``MULTI_HARNESS_WORKSPACE``       租户工作目录根，默认临时目录
``MULTI_HARNESS_MAX_SESSIONS``    进程内会话数上限，默认 64
``MULTI_HARNESS_MAX_SUBPROC``     子进程预算，默认 32。外挂 CLI 型大厨的真实约束
``MULTI_HARNESS_MAX_RSS_MB``      估算常驻内存上限，默认 16384
``MULTI_HARNESS_IDLE_TTL``        会话空闲多少秒回收，默认 1800（下限 60）
``GATEWAY_DB_*``                  共享 Gateway DB；未配则检查点和历史都退化为进程内
===============================  ==================================================

大厨自己的凭据与端点（例如 Claude Code 的 ``ANTHROPIC_AUTH_TOKEN``、
``ANTHROPIC_BASE_URL``）不走上面的变量，直接作为容器的环境变量给它。

租户与身份：gateway 认证用户之后，把"组织、机器人、用户"放在 ``X-Group-Id``、
``X-Bot-Id``、``X-User-Id`` 三个请求头里。除了健康检查和推送通道，端点都先按它认出租户
（见 :mod:`.tenancy`）：工作目录是 ``<工作目录根>/<租户键>/``，历史、检查点和会话表也按
租户分开。本进程不认证用户，所以网络上只允许 gateway 访问它。

本模块用 ``starlette``（``fastapi`` 的底座，服务框架已经依赖它），框架核心仍保持
零外部依赖——只有这个可选的入口模块需要它。
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping

from ..contract.card import HostCapability
from ..contract.protocol import HarnessContext, ResumePolicy
from ..host.checkpoint_store import build_checkpoint_sink, build_gateway_engine
from ..host.journal import build_journal
from ..host.sessions import SessionLimits, SessionRegistry
from ..providers import get_provider
from ..wire.chat_events import ChatFrame, error_frame
from ..wire.envelope import error_body, ok_body
from .chat_service import (
    API_PREFIX,
    DEFAULT_PROJECT_IDS,
    SUPPORTED_WORK_MODES,
    ChatService,
    Identity,
    identity_from,
    sse_frame,
)
from .redaction import SecretRedactor
from .sessions_api import SessionCreateError, create_session_payload
from .tenancy import MissingIdentity, Tenant, tenant_from_headers

__all__ = ["build_app", "main", "provider_options_from_env"]

logger = logging.getLogger(__name__)

_ERROR_CHARS = 600


class ApiError(Exception):
    """业务上的拒绝。会翻成 HTTP 200 加失败信封。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def provider_options_from_env() -> dict[str, Any]:
    """读 ``MULTI_HARNESS_PROVIDER_OPTIONS``。

    配置写错了必须当场失败：一段解析不了的 JSON 如果被当成空配置，表现为"明明配了
    却没生效"。里面可能有凭据，所以任何日志都只报键名。
    """
    raw = os.getenv("MULTI_HARNESS_PROVIDER_OPTIONS", "").strip()
    if not raw:
        return {}
    import json

    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError(f"MULTI_HARNESS_PROVIDER_OPTIONS is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("MULTI_HARNESS_PROVIDER_OPTIONS must be a JSON object")
    return data


def _workspace_root() -> Path:
    """租户工作目录根。建不出来或写不进去就当场失败，并说清楚原因。

    本进程以非 root 运行。把工作目录放在挂载卷上时，卷里的那个目录得归它所有；新挂上
    的卷根目录通常归 root，直接在上面建子目录会被拒。那会让每个会话都起不来，所以宁可
    启动失败并说明白，也不要"健康但不可用"。
    """
    raw = os.getenv("MULTI_HARNESS_WORKSPACE", "").strip()
    root = Path(raw) if raw else Path(os.getenv("TMPDIR", "/tmp")) / "multi-harness"
    try:
        root.mkdir(parents=True, exist_ok=True)
        if not os.access(root, os.W_OK | os.X_OK):
            raise PermissionError(errno.EACCES, "permission denied", str(root))
    except OSError as exc:
        raise RuntimeError(
            f"workspace root {root} is not writable by this process ({exc.strerror}); "
            "the runtime runs as a non-root user, so on a mounted volume the directory "
            "must be created for it beforehand and owned by uid 1000 (or by group 0 and "
            "group-writable)"
        ) from exc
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
    from starlette.exceptions import HTTPException
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response, StreamingResponse
    from starlette.routing import Route

    provider_name = os.getenv("MULTI_HARNESS_PROVIDER", "claudecode").strip() or "claudecode"
    provider = get_provider(provider_name)
    options = provider_options_from_env()
    agent_id = os.getenv("MULTI_HARNESS_AGENT_ID", "multi-harness").strip() or "multi-harness"

    engine = build_gateway_engine()
    sink = build_checkpoint_sink(engine)
    journal = build_journal(engine)
    workspace = _workspace_root()
    redactor = SecretRedactor.from_environ()

    logger.info(
        "multi-harness runtime: provider=%s options=%s checkpoint_durable=%s history_durable=%s",
        provider_name,
        sorted(options),
        getattr(sink, "durable", False),
        journal.durable,
    )
    if not journal.durable:
        logger.warning(
            "GATEWAY_DB_HOST is not set; history and checkpoints are process-local "
            "(lost on restart)"
        )

    async def factory(tenant: Tenant, session_id: str):
        cwd = workspace / f"{provider.card.tenant_dir_prefix}{tenant.key}"
        cwd.mkdir(parents=True, exist_ok=True)

        checkpoint = None
        loader = getattr(sink, "load", None)
        if loader is not None:
            try:
                checkpoint = await loader(
                    provider=provider.card.name,
                    agent_id=tenant.agent_id,
                    host_session_id=session_id,
                )
            except Exception as exc:  # noqa: BLE001 - 检查点是附属品，读不到就新开
                logger.warning(
                    "checkpoint load failed for session %s (%s); starting fresh",
                    session_id,
                    exc.__class__.__name__,
                )

        harness = provider.create(dict(options))
        context = HarnessContext(
            agent_id=tenant.agent_id,
            host_session_id=session_id,
            cwd=str(cwd),
            host_capabilities=frozenset(
                {HostCapability.CHECKPOINT_SINK, HostCapability.TOOL_APPROVAL}
            ),
            interactions=service.interaction_handler_for(tenant, session_id),
            checkpoint_sink=sink,
            checkpoint=checkpoint,
            resume_policy=(
                ResumePolicy.RESUME_IF_AVAILABLE if checkpoint else ResumePolicy.NEW
            ),
        )
        return harness, context

    registry = SessionRegistry(factory, limits=_limits())
    service = ChatService(registry, journal=journal, mask=redactor, agent_id=agent_id)

    # ---------- 请求侧的小工具 ----------

    def wants_sse(request: Request) -> bool:
        return "text/event-stream" in (request.headers.get("accept") or "")

    def request_id_of(request: Request) -> str:
        return str(request.headers.get("x-request-id") or "").strip() or "req-unknown"

    def tenant_of(request: Request) -> Tenant:
        """认出租户。涉及会话的端点都要先过这一关。"""
        try:
            return tenant_from_headers(request.headers, agent_id=agent_id)
        except MissingIdentity as exc:
            raise ApiError("UNAUTHORIZED", str(exc)) from exc

    async def json_body(request: Request) -> dict[str, Any]:
        """请求体不是 JSON 对象时当空对象：调用方少给字段不该变成一次故障。"""
        try:
            data = await request.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def sse_response(generator: AsyncIterator[bytes]) -> StreamingResponse:
        return StreamingResponse(
            generator,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def single_frame(ident: Identity, frame: ChatFrame) -> AsyncIterator[bytes]:
        async def _once() -> AsyncIterator[bytes]:
            yield sse_frame(
                frame.to_wire(
                    request_id=ident.request_id, channel_id=ident.channel_id, sequence=1
                )
            )

        return _once()

    def error_response(request: Request, code: str, message: str) -> Response:
        text = redactor(message)[:_ERROR_CHARS] or code
        if wants_sse(request):
            ident = identity_from(dict(request.headers))
            return sse_response(single_frame(ident, error_frame(message=text, category=code)))
        return JSONResponse(error_body(request_id_of(request), code, text), status_code=200)

    def clamp(raw: str | None, default: int, *, low: int, high: int, name: str) -> int:
        if raw is None or raw == "":
            return default
        try:
            value = int(raw)
        except ValueError as exc:
            raise ApiError("BAD_REQUEST", f"{name} must be an integer") from exc
        return max(low, min(high, value))

    def unary(
        handler: Callable[[Request, Tenant], Awaitable[Mapping[str, Any]]]
    ) -> Callable[[Request], Awaitable[Response]]:
        """把"返回业务数据"的处理器包成"返回成功信封"，并把一切失败翻成失败信封。

        一元端点都涉及会话，所以先认租户，认不出来按业务上的拒绝回。

        失败时按对方要的形式回：要流式的回一帧带 ``is_complete`` 的 ``chat.error``，
        否则回信封。gateway 对没实现的端点也可能按流式调过来。
        """

        async def endpoint(request: Request) -> Response:
            request_id = request_id_of(request)
            try:
                tenant = tenant_of(request)
                data = await handler(request, tenant)
            except ApiError as exc:
                return error_response(request, exc.code, exc.message)
            except Exception as exc:  # noqa: BLE001 - 边界必须收敛，不能漏出 5xx
                logger.error(
                    "unary handler failed: %s %s %s", request.method, request.url.path,
                    exc.__class__.__name__, exc_info=True,
                )
                return error_response(request, "INTERNAL_ERROR", f"{exc}" or "internal error")
            return JSONResponse(ok_body(request_id, data))

        return endpoint

    def streaming(handler: Callable[[Request, Tenant], Response]) -> Callable[[Request], Response]:
        """流式端点同样先认租户。认不出来就按对方要的形式回一个错误，不让流开起来。"""

        async def endpoint(request: Request) -> Response:
            try:
                tenant = tenant_of(request)
            except ApiError as exc:
                return error_response(request, exc.code, exc.message)
            return await handler(request, tenant)

        return endpoint

    # ---------- 端点 ----------

    async def health(_: Request) -> JSONResponse:
        return JSONResponse(service.health())

    async def events_stream(_: Request) -> StreamingResponse:
        return sse_response(service.events_stream())

    async def chat(request: Request, tenant: Tenant) -> Response:
        """对话端点。**流式与否看 ``Accept`` 头，不看请求体。** gateway 对流式请求发
        ``Accept: text/event-stream``，请求体里并没有 ``is_stream``。"""
        body = await json_body(request)
        if not wants_sse(request) and not body.get("is_stream"):
            return error_response(
                request, "BAD_REQUEST", "this runtime serves streaming chat only for now"
            )
        return sse_response(
            service.chat_stream(body, headers=dict(request.headers), tenant=tenant)
        )

    async def interrupt(request: Request, tenant: Tenant) -> Response:
        """停止端点。**回 SSE 还是 JSON 看 ``Accept`` 头**：gateway 以 ``use_sse=False``
        调用时等的是 ``{request_id, ok, data}`` 信封，curl 调试同理；带
        ``Accept: text/event-stream`` 时回 SSE。"""
        session_id = str(request.path_params["session_id"])
        body = await json_body(request)
        if wants_sse(request):
            return sse_response(
                service.interrupt_stream(
                    session_id, headers=dict(request.headers), body=body, tenant=tenant
                )
            )
        data = await service.interrupt_data(
            session_id, headers=dict(request.headers), body=body, tenant=tenant
        )
        return JSONResponse(ok_body(request_id_of(request), data))

    async def history(request: Request, tenant: Tenant) -> Response:
        session_id = str(request.path_params["session_id"])
        if wants_sse(request):
            raw_cursor = str(request.query_params.get("cursor") or "").strip()
            return sse_response(
                service.history_stream(
                    session_id,
                    headers=dict(request.headers),
                    cursor=raw_cursor or None,
                    tenant=tenant,
                )
            )
        data = await service.history_data(session_id, tenant=tenant)
        return JSONResponse(ok_body(request_id_of(request), data))

    async def session_create(request: Request, tenant: Tenant) -> Mapping[str, Any]:
        """gateway 在第一次对话之前会先调这个，不是可选项。"""
        body = await json_body(request)
        work_mode = body.get("work_mode") or body.get("workMode") or "work"
        try:
            payload = create_session_payload(
                body, headers=dict(request.headers), work_mode=str(work_mode)
            )
        except SessionCreateError as exc:
            raise ApiError("BAD_REQUEST", str(exc)) from exc
        # 存 cron_id：网关 /sessions/{id}/live 和前端都靠 session.get_metadata
        # 回显的 cron_id 判定是否走 cron 实时流。
        cron_id = str(body.get("cron_id") or "").strip()
        if cron_id:
            service.remember_cron_id(payload["session_id"], cron_id, tenant=tenant)
        return payload

    async def session_list(request: Request, tenant: Tenant) -> Mapping[str, Any]:
        query = request.query_params
        return await service.session_list(
            limit=clamp(query.get("limit"), 20, low=1, high=200, name="limit"),
            offset=clamp(query.get("offset"), 0, low=0, high=1_000_000, name="offset"),
            tenant=tenant,
        )

    async def session_metadata(request: Request, tenant: Tenant) -> Mapping[str, Any]:
        session_id = str(request.path_params["session_id"])
        return await service.session_metadata(session_id, tenant=tenant)

    async def session_delete(request: Request, tenant: Tenant) -> Mapping[str, Any]:
        session_id = str(request.path_params["session_id"])
        return await service.delete_session(session_id, tenant=tenant)

    async def session_switch(request: Request, _tenant: Tenant) -> Mapping[str, Any]:
        session_id = str(request.path_params["session_id"])
        return service.session_switch_data(session_id, await json_body(request))

    def page_limit(query: Mapping[str, str]) -> int | None:
        raw = query.get("limit")
        if raw is None or str(raw).strip() == "":
            return None
        return clamp(str(raw), 20, low=1, high=200, name="limit")

    async def project_list(request: Request, tenant: Tenant) -> Mapping[str, Any]:
        """前端任务列表的项目列表；只提供虚拟默认项目，形状对齐 agentserver。"""
        query = request.query_params
        filter_value = str(query.get("filter") or "all").strip() or "all"
        if filter_value not in {"all", "pinned", "unpinned"}:
            filter_value = "all"
        raw_mode = str(query.get("work_mode") or "").strip().lower()
        if raw_mode and raw_mode not in SUPPORTED_WORK_MODES:
            raise ApiError("BAD_REQUEST", f"invalid work_mode: {raw_mode!r}")
        return await service.project_list(
            filter_value=filter_value, work_mode=raw_mode or None, tenant=tenant
        )

    async def project_sessions(request: Request, tenant: Tenant) -> Mapping[str, Any]:
        project_id = str(request.path_params["project_id"])
        if project_id not in DEFAULT_PROJECT_IDS:
            raise ApiError("NOT_FOUND", "project not found")
        query = request.query_params
        raw_mode = str(query.get("work_mode") or "").strip().lower()
        return await service.project_sessions(
            project_id=project_id,
            limit=page_limit(query),
            offset=clamp(query.get("offset"), 0, low=0, high=1_000_000, name="offset"),
            work_mode=raw_mode or None,
            tenant=tenant,
        )

    async def project_pinned_sessions(_request: Request, _tenant: Tenant) -> Mapping[str, Any]:
        return service.pinned_sessions()

    async def project_cron_sessions(request: Request, tenant: Tenant) -> Mapping[str, Any]:
        project_id = str(request.path_params["project_id"])
        if project_id not in DEFAULT_PROJECT_IDS:
            raise ApiError("NOT_FOUND", "project not found")
        query = request.query_params
        return await service.project_cron_sessions(
            project_id=project_id,
            cron_id=str(query.get("cron_id") or "").strip(),
            limit=page_limit(query),
            offset=clamp(query.get("offset"), 0, low=0, high=1_000_000, name="offset"),
            tenant=tenant,
        )

    async def not_supported(request: Request, _tenant: Tenant) -> Mapping[str, Any]:
        """gateway 可能调用的端点有两百多个，这里只实现了对话要用的几个。

        没实现的必须明确说"不支持"，而不是 404 或 500：前者会被当成路由配错，
        后者会让 gateway 换一个副本重试——重试多少次结果都一样。
        """
        raise ApiError(
            "METHOD_NOT_SUPPORTED",
            f"{request.method} {request.url.path} is not provided by this runtime",
        )

    async def http_error(request: Request, exc: Exception) -> Response:
        status = getattr(exc, "status_code", 500)
        detail = str(getattr(exc, "detail", "") or "")
        if request.url.path.startswith(API_PREFIX):
            return error_response(
                request, "NOT_FOUND" if status == 404 else "HTTP_ERROR", detail or request.url.path
            )
        return JSONResponse({"error": detail or ""}, status_code=status)

    async def unhandled(request: Request, exc: Exception) -> Response:
        logger.error(
            "unhandled error: %s %s %s", request.method, request.url.path, exc.__class__.__name__,
            exc_info=exc,
        )
        if request.url.path.startswith(API_PREFIX):
            return error_response(request, "INTERNAL_ERROR", "internal error")
        return JSONResponse({"error": "internal error"}, status_code=500)

    @contextlib.asynccontextmanager
    async def lifespan(_app: Any):
        if engine is not None:
            await _probe_database(engine)
        try:
            yield
        finally:
            await service.close()
            await registry.close()
            await journal.close()
            if engine is not None:
                await engine.dispose()

    verbs = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    app = Starlette(
        routes=[
            Route(f"{API_PREFIX}/health", health, methods=["GET"]),
            Route(f"{API_PREFIX}/events/stream", events_stream, methods=["GET"]),
            Route(f"{API_PREFIX}/sessions", unary(session_create), methods=["POST"]),
            Route(f"{API_PREFIX}/sessions", unary(session_list), methods=["GET"]),
            Route(
                f"{API_PREFIX}/sessions/{{session_id}}",
                unary(session_metadata),
                methods=["GET"],
            ),
            Route(
                f"{API_PREFIX}/sessions/{{session_id}}",
                unary(session_delete),
                methods=["DELETE"],
            ),
            Route(
                f"{API_PREFIX}/sessions/{{session_id}}/actions/switch",
                unary(session_switch),
                methods=["POST"],
            ),
            Route(
                f"{API_PREFIX}/sessions/{{session_id}}/history",
                streaming(history),
                methods=["GET"],
            ),
            # gateway 拉历史时一律按流式打这个地址，再自己聚合成 JSON。
            Route(
                f"{API_PREFIX}/sessions/{{session_id}}/history/stream",
                streaming(history),
                methods=["GET"],
            ),
            # gateway 的 chat.send 打 /chat/completions、chat.resume 打 /chat/resume
            # （已核对其路由表）；/chat 是本仓另一条非 runtime 路径的形状，便于调试。
            Route(f"{API_PREFIX}/chat/completions", streaming(chat), methods=["POST"]),
            Route(f"{API_PREFIX}/chat/resume", streaming(chat), methods=["POST"]),
            Route(f"{API_PREFIX}/chat", streaming(chat), methods=["POST"]),
            Route(
                f"{API_PREFIX}/chat/{{session_id}}/actions/interrupt",
                streaming(interrupt),
                methods=["POST"],
            ),
            # 前端任务列表走 project.* 这组端点（gateway 原样转发到 AgentServer）；
            # 固定路径排在 {project_id} 前面。
            Route(f"{API_PREFIX}/projects", unary(project_list), methods=["GET"]),
            Route(
                f"{API_PREFIX}/projects/pinned-sessions",
                unary(project_pinned_sessions),
                methods=["GET"],
            ),
            Route(
                f"{API_PREFIX}/projects/{{project_id}}/sessions",
                unary(project_sessions),
                methods=["GET"],
            ),
            Route(
                f"{API_PREFIX}/projects/{{project_id}}/cron-sessions",
                unary(project_cron_sessions),
                methods=["GET"],
            ),
            # 兜底放在最后：上面的都没匹配上才轮到它。
            Route(f"{API_PREFIX}/{{rest:path}}", unary(not_supported), methods=verbs),
        ],
        lifespan=lifespan,
        exception_handlers={HTTPException: http_error, Exception: unhandled},
    )
    app.state.registry = registry
    app.state.service = service
    return app


async def _probe_database(engine: Any) -> None:
    """启动时探一下共享库。不通只告警：检查点和历史会退化，但对话不该因此起不来。"""
    from sqlalchemy import text

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - 只报异常类名，文本里可能带连接串
        logger.warning(
            "gateway database is unreachable (%s); checkpoints and history stay process-local "
            "until it recovers",
            exc.__class__.__name__,
        )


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
