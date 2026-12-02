"""故障分类：把各家厂商的错误归一成一套词表。

为什么这个必须在框架里：宿主要根据"是认证问题还是限流问题"决定重试、换端点还是
直接报错。如果每个适配器各定一套类别名，宿主就得为每家写一份 if-else——而实际
观察到的情况是，不同适配器各自抄了一份几乎相同的 HTTP 状态码映射表。

适配器只需要做一件事：从自家异常里抠出 HTTP 状态码或厂商错误码，调
:func:`classify`。类别名的语义和重试策略由框架统一维护。
"""

from __future__ import annotations

__all__ = ["FAILURE_CATEGORIES", "RETRYABLE_CATEGORIES", "classify", "classify_http_status"]

#: 归一化故障类别。新增类别要同时说明宿主该怎么反应，否则就是又一个没人处理的字符串。
FAILURE_CATEGORIES: frozenset[str] = frozenset(
    {
        #: 凭据缺失或失效 —— 宿主应当换凭据或提示用户登录，重试无用。
        "auth_required",
        #: 权限不足 —— 换凭据也没用，需要调整授权。
        "forbidden",
        #: 被限流 —— 退避后可重试。
        "rate_limited",
        #: 模型或端点不存在 —— 配置问题。
        "not_found",
        #: 请求本身不合法 —— provider 或宿主的 bug。
        "invalid_request",
        #: 上下文超长 —— 宿主应当压缩上下文后重试。
        "context_overflow",
        #: 厂商侧临时故障 —— 可重试。
        "upstream_unavailable",
        #: 超时 —— 可重试。
        "timeout",
        #: 网络问题 —— 可重试。
        "network",
        #: 被策略拦截（内容安全等）—— 不可重试。
        "policy_blocked",
        #: provider 进程崩溃或协议破裂 —— 需要重建会话。
        "provider_crash",
        #: 归不了类。
        "unknown",
    }
)

#: 可以退避重试的类别。
RETRYABLE_CATEGORIES: frozenset[str] = frozenset(
    {"rate_limited", "upstream_unavailable", "timeout", "network"}
)

_HTTP_STATUS_CATEGORY: dict[int, str] = {
    400: "invalid_request",
    401: "auth_required",
    403: "forbidden",
    404: "not_found",
    408: "timeout",
    413: "context_overflow",
    422: "invalid_request",
    429: "rate_limited",
    500: "upstream_unavailable",
    502: "upstream_unavailable",
    503: "upstream_unavailable",
    504: "timeout",
}


def classify_http_status(status: int | None) -> str | None:
    """HTTP 状态码 → 类别；无法判定返回 ``None``。"""
    if status is None:
        return None
    if status in _HTTP_STATUS_CATEGORY:
        return _HTTP_STATUS_CATEGORY[status]
    if 500 <= status < 600:
        return "upstream_unavailable"
    if 400 <= status < 500:
        return "invalid_request"
    return None


def classify(
    *,
    http_status: int | None = None,
    provider_code: str | None = None,
    exception: BaseException | None = None,
) -> str:
    """按可用线索归类，优先级：HTTP 状态码 > 厂商错误码 > 异常类型。

    三条线索都给不出结论时返回 ``"unknown"``——这比猜一个类别好，因为猜错会让宿主
    执行错误的重试策略。
    """
    category = classify_http_status(http_status)
    if category is not None:
        return category

    if provider_code:
        code = provider_code.lower()
        for needle, mapped in (
            ("auth", "auth_required"),
            ("unauthor", "auth_required"),
            ("credential", "auth_required"),
            ("forbidden", "forbidden"),
            ("permission", "forbidden"),
            ("rate", "rate_limited"),
            ("quota", "rate_limited"),
            ("not_found", "not_found"),
            ("context", "context_overflow"),
            ("too_long", "context_overflow"),
            ("timeout", "timeout"),
            ("policy", "policy_blocked"),
            ("safety", "policy_blocked"),
        ):
            if needle in code:
                return mapped

    if exception is not None:
        if isinstance(exception, TimeoutError):
            return "timeout"
        if isinstance(exception, (ConnectionError, OSError)):
            return "network"

    return "unknown"
