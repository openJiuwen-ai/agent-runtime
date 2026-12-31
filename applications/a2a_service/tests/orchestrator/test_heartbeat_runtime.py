# coding: utf-8
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from a2a.server.events import EventQueue
from google.protobuf.json_format import MessageToDict

from orchestrator.heartbeat_runtime import HeartbeatRuntimeManager


def _drain_queue(event_queue: EventQueue) -> list:
    out = []
    inner = getattr(event_queue, "_queue", None) or getattr(event_queue, "queue", None)
    if inner is None:
        return out
    try:
        while True:
            out.append(inner.get_nowait())
    except asyncio.QueueEmpty:
        return out


def _artifact_data(event) -> dict:
    artifact = getattr(event, "artifact", None)
    if artifact is None:
        return {}
    for part in artifact.parts:
        if part.WhichOneof("content") == "data":
            data = MessageToDict(part.data)
            return data if isinstance(data, dict) else {}
    return {}


@pytest.mark.asyncio
async def test_end_only_forwarded_once():
    queue = EventQueue()
    hb = HeartbeatRuntimeManager(
        conv_id="conv-1",
        task_id="task-1",
        event_queue=queue,
        interval_seconds=30,
        timeout_seconds=1800,
    )

    await hb.start_heartbeat("conv-1")
    first = await hb.stop_heartbeat("conv-1", mark_end=True)
    second = await hb.stop_heartbeat("conv-1", mark_end=True)

    assert first["forward_to_frontend"] is True
    assert second["forward_to_frontend"] is False


@pytest.mark.asyncio
async def test_notify_heartbeat_sets_seq_monotonic():
    queue = EventQueue()
    hb = HeartbeatRuntimeManager(
        conv_id="conv-2",
        task_id="task-2",
        event_queue=queue,
        interval_seconds=30,
        timeout_seconds=1800,
    )

    await hb.notify_heartbeat(
        request_id="conv-2",
        heartbeat_type="normal",
        status="processing",
        source="a2a_service",
    )
    await hb.notify_heartbeat(
        request_id="conv-2",
        heartbeat_type="normal",
        status="processing",
        source="a2a_service",
    )

    events = _drain_queue(queue)
    payloads = [_artifact_data(e) for e in events]
    seqs = [p.get("seq") for p in payloads if p.get("type") == "heartbeat"]
    assert seqs == [1, 2]


@pytest.mark.asyncio
async def test_attach_seq_fills_missing_seq():
    queue = EventQueue()
    hb = HeartbeatRuntimeManager(
        conv_id="conv-3",
        task_id="task-3",
        event_queue=queue,
    )

    raw = {
        "type": "heartbeat",
        "data": {
            "request_id": "conv-3",
            "heartbeat_type": "initial",
            "status": "processing",
        },
    }
    await hb.attach_seq(raw, request_id="conv-3")
    assert raw["data"]["seq"] == 1


@pytest.mark.asyncio
async def test_timeout_loop_emits_end_timeout_once():
    queue = EventQueue()
    hb = HeartbeatRuntimeManager(
        conv_id="conv-4",
        task_id="task-4",
        event_queue=queue,
        interval_seconds=1,
        timeout_seconds=1,
    )

    await hb.start_heartbeat("conv-4")
    await asyncio.sleep(1.2)

    events = _drain_queue(queue)
    payloads = [_artifact_data(e) for e in events]
    timeout_ends = []
    for payload in payloads:
        if payload.get("type") != "heartbeat":
            continue
        if payload.get("heartbeat_type") != "end":
            continue
        if payload.get("status") != "timeout":
            continue
        timeout_ends.append(payload)
    assert len(timeout_ends) <= 1
    await hb.cleanup()


@pytest.mark.asyncio
async def test_agent_end_wins_when_timeout_is_waiting_for_sequence():
    allocating = asyncio.Event()

    class DelayedRedis:
        async def incr(self, key):
            allocating.set()
            await asyncio.Event().wait()

    queue = EventQueue()
    hb = HeartbeatRuntimeManager(
        conv_id="conv-race", task_id="task-race", event_queue=queue,
        redis=DelayedRedis(), interval_seconds=1, timeout_seconds=2,
    )
    try:
        with patch("orchestrator.heartbeat_runtime.time") as clock:
            clock.monotonic.side_effect = [0.0, 10.0]
            await hb.start_heartbeat("conv-race")
            await asyncio.wait_for(allocating.wait(), timeout=5)
        result = await hb.stop_heartbeat("conv-race", mark_end=True)
        assert result["forward_to_frontend"] is True
        assert _drain_queue(queue) == []
        duplicate = await hb.stop_heartbeat("conv-race", mark_end=True)
        assert duplicate["forward_to_frontend"] is False
    finally:
        await hb.cleanup()


@pytest.mark.asyncio
async def test_completed_timeout_suppresses_later_agent_end():
    queue = EventQueue()
    hb = HeartbeatRuntimeManager(conv_id="conv-end", task_id="task-end", event_queue=queue)
    await hb.notify_heartbeat(
        request_id="conv-end", heartbeat_type="end", status="timeout", source="a2a_service",
    )
    result = await hb.stop_heartbeat("conv-end", mark_end=True)
    assert result["forward_to_frontend"] is False
    assert len(_drain_queue(queue)) == 1


@pytest.mark.asyncio
async def test_concurrent_end_notifications_recheck_after_sequence_allocation():
    both_allocating = asyncio.Event()

    class ConcurrentRedis:
        calls = 0

        async def incr(self, key):
            self.calls += 1
            seq = self.calls
            if seq == 2:
                both_allocating.set()
            await asyncio.wait_for(both_allocating.wait(), timeout=5)
            return seq

    queue = EventQueue()
    redis = ConcurrentRedis()
    hb = HeartbeatRuntimeManager(
        conv_id="conv-pair", task_id="task-pair", event_queue=queue, redis=redis,
    )

    async def notify():
        return await hb.notify_heartbeat(
            request_id="conv-pair", heartbeat_type="end", status="timeout", source="a2a_service",
        )

    results = await asyncio.gather(notify(), notify())
    assert sum(result["forward_to_frontend"] for result in results) == 1
    assert (await notify())["forward_to_frontend"] is False
    assert redis.calls == 2
    assert len(_drain_queue(queue)) == 1
