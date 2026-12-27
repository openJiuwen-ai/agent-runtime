# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""业务错误码与本地化。"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from manager_server.infrastructure.errors import (
    AppError,
    ErrorCodes,
    normalize_locale,
    register_error_handlers,
    resolve_locale,
)


def test_resolve_locale_from_headers():
    assert normalize_locale("zh-CN") == "zh"
    assert normalize_locale("en-US,en;q=0.9") == "en"
    assert normalize_locale("fr") is None
    # X-Language 优先于 Accept-Language；无法识别时回退英文
    assert resolve_locale(SimpleNamespace(headers={"x-language": "en", "accept-language": "zh-CN"})) == "en"
    assert resolve_locale(SimpleNamespace(headers={"accept-language": "zh-CN"})) == "zh"
    assert resolve_locale(SimpleNamespace(headers={})) == "en"


def test_normalize_locale_uses_highest_acceptable_supported_language():
    assert normalize_locale("fr-FR, zh-CN;q=0.9, en;q=0.5") == "zh"
    assert normalize_locale("en;q=0.1, ZH_Hant;q=0.9") == "zh"
    assert normalize_locale("zh;q=0.8, en;q=0.8") == "zh"
    assert normalize_locale("zh;q=0, en;q=0.4") == "en"
    assert normalize_locale("zh;q=0, fr") is None
    assert normalize_locale("zh;q=invalid, en;q=0.5") == "en"
    assert normalize_locale("eng, zh") == "zh"


def test_resolve_locale_keeps_explicit_and_header_priority():
    request = SimpleNamespace(headers={"x-language": "en", "accept-language": "fr, zh;q=0.9"})
    assert resolve_locale(request, explicit="zh") == "zh"
    assert resolve_locale(request) == "en"


def test_global_handler_returns_localized_detail():
    """端到端：语言头 → 错误码 + 本地化 message + 插值参数。"""
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    def boom():
        raise AppError(
            ErrorCodes.RESOURCE_ID_ALREADY_EXISTS,
            status_code=409,
            resource_id="runtime-_01",
        )

    client = TestClient(app)
    zh = client.get("/boom", headers={"Accept-Language": "zh-CN"})
    assert zh.status_code == 409
    assert zh.json() == {
        "detail": {
            "code": "resource_id_already_exists",
            "message": "资源 ID 已存在：runtime-_01",
            "resource_id": "runtime-_01",
        }
    }

    en = client.get("/boom", headers={"X-Language": "en"})
    assert en.status_code == 409
    assert en.json()["detail"]["code"] == "resource_id_already_exists"
    assert en.json()["detail"]["message"] == "Resource ID already exists: runtime-_01"

    preferred = client.get("/boom", headers={"Accept-Language": "fr-FR, zh-CN;q=0.9, en;q=0.5"})
    assert preferred.status_code == 409
    assert preferred.json() == zh.json()

    excluded = client.get("/boom", headers={"Accept-Language": "zh;q=0, en"})
    assert excluded.status_code == 409
    assert excluded.json() == en.json()
