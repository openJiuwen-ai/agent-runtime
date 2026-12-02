# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""模型模板连通性探测单元测试。"""

from __future__ import annotations

import json

import httpx
import pytest

from manager_server.core.template import model_template_connectivity as conn
from manager_server.core.template.model_template_connectivity import (
    ProbeTargetBlocked,
    build_probe_headers,
    chat_probe_url,
    classify_connection_error,
    normalize_model_api_base,
    probe_model_template_connection,
)

pytestmark = pytest.mark.unit

_PUBLIC_IP = "93.184.216.34"
_PRIVATE_IP = "10.1.2.3"


def _ok_completion(content: str = "Hi") -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"completion_tokens": 1},
    }


def _patch_resolve(monkeypatch, ip: str = _PUBLIC_IP):
    async def _resolve(hostname: str, port: int):
        return [ip]

    monkeypatch.setattr(conn, "_resolve_addresses", _resolve)


def _patch_client(monkeypatch, handler):
    original = httpx.AsyncClient

    def factory(*args, **kwargs):
        return original(transport=httpx.MockTransport(handler), *args, **kwargs)

    monkeypatch.setattr(conn.httpx, "AsyncClient", factory)


def test_normalize_strips_chat_completions_suffix():
    assert (
        normalize_model_api_base("https://api.example.com/v1/chat/completions")
        == "https://api.example.com/v1"
    )
    assert (
        chat_probe_url("https://api.example.com/v1/", "OpenAI")
        == "https://api.example.com/v1/chat/completions"
    )
    assert (
        chat_probe_url("https://api.anthropic.com/v1/", "Anthropic")
        == "https://api.anthropic.com/v1/messages"
    )


def test_build_probe_headers_openai_and_anthropic():
    openai = build_probe_headers(
        api_key="sk-test",
        model_provider="OpenAI",
        data={
            "headers": {
                "X-Custom": "1",
                "Authorization": "Bearer hijack",
                "Host": "evil.example",
            }
        },
    )
    assert openai["Authorization"] == "Bearer sk-test"
    assert openai["X-Custom"] == "1"
    assert openai["Content-Type"] == "application/json"
    assert "Host" not in openai
    assert "host" not in {k.lower() for k in openai}

    anthropic = build_probe_headers(
        api_key="sk-ant",
        model_provider="Anthropic",
        data=None,
    )
    assert anthropic["x-api-key"] == "sk-ant"
    assert anthropic["anthropic-version"]


def test_pinned_request_sets_sni_hostname():
    """IP-pin 后必须保留原域名 SNI，与 a2a_discovery 一致。"""
    # 白盒校验 IP-pin：用 getattr 取模块私有函数，避免 G.CLS.11。
    pinned_request = getattr(conn, "_pinned_request")
    with httpx.Client() as client:
        # 借用同步 Client 的 build_request；pinned_request 只依赖该 API。
        request = pinned_request(
            client,  # type: ignore[arg-type]
            method="POST",
            url="https://api.example.com/v1/chat/completions",
            host="api.example.com",
            address=_PUBLIC_IP,
            headers={"Authorization": "Bearer sk"},
            json_body={"model": "gpt-test"},
        )
        assert request.url.host == _PUBLIC_IP
        assert request.headers.get("Host") == "api.example.com"
        assert request.extensions.get("sni_hostname") == "api.example.com"


@pytest.mark.asyncio
async def test_probe_success_completion(monkeypatch):
    _patch_resolve(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path.endswith("/chat/completions")
        assert request.headers.get("Authorization") == "Bearer sk-ok"
        # IP pin：请求打到解析后的地址，Host/SNI 仍为原主机。
        assert request.url.host == _PUBLIC_IP
        assert request.headers.get("Host") == "api.example.com"
        assert request.extensions.get("sni_hostname") == "api.example.com"
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "gpt-test"
        assert body["messages"] == [{"role": "user", "content": "Hi"}]
        assert body["max_tokens"] in (3, 16)
        return httpx.Response(200, json=_ok_completion())

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="sk-ok",
        model_id="gpt-test",
        model_provider="OpenAI",
        verify_ssl=False,
    )
    assert result["ok"] is True
    assert result["status_code"] == 200
    assert result["model_id_found"] is True
    assert "completion succeeded" in (result["detail"] or "")


@pytest.mark.asyncio
async def test_probe_retries_with_max_completion_tokens_for_reasoning_models(
    monkeypatch,
):
    """o1/o3/gpt-5 拒收 max_tokens 时，应改用 max_completion_tokens 再试并成功。"""
    _patch_resolve(monkeypatch)
    seen_fields: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if "max_tokens" in body:
            seen_fields.append("max_tokens")
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": (
                            "Unsupported parameter: 'max_tokens' is not supported "
                            "with this model. Use 'max_completion_tokens' instead."
                        ),
                        "type": "invalid_request_error",
                        "param": "max_tokens",
                        "code": "unsupported_parameter",
                    }
                },
            )
        assert "max_completion_tokens" in body
        seen_fields.append("max_completion_tokens")
        assert body["max_completion_tokens"] in (3, 16)
        return httpx.Response(200, json=_ok_completion("ok"))

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="sk-ok",
        model_id="o1-mini",
        model_provider="OpenAI",
    )
    assert result["ok"] is True
    assert seen_fields[:2] == ["max_tokens", "max_completion_tokens"]


@pytest.mark.asyncio
async def test_probe_rejects_models_list_only_false_positive(monkeypatch):
    """仅 /models 可达、补全无产出时不得判成功（修复假阳性）。"""
    _patch_resolve(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-test"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="sk-ok",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "empty_response"


@pytest.mark.asyncio
async def test_probe_auth_failure(monkeypatch):
    _patch_resolve(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"error": {"message": "invalid api key"}}
        )

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="bad",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["status_code"] == 401
    assert result["error_code"] == "auth"
    assert "invalid api key" in (result["detail"] or "")


def test_classify_connection_error_by_status_and_markers():
    assert classify_connection_error(status_code=402, detail="Payment Required") == "balance"
    assert classify_connection_error(status_code=429, detail="") == "rate_limit"
    assert classify_connection_error(status_code=404, detail="") == "not_found"
    assert (
        classify_connection_error(
            status_code=404, detail="The model 'x' does not exist"
        )
        == "model_not_found"
    )
    # 网关常对错误 model_id 回 401；正文带模型线索时应优先判 model_not_found。
    assert (
        classify_connection_error(
            status_code=401, detail="The model `test错误` does not exist"
        )
        == "model_not_found"
    )
    # 裸 "does not exist" 不得盖过 Key/项目不存在类 401。
    assert (
        classify_connection_error(
            status_code=401, detail="The API key does not exist"
        )
        == "auth"
    )
    assert (
        classify_connection_error(
            status_code=403, detail="The project does not exist"
        )
        == "auth"
    )
    assert classify_connection_error(status_code=503, detail="") == "server"
    assert classify_connection_error(status_code=400, detail="bad request") == "http_error"
    assert (
        classify_connection_error(status_code=400, detail="Invalid API key provided")
        == "auth"
    )
    assert classify_connection_error(exc=httpx.ConnectTimeout("slow")) == "timeout"
    assert classify_connection_error(exc=httpx.ConnectError("refused")) == "network"
    assert classify_connection_error(exc=httpx.InvalidURL("bad port")) == "network"
    assert (
        classify_connection_error(exc=ProbeTargetBlocked("blocked")) == "target_blocked"
    )
    assert classify_connection_error(status_code=301, detail="") == "redirect"
    assert classify_connection_error(status_code=302, detail="") == "redirect"


@pytest.mark.asyncio
async def test_probe_401_model_absent_from_catalog_is_model_not_found(monkeypatch):
    """补全 401，且 /models 目录可解析但不含该 model_id → model_not_found。"""
    _patch_resolve(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "real-model"}]})
        return httpx.Response(401, json={"error": {"message": "Unauthorized"}})

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="sk-ok",
        model_id="test错误",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "model_not_found"
    assert result["model_id_found"] is False


@pytest.mark.asyncio
async def test_probe_401_with_invalid_key_stays_auth(monkeypatch):
    _patch_resolve(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/models"):
            return httpx.Response(401, json={"error": {"message": "invalid api key"}})
        return httpx.Response(401, json={"error": {"message": "Unauthorized"}})

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="bad",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "auth"


@pytest.mark.asyncio
async def test_probe_401_when_models_unauthenticated_but_model_listed_stays_auth(
    monkeypatch,
):
    """#7622：Key 错误，网关 /models 不鉴权仍回含该模型的目录 → 保持 auth。"""
    _patch_resolve(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "gpt-test"}]})
        return httpx.Response(401, json={"error": {"message": "Unauthorized"}})

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="bad-key",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "auth"


@pytest.mark.asyncio
async def test_probe_401_when_models_2xx_without_catalog_stays_auth(monkeypatch):
    """/models 仅 2xx、无有效目录内容时不得纠偏为 model_not_found。"""
    _patch_resolve(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/models"):
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(401, json={"error": {"message": "Unauthorized"}})

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="bad-key",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "auth"


@pytest.mark.asyncio
async def test_probe_invalid_port_returns_structured_failure():
    """非法端口在 urlsplit 阶段失败，应收成结构化 target_blocked，而不是 500。"""
    result = await probe_model_template_connection(
        api_base="http://example.com:abc/v1",
        api_key="sk-ok",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "target_blocked"


@pytest.mark.asyncio
async def test_probe_treats_redirect_as_failure(monkeypatch):
    _patch_resolve(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"location": "https://api.example.com/v1/chat/completions"},
            content=b"",
        )

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="http://api.example.com/v1",
        api_key="sk-ok",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["status_code"] == 302
    assert result["error_code"] == "redirect"


@pytest.mark.asyncio
async def test_probe_blocks_link_local_metadata(monkeypatch):
    _patch_resolve(monkeypatch, "169.254.169.254")
    result = await probe_model_template_connection(
        api_base="http://169.254.169.254/latest/meta-data",
        api_key="sk-ok",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "target_blocked"


@pytest.mark.asyncio
async def test_probe_blocks_loopback(monkeypatch):
    _patch_resolve(monkeypatch, "127.0.0.1")
    result = await probe_model_template_connection(
        api_base="http://127.0.0.1:8080/v1",
        api_key="sk-ok",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "target_blocked"


@pytest.mark.asyncio
async def test_probe_allows_private_rfc1918(monkeypatch):
    _patch_resolve(monkeypatch, _PRIVATE_IP)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == _PRIVATE_IP
        assert request.method == "POST"
        return httpx.Response(200, json=_ok_completion("ok"))

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="http://llm.internal/v1",
        api_key="sk-ok",
        model_id="local-model",
        model_provider="OpenAI",
        verify_ssl=False,
    )
    assert result["ok"] is True
    assert result["model_id_found"] is True


@pytest.mark.asyncio
async def test_probe_rejects_oversized_response(monkeypatch):
    _patch_resolve(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"x" * (conn.MAX_PROBE_RESPONSE_BYTES + 1),
            headers={"content-type": "application/json"},
        )

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="sk-ok",
        model_id="gpt-test",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["error_code"] == "target_blocked"
    assert "size limit" in (result["detail"] or "")


@pytest.mark.asyncio
async def test_router_test_connection_for_saved_template(manager_api, monkeypatch):
    _patch_resolve(monkeypatch)
    h = manager_api
    created = await h.post_json(
        "/model-templates",
        {
            "template_name": "conn-probe",
            "model_type": ["default"],
            "api_base": "https://api.example.com/v1",
            "api_key": "sk-live",
            "model_id": "gpt-probe",
            "model_provider": "OpenAI",
            "timeout": 10,
            "verify_ssl": False,
        },
    )
    tid = created["template_id"]

    def handler(request: httpx.Request) -> httpx.Response:
        assert "Bearer sk-live" in request.headers.get("Authorization", "")
        assert request.url.path.endswith("/chat/completions")
        body = json.loads(request.content.decode("utf-8"))
        if body.get("model") == "gpt-probe":
            return httpx.Response(200, json=_ok_completion())
        return httpx.Response(
            404,
            json={"error": {"message": "The model 'missing-model' does not exist"}},
        )

    _patch_client(monkeypatch, handler)

    result = await h.post_json(f"/model-templates/{tid}/test-connection", {})
    assert result["ok"] is True
    assert result["model_id_found"] is True

    draft = await h.post_json(
        "/model-templates/test-connection",
        {
            "api_base": "https://api.example.com/v1",
            "api_key": "sk-live",
            "model_id": "missing-model",
            "model_provider": "OpenAI",
        },
    )
    assert draft["ok"] is False
    assert draft["model_id_found"] is False
    assert draft["error_code"] == "model_not_found"


@pytest.mark.asyncio
async def test_probe_fails_when_model_id_missing(monkeypatch):
    _patch_resolve(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404,
            json={"error": {"message": "The model '乱' does not exist"}},
        )

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.example.com/v1",
        api_key="sk-ok",
        model_id="乱",
        model_provider="OpenAI",
    )
    assert result["ok"] is False
    assert result["model_id_found"] is False
    assert result["error_code"] == "model_not_found"


@pytest.mark.asyncio
async def test_probe_anthropic_messages_path(monkeypatch):
    _patch_resolve(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/messages")
        assert request.headers.get("x-api-key") == "sk-ant"
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "Hello"}],
                "usage": {"output_tokens": 1},
            },
        )

    _patch_client(monkeypatch, handler)
    result = await probe_model_template_connection(
        api_base="https://api.anthropic.com/v1",
        api_key="sk-ant",
        model_id="claude-test",
        model_provider="Anthropic",
    )
    assert result["ok"] is True
    assert result["model_id_found"] is True
