"""集群资源 ID（instance_*_resource.resource_id）格式。

与前端 ``RESOURCE_ID_PATTERN`` 对齐：仅英文字母、数字、下划线、连字符；最长 100。
留空由服务端 ``new_uuid4()`` 生成。
"""

from __future__ import annotations

import re
from typing import Any

RESOURCE_ID_MAX_LENGTH = 100
RESOURCE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


def normalize_optional_resource_id(value: Any) -> str | None:
    """规范化可选 resource_id。

    - ``None`` / 空白串 → ``None``（交由服务端生成）
    - 非 ``str`` → ``ValueError``
    - 非空但不匹配字符集/长度 → ``ValueError``
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("resource_id must be a string")
    text = value.strip()
    if not text:
        return None
    if not RESOURCE_ID_PATTERN.fullmatch(text):
        raise ValueError(
            "resource_id must be 1-100 characters of letters, digits, "
            "underscore or hyphen"
        )
    return text


def is_valid_resource_id(value: str) -> bool:
    """非空 resource_id 是否合法（已 strip 的调用方自行处理空白）。"""
    return bool(RESOURCE_ID_PATTERN.fullmatch(value))
