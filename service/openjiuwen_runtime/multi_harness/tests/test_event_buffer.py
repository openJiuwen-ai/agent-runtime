"""事件缓冲的分级背压。

这组用例对应设计里那条决策：背压要真实现，不能像常见做法那样声明了三级策略却
硬编码成"只阻塞"。慢消费者（SSE 断流、标签页挂起）是必然会遇到的，此时的行为
必须是确定的。
"""

from __future__ import annotations

import asyncio

import pytest

from ..contract import (
    DiagnosticEvent,
    DiagnosticLevel,
    HarnessEvent,
    HarnessStateError,
    OutputChannel,
    OutputEvent,
    OutputOperation,
    OverflowPolicy,
    Retention,
    TurnUsage,
    UsageEvent,
    coalesce_key,
    retention_of,
)
from ..kit import EventBuffer


def delta(seq: int, text: str = "x", output_id: str = "o1") -> HarnessEvent:
    return HarnessEvent(
        sequence=seq,
        payload=OutputEvent(
            output_id=output_id,
            text=text,
            channel=OutputChannel.ANSWER,
            operation=OutputOperation.DELTA,
        ),
    )


def snapshot(seq: int, text: str, output_id: str = "o1") -> HarnessEvent:
    return HarnessEvent(
        sequence=seq,
        payload=OutputEvent(
            output_id=output_id,
            text=text,
            channel=OutputChannel.ANSWER,
            operation=OutputOperation.SNAPSHOT,
        ),
    )


def debug(seq: int) -> HarnessEvent:
    return HarnessEvent(
        sequence=seq,
        payload=DiagnosticEvent(level=DiagnosticLevel.DEBUG, message="noise"),
    )


def usage(seq: int, total: int) -> HarnessEvent:
    return HarnessEvent(
        sequence=seq,
        payload=UsageEvent(usage=TurnUsage(total_tokens=total), cumulative=True),
    )


def test_retention_levels() -> None:
    """保留级别的判定只能由框架做，provider 不能自己标。"""
    assert retention_of(delta(1).payload) is Retention.REQUIRED
    assert retention_of(snapshot(1, "full").payload) is Retention.COALESCIBLE
    assert retention_of(usage(1, 10).payload) is Retention.COALESCIBLE
    assert retention_of(debug(1).payload) is Retention.BEST_EFFORT


def test_coalesce_keys() -> None:
    assert coalesce_key(delta(1).payload) is None
    assert coalesce_key(snapshot(1, "a").payload) == ("output", "o1")
    assert coalesce_key(usage(1, 1).payload) == ("usage", "")


@pytest.mark.asyncio
async def test_snapshot_coalesces_in_place() -> None:
    """同一输出块的多次快照只保留最后一次，长度不增长。"""
    buffer = EventBuffer(capacity=4)
    for index in range(10):
        await buffer.put(snapshot(index + 1, f"v{index}"))

    cursor = buffer.cursor()
    await buffer.close()
    collected = [event async for event in cursor]

    assert len(collected) == 1
    assert collected[0].payload.text == "v9"


@pytest.mark.asyncio
async def test_cumulative_usage_coalesces() -> None:
    buffer = EventBuffer(capacity=2)
    for index in range(5):
        await buffer.put(usage(index + 1, (index + 1) * 10))

    cursor = buffer.cursor()
    await buffer.close()
    collected = [event async for event in cursor]

    assert len(collected) == 1
    assert collected[0].payload.usage.total_tokens == 50


@pytest.mark.asyncio
async def test_best_effort_dropped_to_make_room() -> None:
    """满了先丢尽力级，必需级一个不丢。"""
    buffer = EventBuffer(capacity=3, overflow=OverflowPolicy.DROP_OR_COALESCE_OR_BLOCK)
    await buffer.put(debug(1))
    await buffer.put(debug(2))
    await buffer.put(delta(3, "a"))
    # 满了：下一个必需级事件要进来，必须靠丢弃尽力级腾位置。
    await buffer.put(delta(4, "b"))

    assert buffer.dropped == 1
    cursor = buffer.cursor()
    await buffer.close()
    collected = [event async for event in cursor]
    texts = [e.payload.text for e in collected if isinstance(e.payload, OutputEvent)]
    assert texts == ["a", "b"]


@pytest.mark.asyncio
async def test_required_events_block_instead_of_dropping() -> None:
    """全是必需级且满了，只能阻塞生产者——不能悄悄丢对话内容。"""
    buffer = EventBuffer(capacity=2, overflow=OverflowPolicy.DROP_OR_COALESCE_OR_BLOCK)
    await buffer.put(delta(1, "a"))
    await buffer.put(delta(2, "b"))

    producer = asyncio.create_task(buffer.put(delta(3, "c")))
    await asyncio.sleep(0)
    assert not producer.done(), "缓冲已满时必需级事件必须阻塞"

    cursor = buffer.cursor()
    first = await cursor.__anext__()
    assert first.payload.text == "a"

    await asyncio.wait_for(producer, timeout=1.0)  # 消费后生产者继续
    await buffer.close()
    rest = [event async for event in cursor]
    assert [e.payload.text for e in rest] == ["b", "c"]


@pytest.mark.asyncio
async def test_block_policy_never_drops() -> None:
    """显式选了 BLOCK 的，连尽力级也不丢。"""
    buffer = EventBuffer(capacity=1, overflow=OverflowPolicy.BLOCK)
    await buffer.put(debug(1))

    producer = asyncio.create_task(buffer.put(delta(2, "a")))
    await asyncio.sleep(0)
    assert not producer.done()
    assert buffer.dropped == 0

    cursor = buffer.cursor()
    await cursor.__anext__()
    await asyncio.wait_for(producer, timeout=1.0)
    await buffer.close()
    await cursor.aclose()


@pytest.mark.asyncio
async def test_control_events_bypass_capacity() -> None:
    """控制类事件不受容量限制，也不阻塞——否则会出现持锁等消费者的死锁。"""
    buffer = EventBuffer(capacity=1)
    await buffer.put(delta(1, "a"))
    await asyncio.wait_for(buffer.put_control(debug(2)), timeout=0.5)

    cursor = buffer.cursor()
    await buffer.close()
    collected = [event async for event in cursor]
    assert len(collected) == 2


@pytest.mark.asyncio
async def test_control_event_wakes_waiting_consumer() -> None:
    """正阻塞等待的消费者必须被控制事件唤醒。"""
    buffer = EventBuffer(capacity=4)
    cursor = buffer.cursor()

    waiter = asyncio.create_task(cursor.__anext__())
    await asyncio.sleep(0)
    assert not waiter.done()

    await buffer.put_control(debug(1))
    event = await asyncio.wait_for(waiter, timeout=1.0)
    assert isinstance(event.payload, DiagnosticEvent)
    await cursor.aclose()


@pytest.mark.asyncio
async def test_single_consumer_lease() -> None:
    buffer = EventBuffer()
    cursor = buffer.cursor()
    with pytest.raises(HarnessStateError):
        buffer.cursor()
    await cursor.aclose()
    buffer.cursor()  # 释放后可再取


@pytest.mark.asyncio
async def test_closed_buffer_rejects_writes() -> None:
    buffer = EventBuffer()
    await buffer.close()
    with pytest.raises(HarnessStateError):
        await buffer.put(delta(1))


def test_capacity_must_be_positive() -> None:
    with pytest.raises(ValueError):
        EventBuffer(capacity=0)
