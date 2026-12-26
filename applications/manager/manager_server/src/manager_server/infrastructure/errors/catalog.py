"""业务错误码与多语言文案目录。

新增错误：
1. 在 ``ErrorCodes`` 登记常量
2. 在 ``_MESSAGES`` 补齐 zh / en 文案（占位符与 ``AppError`` 的 params 对齐）
"""

from __future__ import annotations

from typing import Any, Mapping


class ErrorCodes:
    """业务错误码常量（稳定字符串，勿随意改名）。"""

    # —— 实例资源 ——
    RESOURCE_ID_ALREADY_EXISTS = "resource_id_already_exists"
    RESOURCE_ID_INVALID = "resource_id_invalid"
    INSTANCE_AGENT_RESOURCE_NOT_FOUND = "instance_agent_resource_not_found"
    INSTANCE_SERVICE_RESOURCE_NOT_FOUND = "instance_service_resource_not_found"

    # —— 模板 ——
    SKILL_PREBUILT_TEMPLATE_NOT_FOUND = "skill_prebuilt_template_not_found"
    REFERENCED_TEMPLATE_NOT_FOUND = "referenced_template_not_found"


# locale → { code → template }
_MESSAGES: dict[str, dict[str, str]] = {
    "zh": {
        ErrorCodes.RESOURCE_ID_ALREADY_EXISTS: "资源 ID 已存在：{resource_id}",
        ErrorCodes.RESOURCE_ID_INVALID: "资源 ID 格式无效：{resource_id}（仅英文字母、数字、下划线和连字符，最长 100）",
        ErrorCodes.INSTANCE_AGENT_RESOURCE_NOT_FOUND: "Agent 资源不存在：{resource_id}",
        ErrorCodes.INSTANCE_SERVICE_RESOURCE_NOT_FOUND: "运行时资源不存在：{resource_id}",
        ErrorCodes.SKILL_PREBUILT_TEMPLATE_NOT_FOUND: "预置技能模板不存在或已被删除，请刷新列表后重试",
        ErrorCodes.REFERENCED_TEMPLATE_NOT_FOUND: (
            "引用的模板不存在或已被删除：{template_id}。请重新选择后再保存。"
        ),
    },
    "en": {
        ErrorCodes.RESOURCE_ID_ALREADY_EXISTS: "Resource ID already exists: {resource_id}",
        ErrorCodes.RESOURCE_ID_INVALID: (
            "Invalid resource ID: {resource_id} "
            "(letters, digits, underscore and hyphen only; max 100 characters)"
        ),
        ErrorCodes.INSTANCE_AGENT_RESOURCE_NOT_FOUND: "Agent resource not found: {resource_id}",
        ErrorCodes.INSTANCE_SERVICE_RESOURCE_NOT_FOUND: "Runtime resource not found: {resource_id}",
        ErrorCodes.SKILL_PREBUILT_TEMPLATE_NOT_FOUND: (
            "Preset skill template not found or deleted. Refresh the list and try again."
        ),
        ErrorCodes.REFERENCED_TEMPLATE_NOT_FOUND: (
            "Referenced template was not found or has been deleted: {template_id}. "
            "Select another template and try again."
        ),
    },
}

_FALLBACK_LOCALES = ("en", "zh")


class _SafeMap(dict[str, Any]):
    """缺省占位符原样保留，避免文案漏参时抛 KeyError。"""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def format_error_message(
    code: str,
    locale: str,
    params: Mapping[str, Any] | None = None,
) -> str:
    """按语言渲染错误文案；未知 code / 语言时有序回退到 en → zh → 错误码。"""
    lang = (locale or "en").lower()
    if lang.startswith("zh"):
        lang = "zh"
    elif lang.startswith("en"):
        lang = "en"

    catalog = _MESSAGES.get(lang)
    template = catalog.get(code) if catalog else None
    if not template:
        for fallback in _FALLBACK_LOCALES:
            template = _MESSAGES.get(fallback, {}).get(code)
            if template:
                break
    if not template:
        return code

    try:
        return template.format_map(_SafeMap(params or {}))
    except Exception:  # noqa: BLE001 — 文案渲染失败时仍返回可读回退
        return template
