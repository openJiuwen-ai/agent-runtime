"""租户：一组"组织、机器人、用户"对应的使用空间。

工作目录、会话历史、检查点和进程内的会话表都按租户分开。租户键在这里算一次，往下
只用摘要：三元组原文不落盘，也不进日志。

身份以 gateway 发来的三个请求头为准（``X-Group-Id``、``X-Bot-Id``、``X-User-Id``）。
本运行时自己不认证用户，所以网络上只允许 gateway 访问它。键的算法与 gateway 的
``build_tenant_key`` 相同，原生 agent server 的租户目录也是按它分的。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Mapping

__all__ = ["Tenant", "MissingIdentity", "tenant_from_headers"]

#: 没有组织的用户，组织这一维按它算。
DEFAULT_GROUP = "default"


class MissingIdentity(Exception):
    """请求没带够能确定租户的身份头。"""


@dataclass(frozen=True, slots=True)
class Tenant:
    """一次调用属于哪个租户。

    Attributes:
        key: 租户键，``md5("{group_id}::{bot_id}::{user_id}")``，32 位十六进制。工作
            目录拿它当目录名。
        agent_id: 带租户键的智能体标识。历史、检查点和会话表按"它加会话 id"存取，所以
            同一个会话 id 出现在两个租户下是两个互不相干的会话。前面留着进程级的
            智能体标识，是因为几个运行时会共用同一个库。
    """

    key: str
    agent_id: str


def tenant_from_headers(headers: Mapping[str, str], *, agent_id: str) -> Tenant:
    """从 gateway 发来的三个身份头算出租户。

    gateway 只在值非空时才发 ``X-Group-Id``，没有组织的用户就是不带这个头，所以组织
    缺失按 :data:`DEFAULT_GROUP` 算。用户和机器人缺了就定不了租户，抛
    :class:`MissingIdentity`。

    Raises:
        MissingIdentity: ``X-User-Id`` 或 ``X-Bot-Id`` 缺失或为空。
    """
    head = {str(name).lower(): str(value).strip() for name, value in headers.items()}
    missing = [
        name for name in ("X-User-Id", "X-Bot-Id") if not head.get(name.lower())
    ]
    if missing:
        raise MissingIdentity(
            "tenant identity is missing: " + " and ".join(missing) + " header(s) are required"
        )
    raw = "::".join(
        (head.get("x-group-id") or DEFAULT_GROUP, head["x-bot-id"], head["x-user-id"])
    )
    key = hashlib.md5(raw.encode("utf-8")).hexdigest()
    return Tenant(key=key, agent_id=f"{agent_id}:{key}")
