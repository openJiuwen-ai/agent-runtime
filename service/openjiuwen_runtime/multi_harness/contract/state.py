"""harness 生命周期状态机。

与常见实现的一个区别：这里有 :attr:`HarnessState.CREATED`。实例刚构造出来是
``CREATED`` 而不是 ``TERMINATED``——否则"从未启动"和"已经停了"无法区分，宿主
拿到一个 ``TERMINATED`` 实例时不知道该 ``start`` 还是该丢弃。

合法迁移在本模块集中声明并由基类校验，provider 不自己迁移状态。
"""

from __future__ import annotations

from enum import Enum

__all__ = ["HarnessState", "is_legal_transition", "LEGAL_TRANSITIONS"]


class HarnessState(str, Enum):
    """harness 实例的生命周期状态。"""

    #: 已构造，尚未 ``start``。
    CREATED = "created"
    #: 已启动，当前没有执行中的一轮。
    IDLE = "idle"
    #: 正在执行一轮。
    RUNNING = "running"
    #: 已停止，不可再用；需要新实例。
    TERMINATED = "terminated"


#: 合法迁移表。键是源状态，值是允许到达的状态集合。
#:
#: 注意 ``TERMINATED`` 是吸收态：停掉的实例不能复活，宿主必须新建。这条约束让
#: 会话层可以安全地把 ``TERMINATED`` 当作"从注册表摘除"的信号。
LEGAL_TRANSITIONS: dict[HarnessState, frozenset[HarnessState]] = {
    HarnessState.CREATED: frozenset({HarnessState.IDLE, HarnessState.TERMINATED}),
    HarnessState.IDLE: frozenset({HarnessState.RUNNING, HarnessState.TERMINATED}),
    HarnessState.RUNNING: frozenset({HarnessState.IDLE, HarnessState.TERMINATED}),
    HarnessState.TERMINATED: frozenset(),
}


def is_legal_transition(old: HarnessState, new: HarnessState) -> bool:
    """迁移是否合法。

    同状态到同状态视为合法（幂等），基类据此跳过重复事件。
    """
    if old is new:
        return True
    return new in LEGAL_TRANSITIONS[old]
