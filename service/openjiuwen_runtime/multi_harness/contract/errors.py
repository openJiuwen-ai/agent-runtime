"""框架异常体系。

异常分三类，调用方按类处理，不需要看消息文本：

- :class:`HarnessStateError`     时序错了（在不该调的状态下调了）
- :class:`UnsupportedCapability` 能力不匹配（这个 harness 不支持该动作）
- :class:`ProtocolError`         契约违背（provider 产出了不合法的数据）

这三类都是**可预期**的，宿主应当捕获。provider 内部的厂商异常不要直接外抛，
用 :class:`ProviderError` 包一层，并带上归一化后的故障类别。
"""

from __future__ import annotations

__all__ = [
    "HarnessError",
    "HarnessStateError",
    "UnsupportedCapability",
    "ProtocolError",
    "CheckpointConflict",
    "ProviderError",
]


class HarnessError(RuntimeError):
    """框架所有异常的根。"""


class HarnessStateError(HarnessError):
    """在当前状态下这个动作不合法，或并发约束被破坏。

    典型场景：未 ``start`` 就 ``send``；已有活跃事件游标时再开第二个。
    """


class UnsupportedCapability(HarnessError):
    """harness 没有声明该能力。

    宿主应当先用 ``card.supports(...)`` 预检并走降级，不要靠捕获本异常来试探——
    试探会在 provider 侧留下半启动的状态。
    """

    def __init__(self, harness_name: str, capability: str) -> None:
        super().__init__(f"harness {harness_name!r} does not support {capability}")
        self.harness_name = harness_name
        self.capability = capability


class ProtocolError(HarnessError):
    """provider 产出的数据违背契约不变量。

    这类错误指向 provider 的 bug，不是用户输入问题；宿主可以把它当作该
    provider 不可用的信号。
    """


class CheckpointConflict(ProtocolError):
    """检查点写入冲突：序号回退，或乐观并发校验失败。"""


class ProviderError(HarnessError):
    """包装厂商侧异常，附带归一化的故障类别。

    ``category`` 取 :data:`~openjiuwen_runtime.multi_harness.kit.failures.FAILURE_CATEGORIES`
    中的值。保留 ``__cause__`` 方便排查，但注意：厂商异常文本可能带凭据或环境变量，
    外发给用户前必须经过脱敏。
    """

    def __init__(self, message: str, *, category: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable
