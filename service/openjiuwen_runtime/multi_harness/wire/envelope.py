"""一元响应的信封。

gateway 拆一元响应的代码只认一种形状（已核对其 ``http_unary_to_agent_response``）::

    成功   {"request_id", "ok": true,  "data": {...}, "metadata": {...}}
    失败   {"request_id", "ok": false, "error": {"code", "message", "details"}}

两个容易踩的点：

- ``ok`` 缺省按**失败**算。返回一个裸的业务对象，在 gateway 看来就是"失败了，而且
  没说为什么"。
- 状态码 >= 500 或 429 会让 gateway 把这次调用判成"这个副本坏了"并换一个重来；
  404 之类的其余 4xx 不换，但业务上的"找不到"按约定也走 HTTP 200 加失败信封。
  所以**这里的失败一律 HTTP 200**。
"""

from __future__ import annotations

from typing import Any, Mapping

__all__ = ["ok_body", "error_body"]


def ok_body(
    request_id: str,
    data: Mapping[str, Any] | None = None,
    *,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """成功信封。``data`` 是业务结果；``None`` 表示没有。"""
    body: dict[str, Any] = {"request_id": request_id, "ok": True, "data": dict(data or {})}
    if metadata:
        body["metadata"] = dict(metadata)
    return body


def error_body(
    request_id: str,
    code: str,
    message: str,
    *,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """失败信封。``message`` 会展示给用户，**调用方必须先脱敏**。"""
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = dict(details)
    return {"request_id": request_id, "ok": False, "error": error}
