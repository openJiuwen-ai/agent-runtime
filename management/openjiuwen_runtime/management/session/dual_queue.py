# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""双 asyncio.Queue：系统（内部）消息优先于用户消息，均为可配置 maxsize。"""

from __future__ import annotations

import asyncio
from typing import Generic, TypeVar

from openjiuwen_runtime.foundation.log import get_logger

logger = get_logger(__name__)

T = TypeVar("T")


class PriorityDualAsyncQueues(Generic[T]):
    """先 drain 系统队列，再等待双队列；系统消息始终优先。"""

    def __init__(self, system_maxsize: int, user_maxsize: int) -> None:
        self._sys: asyncio.Queue[T] = asyncio.Queue(maxsize=system_maxsize)
        self._user: asyncio.Queue[T] = asyncio.Queue(maxsize=user_maxsize)
        self._available = asyncio.Event()
        self._closed = False
        logger.debug(
            "双队列已创建: system_maxsize=%s user_maxsize=%s", system_maxsize, user_maxsize
        )

    @property
    def closed(self) -> bool:
        return self._closed

    def mark_closed(self) -> None:
        self._closed = True
        self._available.set()
        logger.info("双队列已标记关闭, 不再接受入队")

    @property
    def system_maxsize(self) -> int:
        return self._sys.maxsize  # type: ignore[no-any-return, attr-defined]

    @property
    def user_maxsize(self) -> int:
        return self._user.maxsize  # type: ignore[no-any-return, attr-defined]

    def system_qsize(self) -> int:
        return self._sys.qsize()

    def user_qsize(self) -> int:
        return self._user.qsize()

    async def put_user(self, item: T) -> None:
        if self._closed:
            logger.error("双队列已关闭, 拒绝 put_user")
            raise RuntimeError("PriorityDualAsyncQueues is closed")
        await self._user.put(item)
        self._available.set()
        logger.debug("用户队列入队, 当前~长度=%s", self._user.qsize())

    async def put_system(self, item: T) -> None:
        if self._closed:
            logger.error("双队列已关闭, 拒绝 put_system")
            raise RuntimeError("PriorityDualAsyncQueues is closed")
        await self._sys.put(item)
        self._available.set()
        logger.debug("系统队列入队, 当前~长度=%s", self._sys.qsize())

    async def get(self) -> T:
        """Wait for one item, preferring system messages over user messages."""
        while True:
            # Only the caller removes an item. A cancelled wait must not leave
            # background readers that can consume messages after it exits.
            if not self._sys.empty():
                item = self._sys.get_nowait()
                logger.debug("Dequeued system item, sys=%s user=%s", self._sys.qsize(), self._user.qsize())
                return item
            if not self._user.empty():
                item = self._user.get_nowait()
                logger.debug("Dequeued user item, sys=%s user=%s", self._sys.qsize(), self._user.qsize())
                return item
            if self._closed:
                raise RuntimeError("PriorityDualAsyncQueues is closed and empty")

            # No await separates the empty checks from clearing the event.
            self._available.clear()
            await self._available.wait()
