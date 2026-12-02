from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")

# MySQL / SQLAlchemy ``integer`` 列（有符号 INT32）可表示范围。
INT32_MIN = -2_147_483_648
INT32_MAX = 2_147_483_647

# 工作区配额字节数上限：取 JS Number 安全整数上限（2^53-1，约 8 PiB）。
# Web 端用 Number 计算「数值 × 单位」；超过该值会丢精度或序列化成指数形式，
# Pydantic int 解析将失败（int_parsing_size）。该值远小于 MySQL bigint 上限。
QUOTA_MAX_BYTES = 9_007_199_254_740_991

__all__ = ("ResponseModel", "INT32_MIN", "INT32_MAX", "QUOTA_MAX_BYTES")


class ResponseModel(BaseModel, Generic[T]):
    code: int = 0
    message: str = "ok"
    data: T | None = None
