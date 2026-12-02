"""探测模型模板连通性（对齐用户面：最小 chat 补全，而不仅是 GET /models）。"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

_DEFAULT_TIMEOUT_SEC = 15.0
_MAX_TIMEOUT_SEC = 30.0
_ANTHROPIC_VERSION = "2023-06-01"
# 与用户面 probe_model_connection 一致：小预算失败后再放宽一次。
_PROBE_TOKEN_LIMITS = (3, 16)
# 与 a2a_discovery.MAX_CARD_BYTES 同量级，避免探测把大响应整包读入内存。
MAX_PROBE_RESPONSE_BYTES = 1_048_576
# 与 a2a_discovery 一致：允许企业内网模型，但拒绝回环 / link-local / 元数据等。
_PRIVATE_NETWORKS = tuple(
    ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_BLOCKED_REQUEST_HEADERS = frozenset(
    {
        "authorization",
        "x-api-key",
        "anthropic-version",
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
    }
)

# 与用户面 model_error_messages 同类关键字，便于把上游原文收敛成稳定 error_code。
_BALANCE_MARKERS = (
    "insufficient balance",
    "insufficient_balance",
    "insufficient quota",
    "insufficient_quota",
    "payment required",
    "余额不足",
    "欠费",
)
# 明确指向 Key 本身的文案；仅有这类证据时才优先判 auth。
_EXPLICIT_AUTH_MARKERS = (
    "invalid api key",
    "invalid_api_key",
    "incorrect api key",
    "api key 无效",
    "密钥无效",
    "认证失败",
    "鉴权失败",
)
_AUTH_MARKERS = _EXPLICIT_AUTH_MARKERS + (
    "unauthorized",
    "authentication",
    "access denied",
)
_RATE_MARKERS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "quota exceeded",
    "请求过于频繁",
)
# 须带 model 主体，避免 "The API key does not exist" 等被误判为模型不存在。
_MODEL_NOT_FOUND_MARKERS = (
    "model_not_found",
    "model not found",
    "model does not exist",
    "invalid model",
    "unknown model",
    "model is not available",
    "no such model",
    "not a valid model",
    "模型不存在",
    "模型名称错误",
    "模型名错误",
    "模型不支持",
    "无此模型",
    "无权使用该模型",
)


class ProbeTargetBlocked(ValueError):
    """目标地址未通过网络准入（SSRF 防护）。"""


def normalize_model_api_base(api_base: str) -> str:
    """去掉末尾斜杠；若误填完整 chat 路径则剥到基址。"""
    base = str(api_base or "").strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")].rstrip("/")
    if base.endswith("/messages"):
        base = base[: -len("/messages")].rstrip("/")
    return base


def chat_probe_url(api_base: str, model_provider: str) -> str:
    """OpenAI 兼容走 ``/chat/completions``；Anthropic 走 ``/messages``。"""
    base = normalize_model_api_base(api_base)
    if _is_anthropic(model_provider):
        return f"{base}/messages"
    return f"{base}/chat/completions"


def _is_anthropic(provider: str) -> bool:
    return str(provider or "").strip().lower() == "anthropic"


def build_probe_headers(
    *,
    api_key: str,
    model_provider: str,
    data: dict[str, Any] | None,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    key = str(api_key or "").strip()
    if _is_anthropic(model_provider):
        if key:
            headers["x-api-key"] = key
        headers["anthropic-version"] = _ANTHROPIC_VERSION
    elif key:
        headers["Authorization"] = f"Bearer {key}"

    custom = None
    if isinstance(data, dict):
        custom = data.get("headers")
    if isinstance(custom, dict):
        for raw_name, raw_value in custom.items():
            name = str(raw_name).strip()
            if not name or not isinstance(raw_value, str):
                continue
            folded = name.lower()
            # 不覆盖探测鉴权头，也不允许改写 Host 等跳过 IP pin 的头。
            if folded in _BLOCKED_REQUEST_HEADERS:
                continue
            headers[name] = raw_value
    return headers


def build_probe_body(
    *,
    model_id: str,
    model_provider: str,
    max_tokens: int,
    token_field: str = "max_tokens",
) -> dict[str, Any]:
    """构造最小补全请求体（对齐用户面 ``Hi`` + 小输出上限）。

    OpenAI 兼容默认用 ``max_tokens``；o1/o3/gpt-5 等推理模型拒收该字段时，
    探测循环会改用 ``max_completion_tokens`` 再试。
    """
    model = str(model_id or "").strip()
    if _is_anthropic(model_provider):
        return {
            "model": model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": "Hi"}],
        }
    field = token_field if token_field in {"max_tokens", "max_completion_tokens"} else "max_tokens"
    return {
        "model": model,
        field: max_tokens,
        "stream": False,
        "messages": [{"role": "user", "content": "Hi"}],
    }


def _is_unsupported_max_tokens_param(status_code: int, detail: str) -> bool:
    """识别「请改用 max_completion_tokens」类 400，便于参数兼容重试。"""
    if status_code != 400:
        return False
    text = str(detail or "").lower()
    if "max_completion_tokens" in text and "max_tokens" in text:
        return True
    if "unsupported_parameter" in text and "max_tokens" in text:
        return True
    if "unsupported parameter" in text and "max_tokens" in text:
        return True
    return False


def _completion_has_output(payload: Any) -> bool:
    """判断补全响应是否证明模型真实产出（文本或 completion tokens）。"""
    if not isinstance(payload, dict):
        return False

    # OpenAI 兼容
    choices = payload.get("choices")
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            message = choice.get("message")
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str) and content.strip():
                    return True
                reasoning = message.get("reasoning_content") or message.get("reasoning")
                if isinstance(reasoning, str) and reasoning.strip():
                    return True
            text = choice.get("text")
            if isinstance(text, str) and text.strip():
                return True

    # Anthropic Messages
    content_blocks = payload.get("content")
    if isinstance(content_blocks, list):
        for block in content_blocks:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    return True
            elif isinstance(block, str) and block.strip():
                return True
    if isinstance(content_blocks, str) and content_blocks.strip():
        return True

    usage = payload.get("usage")
    if isinstance(usage, dict):
        for key in ("completion_tokens", "output_tokens"):
            tokens = usage.get(key)
            if isinstance(tokens, (int, float)) and tokens > 0:
                return True
    return False


def _error_detail_from_bytes(status_code: int, raw: bytes) -> str:
    text = raw.decode("utf-8", errors="replace")[:300]
    try:
        body = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        # UnicodeDecodeError 是 ValueError 子类，只捕父类即可。
        return text or f"HTTP {status_code}"
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            parts = [
                str(err[key]).strip()
                for key in ("message", "code", "type", "param")
                if err.get(key)
            ]
            if parts:
                return " | ".join(parts)[:300]
        for key in ("detail", "message", "code"):
            if body.get(key):
                return str(body[key])[:300]
    return text or f"HTTP {status_code}"


def _has_explicit_auth_marker(detail: str | None) -> bool:
    text = str(detail or "").lower()
    return any(marker in text for marker in _EXPLICIT_AUTH_MARKERS)


def _looks_like_model_not_found(detail: str | None) -> bool:
    """模型缺失判定：固定短语，或同句同时出现 model 与 does not exist。"""
    text = str(detail or "").lower()
    if not text:
        return False
    if any(marker in text for marker in _MODEL_NOT_FOUND_MARKERS):
        return True
    # 覆盖 "The model 'x' does not exist"（model 与 does not exist 被 id 隔开）
    return "model" in text and "does not exist" in text


def classify_connection_error(
    *,
    status_code: int | None = None,
    detail: str | None = None,
    exc: BaseException | None = None,
) -> str:
    """把探测失败归一成稳定 ``error_code``，供前端按语言渲染。"""
    if isinstance(exc, ProbeTargetBlocked):
        return "target_blocked"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    # InvalidURL 继承 Exception 而非 HTTPError，需单独归类。
    if isinstance(exc, (httpx.InvalidURL, httpx.HTTPError)):
        return "network"

    text = str(detail or "").lower()
    code = status_code

    if any(marker in text for marker in _BALANCE_MARKERS) or code == 402:
        return "balance"
    # 模型类关键字优先于 401/403：不少网关对错误 model_id 也回 Unauthorized。
    # 不使用裸 "does not exist"，避免 "API key does not exist" 被误判。
    if _looks_like_model_not_found(text):
        return "model_not_found"
    if any(marker in text for marker in _AUTH_MARKERS) or code in (401, 403):
        return "auth"
    if any(marker in text for marker in _RATE_MARKERS) or code == 429:
        return "rate_limit"
    if code == 404:
        return "not_found"
    if code is not None and 300 <= code < 400:
        return "redirect"
    if code is not None and code >= 500:
        return "server"
    if code is not None and code >= 400:
        return "http_error"
    return "unknown"


def _failure(
    *,
    latency_ms: int,
    checked_url: str,
    status_code: int | None,
    detail: str,
    error_code: str,
    model_id_found: bool | None = None,
) -> dict[str, Any]:
    return {
        "ok": False,
        "latency_ms": latency_ms,
        "status_code": status_code,
        "checked_url": checked_url,
        "model_id_found": model_id_found,
        "detail": detail,
        "error_code": error_code,
    }


async def _resolve_addresses(hostname: str, port: int) -> list[str]:
    """DNS 解析；单测可 monkeypatch 本函数，避免依赖真实 DNS。"""
    try:
        rows = await asyncio.get_running_loop().getaddrinfo(
            hostname, port, type=socket.SOCK_STREAM
        )
    except OSError as exc:
        raise ProbeTargetBlocked("probe host cannot be resolved") from exc
    return sorted({str(row[4][0]).split("%", 1)[0] for row in rows})


async def _validate_probe_target(url: str) -> tuple[str, str]:
    """解析并准入目标主机；逻辑对齐 a2a_discovery._validate_target（允许私网 RFC1918）。

    允许：公网全局地址，或纯 RFC1918 私网（企业自建模型）。
    拒绝：回环、link-local（含云元数据 169.254.169.254）、组播等其它非全局地址。
    """
    try:
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError as exc:
        raise ProbeTargetBlocked("invalid probe URL") from exc
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ProbeTargetBlocked("invalid probe URL")
    addresses = await _resolve_addresses(parts.hostname, port)
    if not addresses:
        raise ProbeTargetBlocked("probe host cannot be resolved")
    resolved = [ipaddress.ip_address(address) for address in addresses]
    public_only = all(address.is_global for address in resolved)
    private_only = all(
        any(address in network for network in _PRIVATE_NETWORKS) for address in resolved
    )
    if not (public_only or private_only):
        raise ProbeTargetBlocked("target address is not allowed by network access policy")
    return str(parts.hostname).lower().rstrip("."), addresses[0]


def _pinned_request(
    client: httpx.AsyncClient,
    *,
    method: str,
    url: str,
    host: str,
    address: str,
    headers: dict[str, str],
    json_body: dict[str, Any] | None = None,
) -> httpx.Request:
    """把请求打到已校验的 IP，Host/SNI 仍用原主机名，防止 DNS 重绑定。"""
    parts = urlsplit(url)
    ip_host = f"[{address}]" if ":" in address else address
    netloc = ip_host if parts.port is None else f"{ip_host}:{parts.port}"
    pinned_url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
    merged = dict(headers)
    merged["Host"] = parts.netloc
    request = client.build_request(method, pinned_url, headers=merged, json=json_body)
    # URL host 已是 IP，必须显式保留原域名作 SNI，否则 TLS/多租户网关会假失败。
    request.extensions["sni_hostname"] = host
    return request


async def _read_limited_body(resp: httpx.Response, *, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise ProbeTargetBlocked("probe response exceeds size limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_models_catalog_ids(raw: bytes) -> set[str] | None:
    """解析 OpenAI 兼容 ``/models`` 目录；无法得到非空 id 列表时返回 None。

    仅 2xx 不够：不少网关对 ``/models`` 不鉴权仍回 200，不能据此认定 Key 有效。
    """
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows:
        return None
    ids: set[str] = set()
    for row in rows:
        if isinstance(row, dict):
            item_id = str(row.get("id") or "").strip()
            if item_id:
                ids.add(item_id)
        elif isinstance(row, str) and row.strip():
            ids.add(row.strip())
    return ids or None


async def _fetch_models_catalog_ids(
    client: httpx.AsyncClient,
    *,
    api_base: str,
    host: str,
    address: str,
    headers: dict[str, str],
) -> set[str] | None:
    """GET /models 并解析目录 id；非 2xx 或无有效目录时返回 None。"""
    catalog_url = f"{normalize_model_api_base(api_base)}/models"
    get_headers = {
        key: value
        for key, value in headers.items()
        if key.lower() != "content-type"
    }
    request = _pinned_request(
        client,
        method="GET",
        url=catalog_url,
        host=host,
        address=address,
        headers=get_headers,
    )
    resp = await client.send(request, stream=True)
    try:
        raw = await _read_limited_body(resp, max_bytes=MAX_PROBE_RESPONSE_BYTES)
    finally:
        await resp.aclose()
    if resp.status_code < 200 or resp.status_code >= 300:
        return None
    return _parse_models_catalog_ids(raw)


async def _refine_auth_failure(
    *,
    client: httpx.AsyncClient,
    api_base: str,
    host: str,
    address: str,
    headers: dict[str, str],
    model_id: str,
    status_code: int | None,
    detail: str,
    error_code: str,
) -> tuple[str, str, bool | None]:
    """模糊 401/403 时，仅当目录可解析且明确不含 model_id 才纠偏为 model_not_found。

    不把 ``/models`` 的裸 2xx 当 Key 有效证据（与「列表接口易假阳性」一致）：
    目录含该 model_id 或目录不可信时保持 auth，避免 Key 填错被误报成模型名错误。
    """
    if error_code != "auth" or status_code not in (401, 403):
        return error_code, detail, None if error_code != "model_not_found" else False
    if _has_explicit_auth_marker(detail):
        return error_code, detail, None
    needle = str(model_id or "").strip()
    if not needle:
        return error_code, detail, None
    try:
        catalog_ids = await _fetch_models_catalog_ids(
            client,
            api_base=api_base,
            host=host,
            address=address,
            headers=headers,
        )
    except (ProbeTargetBlocked, httpx.HTTPError):
        return error_code, detail, None
    if catalog_ids is None:
        return error_code, detail, None
    if needle in catalog_ids:
        # 目录里有该模型仍补全 401：更可能是 Key/权限问题，保持 auth。
        return error_code, detail, None
    refined_detail = detail.strip() or "model rejected by provider"
    if "model" not in refined_detail.lower():
        refined_detail = (
            f"{refined_detail}; model_id not listed in provider /models catalog"
        )
    return "model_not_found", refined_detail[:300], False


async def probe_model_template_connection(
    *,
    api_base: str,
    api_key: str,
    model_id: str,
    model_provider: str,
    timeout: float | int | None = None,
    verify_ssl: bool = False,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """向 chat 补全接口发最小 ``Hi`` 请求，校验连通、鉴权与模型可用性。

    对齐用户面 ``probe_model_connection``：以补全结果为准，不用裸 ``GET /models``
    判定成功。模糊 401/403 时仅当 ``/models`` 解析出非空目录且不含 model_id
    才纠偏为 model_not_found。返回结构化结果（不抛业务失败）；网络/协议异常
    也收成 ``ok=False``。失败时带 ``error_code``，前端按页面语言映射。
    """
    checked_url = chat_probe_url(api_base, model_provider)
    raw_timeout = float(timeout) if timeout is not None else _DEFAULT_TIMEOUT_SEC
    if raw_timeout <= 0:
        raw_timeout = _DEFAULT_TIMEOUT_SEC
    timeout_sec = min(raw_timeout, _MAX_TIMEOUT_SEC)
    headers = build_probe_headers(
        api_key=api_key, model_provider=model_provider, data=data
    )

    started = time.perf_counter()
    last_empty: dict[str, Any] | None = None
    try:
        host, pinned_address = await _validate_probe_target(checked_url)
        async with httpx.AsyncClient(
            timeout=timeout_sec,
            verify=bool(verify_ssl),
            trust_env=False,
            follow_redirects=False,
        ) as client:
            # OpenAI 兼容：先 max_tokens，推理模型 400 拒收后再试 max_completion_tokens。
            token_fields: tuple[str, ...] = (
                ("max_tokens",)
                if _is_anthropic(model_provider)
                else ("max_tokens", "max_completion_tokens")
            )
            for attempt, max_tokens in enumerate(_PROBE_TOKEN_LIMITS):
                for field_idx, token_field in enumerate(token_fields):
                    body = build_probe_body(
                        model_id=model_id,
                        model_provider=model_provider,
                        max_tokens=max_tokens,
                        token_field=token_field,
                    )
                    request = _pinned_request(
                        client,
                        method="POST",
                        url=checked_url,
                        host=host,
                        address=pinned_address,
                        headers=headers,
                        json_body=body,
                    )
                    resp = await client.send(request, stream=True)
                    try:
                        raw = await _read_limited_body(
                            resp, max_bytes=MAX_PROBE_RESPONSE_BYTES
                        )
                    finally:
                        await resp.aclose()

                    latency_ms = int((time.perf_counter() - started) * 1000)
                    # 不跟随重定向；非 2xx（含 3xx 门户/强制 https）一律视为探测失败。
                    if resp.status_code < 200 or resp.status_code >= 300:
                        detail = _error_detail_from_bytes(resp.status_code, raw)
                        if (
                            token_field == "max_tokens"
                            and field_idx + 1 < len(token_fields)
                            and _is_unsupported_max_tokens_param(
                                resp.status_code, detail
                            )
                        ):
                            # o1/o3/gpt-5 等：改用 max_completion_tokens 再试同一预算。
                            continue
                        error_code = classify_connection_error(
                            status_code=resp.status_code, detail=detail
                        )
                        error_code, detail, model_id_found = await _refine_auth_failure(
                            client=client,
                            api_base=api_base,
                            host=host,
                            address=pinned_address,
                            headers=headers,
                            model_id=model_id,
                            status_code=resp.status_code,
                            detail=detail,
                            error_code=error_code,
                        )
                        if model_id_found is None and error_code == "model_not_found":
                            model_id_found = False
                        return _failure(
                            latency_ms=latency_ms,
                            checked_url=checked_url,
                            status_code=resp.status_code,
                            detail=detail,
                            error_code=error_code,
                            model_id_found=model_id_found,
                        )

                    try:
                        payload = json.loads(raw.decode("utf-8", errors="replace"))
                    except ValueError:
                        payload = None

                    if _completion_has_output(payload):
                        return {
                            "ok": True,
                            "latency_ms": latency_ms,
                            "status_code": resp.status_code,
                            "checked_url": checked_url,
                            "model_id_found": True,
                            "detail": "reachable; model completion succeeded",
                            "error_code": None,
                        }

                    last_empty = _failure(
                        latency_ms=latency_ms,
                        checked_url=checked_url,
                        status_code=resp.status_code,
                        detail="empty response from model",
                        error_code="empty_response",
                        model_id_found=None,
                    )
                    # 空响应时不再换 token 字段，直接放宽预算。
                    break
                # 空响应时放宽 max_tokens 再试一轮（对齐用户面）。
                if last_empty is not None and attempt + 1 >= len(_PROBE_TOKEN_LIMITS):
                    return last_empty
    except ProbeTargetBlocked as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        detail = str(exc) or "target blocked"
        return _failure(
            latency_ms=latency_ms,
            checked_url=checked_url,
            status_code=None,
            detail=detail,
            error_code=classify_connection_error(detail=detail, exc=exc),
        )
    except httpx.TimeoutException as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        detail = f"request timed out: {exc}"
        return _failure(
            latency_ms=latency_ms,
            checked_url=checked_url,
            status_code=None,
            detail=detail,
            error_code=classify_connection_error(detail=detail, exc=exc),
        )
    except httpx.InvalidURL as exc:
        # 不继承 HTTPError；非法端口等可通过 pydantic scheme/netloc 校验后在此抛出。
        latency_ms = int((time.perf_counter() - started) * 1000)
        detail = f"invalid url: {exc}"
        return _failure(
            latency_ms=latency_ms,
            checked_url=checked_url,
            status_code=None,
            detail=detail,
            error_code=classify_connection_error(detail=detail, exc=exc),
        )
    except httpx.HTTPError as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        detail = f"request failed: {exc}"
        return _failure(
            latency_ms=latency_ms,
            checked_url=checked_url,
            status_code=None,
            detail=detail,
            error_code=classify_connection_error(detail=detail, exc=exc),
        )

    return last_empty or _failure(
        latency_ms=int((time.perf_counter() - started) * 1000),
        checked_url=checked_url,
        status_code=None,
        detail="empty response from model",
        error_code="empty_response",
    )
