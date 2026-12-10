"""外发文本的脱敏。

子进程的 stderr、异常文本都可能回显环境变量里的凭据——模型端点的 token、数据库
口令。这些文本最终会展示给浏览器用户，所以凡是外发的文本都要过一遍这里。

做法是**按值替换**：把进程环境变量里像是凭据的值收起来，在文本里原样出现就换成
占位符。不靠猜格式——各家的 token 长相没有规律，按正则猜漏掉比不脱敏更危险，因为
它会让人以为已经安全了。
"""

from __future__ import annotations

import os
import re
from typing import Iterable, Mapping

__all__ = ["SecretRedactor", "PLACEHOLDER"]

#: 替换之后显示的占位符。
PLACEHOLDER = "***"

#: 变量名里带这些词的，值当作凭据。
_SECRET_NAME = re.compile(r"api[_-]?key|token|secret|passw(or)?d|credential|private[_-]?key", re.I)

#: 短于这个长度的值不收：太短的串（比如 ``1``、``true``）会在正文里到处误中。
_MIN_SECRET_LENGTH = 8


class SecretRedactor:
    """按值替换已知凭据。"""

    def __init__(self, secrets: Iterable[str]) -> None:
        # 长的先替换：短值恰好是长值的一段时，先换短的会把长的替换出半截。
        self._secrets = sorted(
            {value for value in secrets if len(value) >= _MIN_SECRET_LENGTH},
            key=len,
            reverse=True,
        )

    @classmethod
    def from_environ(cls, environ: Mapping[str, str] | None = None) -> "SecretRedactor":
        """从环境变量里收集看起来像凭据的值。"""
        source = os.environ if environ is None else environ
        return cls(
            value for name, value in source.items() if _SECRET_NAME.search(name) and value
        )

    @property
    def known(self) -> int:
        """收了多少个凭据值。只报个数，不报内容。"""
        return len(self._secrets)

    def __call__(self, text: str) -> str:
        if not text:
            return text
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, PLACEHOLDER)
        return text
