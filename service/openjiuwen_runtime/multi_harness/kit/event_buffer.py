"""有界事件缓冲：单生产者、单消费者，带分级背压。

慢消费者是必然会遇到的——SSE 客户端断流、浏览器标签页挂起、下游写盘卡住。此时
缓冲区会满，必须有确定的行为。本模块按事件的保留级别分级处理：

- 尽力级（调试诊断）：直接丢
- 可合并级（快照、累计用量）：后者覆盖前者
- 必需级（增量、工具生命周期、终态）：阻塞生产者

"一律阻塞"看着安全，实际是把慢消费者的压力原样传导给厂商子进程，可能把它拖到
超时；而"一律丢弃"会让对话出现无法解释的断裂。分级是唯一说得通的做法。

**单消费者**是刻意的约束：事件流有状态（序号单调、终态结束），两个消费者各读一半
只会得到两份残缺的流。第二个游标直接报错，而不是悄悄分流。
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import AsyncIterator

from ..contract.errors import HarnessStateError
from ..contract.events import (
    HarnessEvent,
    OverflowPolicy,
    Retention,
    coalesce_key,
    retention_of,
)

__all__ = ["EventBuffer", "BufferedCursor"]

_END = object()


class EventBuffer:
    """有界缓冲，按保留级别做溢出处理。

    Args:
        capacity: 容量上限，必须为正。
        overflow: 溢出策略。
    """

    def __init__(
        self,
        *,
        capacity: int = 1024,
        overflow: OverflowPolicy = OverflowPolicy.DROP_OR_COALESCE_OR_BLOCK,
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        self._capacity = capacity
        self._overflow = overflow
        self._items: list[HarnessEvent | object] = []
        #: 可合并事件的归并键 → 在 ``_items`` 中的位置。
        self._coalescible: OrderedDict[tuple[str, str], int] = OrderedDict()
        self._not_empty = asyncio.Condition()
        self._space = asyncio.Condition()
        self._closed = False
        self._cursor_taken = False
        self._dropped = 0

    @property
    def dropped(self) -> int:
        """被丢弃的尽力级事件数，用于观测；非零说明消费侧跟不上。"""
        return self._dropped

    async def put(self, event: HarnessEvent) -> None:
        """写入一个事件；缓冲满时按策略处理，必要时阻塞。"""
        while True:
            async with self._not_empty:
                if self._closed:
                    raise HarnessStateError("event buffer is closed")
                if len(self._items) < self._capacity or self._make_room(event):
                    self._append(event)
                    self._not_empty.notify_all()
                    return
            # 满且无法腾挪：等消费者取走再试。
            async with self._space:
                await self._space.wait()

    def _append(self, event: HarnessEvent) -> None:
        key = coalesce_key(event.payload)
        if key is not None:
            existing = self._coalescible.get(key)
            if existing is not None and existing < len(self._items):
                # 同一归并键已在队列里：直接覆盖，不增加长度。
                self._items[existing] = event
                return
            self._coalescible[key] = len(self._items)
        self._items.append(event)

    def _make_room(self, incoming: HarnessEvent) -> bool:
        """尝试腾出一个位置；成功返回 ``True``。"""
        if self._overflow is OverflowPolicy.BLOCK:
            return False

        # 入站事件本身可合并且已有同键项时，``_append`` 会原地覆盖，不需要腾位置。
        key = coalesce_key(incoming.payload)
        if key is not None and key in self._coalescible:
            return True

        if self._overflow is OverflowPolicy.DROP_OR_COALESCE_OR_BLOCK:
            for index, item in enumerate(self._items):
                if isinstance(item, HarnessEvent) and retention_of(item.payload) is Retention.BEST_EFFORT:
                    self._drop_at(index)
                    self._dropped += 1
                    return True
        return False

    def _drop_at(self, index: int) -> None:
        del self._items[index]
        # 位置变了，重建归并索引。缓冲不大，直接重建比维护偏移简单且不易错。
        self._reindex()

    def _reindex(self) -> None:
        self._coalescible.clear()
        for index, item in enumerate(self._items):
            if not isinstance(item, HarnessEvent):
                continue
            key = coalesce_key(item.payload)
            if key is not None:
                self._coalescible[key] = index

    async def put_control(self, event: HarnessEvent) -> None:
        """写入一个控制类事件，**不受容量限制、永不阻塞**。

        状态迁移这类事件必须到达（宿主靠它判断实例可用性），而且数量有界——每轮
        最多几个。如果走 :meth:`put` 的背压路径，会出现"缓冲满 → 状态迁移阻塞 →
        持锁等待消费者"的死锁风险。

        仍然经条件变量通知，否则正阻塞在 :meth:`_get` 的消费者醒不过来。
        """
        async with self._not_empty:
            if self._closed:
                raise HarnessStateError("event buffer is closed")
            self._items.append(event)
            self._reindex()
            self._not_empty.notify_all()

    async def close(self) -> None:
        """关闭缓冲：消费者取完剩余事件后迭代结束。幂等。"""
        async with self._not_empty:
            if self._closed:
                return
            self._closed = True
            self._items.append(_END)
            self._not_empty.notify_all()

    async def _get(self) -> HarnessEvent | object:
        async with self._not_empty:
            while not self._items:
                if self._closed:
                    return _END
                await self._not_empty.wait()
            item = self._items.pop(0)
            self._reindex()
        async with self._space:
            self._space.notify_all()
        return item

    def cursor(self) -> "BufferedCursor":
        """取得唯一的消费游标。

        Raises:
            HarnessStateError: 已有活跃游标。
        """
        if self._cursor_taken:
            raise HarnessStateError("event stream already has an active consumer")
        self._cursor_taken = True
        return BufferedCursor(self)

    def _release_cursor(self) -> None:
        self._cursor_taken = False


class BufferedCursor:
    """:class:`EventBuffer` 的消费游标。"""

    def __init__(self, buffer: EventBuffer) -> None:
        self._buffer = buffer
        self._closed = False

    def __aiter__(self) -> AsyncIterator[HarnessEvent]:
        return self

    async def __anext__(self) -> HarnessEvent:
        if self._closed:
            raise StopAsyncIteration
        item = await self._buffer._get()
        if item is _END:
            self._closed = True
            self._buffer._release_cursor()
            raise StopAsyncIteration
        assert isinstance(item, HarnessEvent)
        return item

    async def aclose(self) -> None:
        """释放游标；幂等。"""
        if self._closed:
            return
        self._closed = True
        self._buffer._release_cursor()
