# coding: utf-8
"""PeriodicRefresher：到点 / 幂等 / 按模板刷新 / 跨零点 / 忙重试。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from agent_runtime.errors import ConfigSyncBusy
from agent_runtime.session_manager.periodic_refresh import PeriodicRefresher
from agent_runtime.session_manager.state import SessionState, SMKeys


@dataclass
class _FakeTemplate:
    template_id: str
    periodic_refresh_enabled: bool = False
    periodic_refresh_times: list[str] = field(default_factory=list)
    periodic_refresh_timezone: str = "UTC"


@dataclass
class _FakeSnapshot:
    templates: dict[str, _FakeTemplate]


class _StubStore:
    def __init__(self, templates: list[_FakeTemplate], exc: Exception | None = None) -> None:
        self.templates = {t.template_id: t for t in templates}
        self.calls: list[str] = []
        self.exc = exc

    async def routing_snapshot_view(self) -> _FakeSnapshot:
        return _FakeSnapshot(templates=self.templates)

    async def config_refresh_template(self, template_id: str) -> dict[str, Any]:
        self.calls.append(template_id)
        if self.exc is not None:
            raise self.exc
        return {"ok": True, "scopes_refreshed": 1, "pods_sunset": 1, "template_id": template_id}


@pytest.fixture
async def sm_state():
    from fakeredis.aioredis import FakeRedis

    redis = FakeRedis()
    yield SessionState(redis, SMKeys("test_sm"))
    await redis.aclose()


def _make(
    sm_state: SessionState,
    store: _StubStore,
    *,
    now: datetime,
) -> PeriodicRefresher:
    def now_fn(tz):
        if tz is None:
            return now.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            return now.replace(tzinfo=tz)
        return now.astimezone(tz)

    return PeriodicRefresher(store, sm_state, now_fn=now_fn)


async def test_disabled_template_no_call(sm_state):
    store = _StubStore([
        _FakeTemplate("a", periodic_refresh_enabled=False, periodic_refresh_times=["00:00"]),
    ])
    r = _make(store=store, sm_state=sm_state, now=datetime(2026, 12, 2, 0, 0, 30))
    await r.refresh_once()
    assert store.calls == []


async def test_fires_only_matching_template(sm_state):
    store = _StubStore([
        _FakeTemplate(
            "keep", periodic_refresh_enabled=False, periodic_refresh_times=["00:00"]),
        _FakeTemplate(
            "roll", periodic_refresh_enabled=True, periodic_refresh_times=["00:00"],
            periodic_refresh_timezone="UTC"),
    ])
    r = _make(store=store, sm_state=sm_state, now=datetime(2026, 12, 2, 0, 0, 30))
    await r.refresh_once()
    assert store.calls == ["roll"]
    await r.refresh_once()
    assert store.calls == ["roll"]  # 同日幂等


async def test_not_yet_due(sm_state):
    store = _StubStore([
        _FakeTemplate(
            "t", periodic_refresh_enabled=True, periodic_refresh_times=["23:59"],
            periodic_refresh_timezone="UTC"),
    ])
    r = _make(store=store, sm_state=sm_state, now=datetime(2026, 12, 2, 23, 58, 30))
    await r.refresh_once()
    assert store.calls == []


async def test_busy_retries_without_marker(sm_state):
    store = _StubStore(
        [_FakeTemplate(
            "t", periodic_refresh_enabled=True, periodic_refresh_times=["01:00"],
            periodic_refresh_timezone="UTC")],
        exc=ConfigSyncBusy("draining"),
    )
    r = _make(store=store, sm_state=sm_state, now=datetime(2026, 12, 2, 1, 0, 10))
    await r.refresh_once()
    assert store.calls == ["t"]
    store.exc = None
    await r.refresh_once()
    assert store.calls == ["t", "t"]


async def test_cross_midnight_window(sm_state):
    store = _StubStore(
        [_FakeTemplate(
            "t", periodic_refresh_enabled=True, periodic_refresh_times=["23:45"],
            periodic_refresh_timezone="UTC")],
        exc=ConfigSyncBusy("busy"),
    )
    night = _make(store=store, sm_state=sm_state, now=datetime(2026, 12, 1, 23, 45, 10))
    await night.refresh_once()
    store.exc = None
    after = _make(store=store, sm_state=sm_state, now=datetime(2026, 12, 2, 0, 10, 0))
    await after.refresh_once()
    assert store.calls == ["t", "t"]
