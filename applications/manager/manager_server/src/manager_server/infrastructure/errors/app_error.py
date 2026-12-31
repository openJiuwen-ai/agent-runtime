"""业务异常、请求语言解析与 FastAPI 异常注册。"""

from __future__ import annotations

from typing import Any, Mapping

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from manager_server.infrastructure.errors.catalog import format_error_message

DEFAULT_LOCALE = "en"
SUPPORTED = ("zh", "en")


def normalize_locale(value: str | None) -> str | None:
    if not value:
        return None
    token = value.strip().lower().replace("_", "-")
    if not token:
        return None
    # Accept-Language 可能是 "zh-CN,zh;q=0.9,en;q=0.8"
    primary = token.split(",", 1)[0].split(";", 1)[0].strip()
    if primary.startswith("zh"):
        return "zh"
    if primary.startswith("en"):
        return "en"
    return None


def resolve_locale(request: Request | None = None, *, explicit: str | None = None) -> str:
    """解析最终语言；无法识别时回退英文。"""
    if explicit:
        normalized = normalize_locale(explicit)
        if normalized:
            return normalized
    if request is not None:
        for header in ("x-language", "accept-language"):
            normalized = normalize_locale(request.headers.get(header))
            if normalized:
                return normalized
    return DEFAULT_LOCALE


class AppError(Exception):
    """带稳定错误码的业务异常。"""

    def __init__(
        self,
        code: str,
        *,
        status_code: int = 400,
        params: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self.code = str(code).strip()
        self.status_code = int(status_code)
        merged: dict[str, Any] = dict(params or {})
        merged.update(kwargs)
        self.params = merged
        # str(exc) 默认英文，便于日志与单测断言
        super().__init__(format_error_message(self.code, "en", self.params))

    def message(self, locale: str) -> str:
        return format_error_message(self.code, locale, self.params)

    def to_detail(self, locale: str) -> dict[str, Any]:
        detail: dict[str, Any] = {
            "code": self.code,
            "message": self.message(locale),
        }
        # 附带插值参数，便于前端二次本地化或调试
        for key, value in self.params.items():
            if key in detail:
                continue
            detail[key] = value
        return detail


async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    locale = resolve_locale(request)
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.to_detail(locale)},
    )


async def request_validation_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """可识别的契约校验句升成结构化 400，供管理面按界面语言展示。

    仅当整次请求只有一条校验错误且可分类时才改写；多条错误保留 FastAPI
    原始 422 数组，避免丢掉同批其它字段问题。
    """
    # 延迟导入：core.template 包初始化会再依赖本模块的 AppError。
    from manager_server.core.template.runtime_validation import (
        classify_message,
        validation_http_detail,
    )

    errors = exc.errors()
    if len(errors) == 1:
        classified = classify_message(str(errors[0].get("msg") or ""))
        if classified is not None:
            return JSONResponse(
                status_code=400,
                content={"detail": validation_http_detail(classified)},
            )
    return await request_validation_exception_handler(request, exc)


def register_error_handlers(app: FastAPI) -> None:
    """在应用工厂中注册；幂等（重复注册会覆盖）。"""
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, request_validation_handler)
