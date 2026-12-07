"""Manager 业务错误码与本地化。

用法：
    from manager_server.infrastructure.errors import AppError, ErrorCodes

    raise AppError(ErrorCodes.RESOURCE_ID_ALREADY_EXISTS, resource_id=rid)

前端通过 ``Accept-Language`` / ``X-Language`` 传入语言；全局 handler 渲染：
    {"detail": {"code": "...", "message": "..."}}

- ``catalog.py``：错误码与文案目录（后续持续增补）
- ``app_error.py``：AppError、语言解析、FastAPI handler 注册
"""

from manager_server.infrastructure.errors.app_error import (
    DEFAULT_LOCALE,
    SUPPORTED,
    AppError,
    normalize_locale,
    register_error_handlers,
    resolve_locale,
)
from manager_server.infrastructure.errors.catalog import ErrorCodes, format_error_message

__all__ = (
    "AppError",
    "DEFAULT_LOCALE",
    "ErrorCodes",
    "SUPPORTED",
    "format_error_message",
    "normalize_locale",
    "register_error_handlers",
    "resolve_locale",
)
