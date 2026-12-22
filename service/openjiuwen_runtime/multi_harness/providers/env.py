"""子进程环境：宿主的环境变量里哪些可以交给厂商进程。

宿主进程的环境里带着整个平台的口令（共享库、对象存储、身份中心），因为部署时各组件
共用同一份 Secret。厂商 CLI 跑的每一条命令都读得到自己进程的环境变量，原样继承下去，
等于把平台口令交给了每一个能对话的租户。三家适配器拼环境变量时都从这里起步。
"""

from __future__ import annotations

import os
from typing import Iterable

__all__ = ["SECRET_MARKERS", "inheritable_env"]

#: 变量名里带这些词的按口令处理。部署模板里现有的口令变量名都命中，新增的要照这个命名。
SECRET_MARKERS = ("PASSWORD", "SECRET", "TOKEN", "CREDENTIAL", "API_KEY", "ACCESS_KEY")


def inheritable_env(keep: Iterable[str] = ()) -> dict[str, str]:
    """宿主环境去掉口令类变量之后的部分，``keep`` 里点名的不去。

    按名字判断是有意的轻量做法，不用白名单：名字里没有这些词的口令会漏过去。各家调模型
    用的凭据必须留给子进程，由调用方点名。子进程确实需要的别的口令类变量，部署方在适配器
    配置的 ``env`` 里显式写，那里是原样传的。
    """
    named = frozenset(keep)
    return {
        name: value
        for name, value in os.environ.items()
        if name in named or not any(marker in name for marker in SECRET_MARKERS)
    }
