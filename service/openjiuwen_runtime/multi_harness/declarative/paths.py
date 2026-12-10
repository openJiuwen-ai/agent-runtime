"""描述符里的字段路径与匹配谓词。

声明式接入要回答两个问题：**这帧是什么**（谓词）、**值在哪**（路径）。两者都必须
满足三条要求：

1. **不能用 ``eval``**。描述符可能来自第三方包或用户上传，拿它当代码执行等于给
   任意代码执行开门。这里用受限语法自己解析。
2. **加载期就能查错**。路径写错、谓词写歪，必须在装载描述符时报错，而不是等到
   某一帧真的到达才炸——那时错误现场离配置已经很远了。
3. **缺字段不是错误**。真实 CLI 的帧字段是可选的，取不到就返回默认值，整条流
   不能因此中断。

路径语法：点分，数字段表示数组下标。``delta.text``、``content.0.type``。
谓词语法：``<路径> == <字面量>`` 或 ``<路径> != <字面量>``。字面量支持裸词、带引号
的字符串、整数、``true`` / ``false`` / ``null``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

__all__ = ["parse_path", "resolve", "Predicate", "parse_predicate", "PathError"]


class PathError(ValueError):
    """路径或谓词写法不合法。由加载期校验抛出。"""


_SEGMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$|^\d+$")
_PREDICATE = re.compile(r"^\s*(?P<path>[^!=]+?)\s*(?P<op>==|!=)\s*(?P<value>.+?)\s*$")


def parse_path(expr: str) -> tuple[str, ...]:
    """把点分路径解析成段序列；写法不合法时抛 :class:`PathError`。

    Raises:
        PathError: 空路径、空段（``a..b``）、或段里有非法字符。
    """
    if not isinstance(expr, str) or not expr.strip():
        raise PathError("path must be a non-empty string")
    raw = expr.strip()
    # 容忍 JSONPath 风格的前缀，描述符写 $.a.b 和 a.b 等价。
    if raw.startswith("$."):
        raw = raw[2:]
    elif raw == "$":
        raise PathError("path '$' selects the whole frame; name a field instead")

    segments = raw.split(".")
    for segment in segments:
        if not segment:
            raise PathError(f"path {expr!r} has an empty segment")
        if not _SEGMENT.match(segment):
            raise PathError(f"path {expr!r} has an invalid segment {segment!r}")
    return tuple(segments)


def resolve(data: Any, path: Sequence[str], default: Any = None) -> Any:
    """按路径取值；取不到返回 ``default``。

    **取不到不是错误**：CLI 的帧字段大多可选，为一个缺失字段中断整条流是错的。
    """
    current = data
    for segment in path:
        if isinstance(current, Mapping):
            if segment not in current:
                return default
            current = current[segment]
        elif isinstance(current, (list, tuple)):
            if not segment.isdigit():
                return default
            index = int(segment)
            if index >= len(current):
                return default
            current = current[index]
        else:
            return default
    return current


def _parse_literal(raw: str) -> Any:
    """解析谓词右侧的字面量。"""
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered == "null" or lowered == "none":
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if not text:
        raise PathError("predicate is missing a value on the right-hand side")
    return text


@dataclass(frozen=True, slots=True)
class Predicate:
    """一条匹配规则：某个路径上的值等于（或不等于）某个字面量。"""

    path: tuple[str, ...]
    expected: Any
    negate: bool = False

    def matches(self, frame: Any) -> bool:
        actual = resolve(frame, self.path)
        # 宽松比较：CLI 常把数字当字符串发，``index == 0`` 应当匹配 ``"0"``。
        equal = actual == self.expected
        if not equal and isinstance(self.expected, (int, bool)) and isinstance(actual, str):
            equal = str(self.expected).lower() == actual.lower()
        return (not equal) if self.negate else equal


def parse_predicate(expr: str) -> Predicate:
    """解析 ``<路径> == <字面量>`` 形式的谓词。

    Raises:
        PathError: 缺比较符、路径或字面量不合法。
    """
    if not isinstance(expr, str) or not expr.strip():
        raise PathError("predicate must be a non-empty string")
    match = _PREDICATE.match(expr)
    if match is None:
        raise PathError(
            f"predicate {expr!r} is not of the form '<path> == <value>' "
            f"(supported operators: ==, !=)"
        )
    return Predicate(
        path=parse_path(match.group("path")),
        expected=_parse_literal(match.group("value")),
        negate=match.group("op") == "!=",
    )
