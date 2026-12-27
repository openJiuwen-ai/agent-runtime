"""业务异常、请求语言解析与 FastAPI 异常注册。"""

from __future__ import annotations

import re
from typing import Any, Mapping

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from manager_server.infrastructure.errors.catalog import format_error_message

DEFAULT_LOCALE = "en"
SUPPORTED = ("zh", "en")


def normalize_locale(value: str | None) -> str | None:
    """Pick the highest-weight supported language, keeping header order for ties."""
    if not value:
        return None
    best_locale = None
    best_weight = 0.0
    for item in value.lower().replace("_", "-").split(","):
        tag, separator, parameter = item.partition(";")
        primary = tag.strip().partition("-")[0]
        if primary not in SUPPORTED:
            continue
        weight = 1.0
        if separator:
            match = re.fullmatch(r"q=(0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", parameter.strip())
            if not match:
                continue
            weight = float(match.group(1))
        if weight > best_weight:
            best_locale, best_weight = primary, weight
    return best_locale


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


def register_error_handlers(app: FastAPI) -> None:
    """在应用工厂中注册；幂等（重复注册会覆盖）。"""
    app.add_exception_handler(AppError, app_error_handler)
