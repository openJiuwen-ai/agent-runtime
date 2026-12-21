"""存储层对**真库**的验证。默认跳过；设了 ``MULTI_HARNESS_TEST_DB_URL`` 才跑。

检查点和时间线落共享 Gateway DB 的那两个类，单元测试替身测不出方言问题——
``IN`` 列表的参数怎么绑、时间按哪个时区存、索引能不能建起来，只有真库说了算。

对着 MariaDB 11.8（集群同款）验证过一次的做法::

    docker run -d --name mh-mariadb-test -e MARIADB_ROOT_PASSWORD=mhtest \\
        -e MARIADB_DATABASE=mh_test -p 127.0.0.1:33306:3306 <mariadb 11.8 镜像>
    MULTI_HARNESS_TEST_DB_URL='mysql+aiomysql://root:mhtest@127.0.0.1:33306/mh_test' \\
        python -m pytest openjiuwen_runtime/multi_harness/tests/test_db_stores.py
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest

from ..contract.checkpoints import Checkpoint, CheckpointReason
from ..contract.errors import CheckpointConflict
from ..host.checkpoint_store import GatewayDbCheckpointSink
from ..host.journal import GatewayDbJournal, scope_key

_DB_URL = os.getenv("MULTI_HARNESS_TEST_DB_URL", "").strip()

pytestmark = pytest.mark.skipif(not _DB_URL, reason="需要 MULTI_HARNESS_TEST_DB_URL 指向一个测试库")


@pytest.fixture
async def engine():
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(_DB_URL, pool_pre_ping=True, pool_size=2, max_overflow=2)
    try:
        yield engine
    finally:
        await engine.dispose()


def _checkpoint(agent_id: str, session_id: str, *, checkpoint_id: str, sequence: int, data: dict) -> Checkpoint:
    return Checkpoint(
        provider="claudecode",
        agent_id=agent_id,
        host_session_id=session_id,
        checkpoint_id=checkpoint_id,
        sequence=sequence,
        data=data,
        provider_session_id=str(data.get("provider_session_id")),
    )


async def test_checkpoint_round_trip(engine: Any) -> None:
    agent = f"t-{uuid.uuid4().hex[:8]}"
    session = "web_abc123"
    sink = GatewayDbCheckpointSink(engine)

    first = _checkpoint(agent, session, checkpoint_id="cp-1", sequence=1, data={"provider_session_id": "s-1"})
    receipt = await sink.save(first, reason=CheckpointReason.SESSION_STARTED)

    assert receipt.checkpoint_id == "cp-1"
    loaded = await sink.load(provider="claudecode", agent_id=agent, host_session_id=session)
    assert loaded is not None
    assert loaded.data == {"provider_session_id": "s-1"}
    assert loaded.sequence == 1

    second = _checkpoint(agent, session, checkpoint_id="cp-2", sequence=2, data={"provider_session_id": "s-2"})
    await sink.save(second, reason=CheckpointReason.TURN_COMPLETED)
    loaded = await sink.load(provider="claudecode", agent_id=agent, host_session_id=session)
    assert loaded is not None and loaded.data == {"provider_session_id": "s-2"}

    # 同一个检查点重放：幂等，返回原回执。
    replay = await sink.save(second, reason=CheckpointReason.TURN_COMPLETED)
    assert replay.checkpoint_id == "cp-2" and replay.sequence == 2

    # 序号倒退：冲突。
    with pytest.raises(CheckpointConflict):
        await sink.save(
            _checkpoint(agent, session, checkpoint_id="cp-3", sequence=1, data={"x": 1}),
            reason=CheckpointReason.TURN_COMPLETED,
        )

    # 另一个大厨的检查点不互相覆盖。
    other = _checkpoint("other-provider", session, checkpoint_id="cp-o", sequence=1, data={"k": "v"})
    await sink.save(other, reason=CheckpointReason.SESSION_STARTED)
    mine = await sink.load(provider="claudecode", agent_id=agent, host_session_id=session)
    assert mine is not None and mine.data == {"provider_session_id": "s-2"}


async def test_table_creation_is_idempotent_across_instances(engine: Any) -> None:
    """每个副本启动时都会各自建一次表；重复执行不能报错。"""
    agent = f"t-{uuid.uuid4().hex[:8]}"
    await GatewayDbCheckpointSink(engine)._ensure_table()
    await GatewayDbCheckpointSink(engine)._ensure_table()
    await GatewayDbJournal(engine)._ensure_table()
    await GatewayDbJournal(engine)._ensure_table()


async def test_journal_round_trip(engine: Any) -> None:
    agent = f"t-{uuid.uuid4().hex[:8]}"
    # 会话标识故意带上斜杠和中文：作用域键必须是摘要，原样拼接会在字符集上出问题。
    odd = "web_a/b 中文"
    journal = GatewayDbJournal(engine)
    assert len(scope_key(agent, odd)) == 40

    await journal.append("s-old", {"role": "user", "content": "第一个问题", "timestamp": "2026-01-01T00:00:00+00:00"}, agent_id=agent)
    await journal.append("s-old", {"role": "assistant", "event_type": "chat.final", "content": "第一个回答", "timestamp": "x"}, agent_id=agent)
    await journal.append(odd, {"role": "user", "content": "第二个会话的问题", "timestamp": "x"}, agent_id=agent)
    await journal.append(odd, {"role": "assistant", "event_type": "chat.final", "content": "第二个会话的回答", "timestamp": "x"}, agent_id=agent)
    await journal.append(odd, {"role": "user", "content": "又问了一句", "timestamp": "x"}, agent_id=agent)

    records = await journal.read(odd, agent_id=agent)
    assert [r["content"] for r in records] == ["第二个会话的问题", "第二个会话的回答", "又问了一句"]
    assert [r["content"] for r in await journal.read(odd, agent_id=agent, limit=2)] == ["第二个会话的回答", "又问了一句"]
    assert await journal.read("never-seen", agent_id=agent) == []

    summary = await journal.summary(odd, agent_id=agent)
    assert summary is not None
    assert summary["title"] == "第二个会话的问题"
    assert summary["messages"] == 3
    assert summary["created_at"].endswith("+00:00")

    listed = await journal.sessions(agent_id=agent, limit=10)
    assert [s["session_id"] for s in listed] == [odd, "s-old"]
    assert [s["title"] for s in listed] == ["第二个会话的问题", "第一个问题"]
    assert [s["session_id"] for s in await journal.sessions(agent_id=agent, limit=1)] == [odd]
    assert [s["session_id"] for s in await journal.sessions(agent_id=agent, limit=1, offset=1)] == ["s-old"]
    assert await journal.count(agent_id=agent) == 2
    assert await journal.summary("never-seen", agent_id=agent) is None

    await journal.clear(odd, agent_id=agent)
    assert await journal.read(odd, agent_id=agent) == []
    assert await journal.count(agent_id=agent) == 1

    # 另一个智能体名下（另一个租户）看不到这些会话，连同一个会话 id 也读不到、删不掉。
    stranger = f"t-{uuid.uuid4().hex[:8]}"
    assert await journal.sessions(agent_id=stranger, limit=10) == []
    assert await journal.count(agent_id=stranger) == 0
    assert await journal.read("s-old", agent_id=stranger) == []
    assert await journal.summary("s-old", agent_id=stranger) is None
    await journal.clear("s-old", agent_id=stranger)
    assert len(await journal.read("s-old", agent_id=agent)) == 2


async def test_journal_timestamps_are_utc(engine: Any) -> None:
    """时间由应用按 UTC 填，存的是什么读出来就是什么——与数据库、会话的时区都无关。

    MySQL 的 TIMESTAMP 列存取时按会话时区换算：同一个应用、同样填 UTC 值，数据库时区
    一变，库里实际的瞬间就差几个小时。应用自己读回来时换算回去所以看不出来，直接
    查库的人看到的时间才是错的。列类型必须是 DATETIME。
    """
    from sqlalchemy.ext.asyncio import create_async_engine

    agent = f"t-{uuid.uuid4().hex[:8]}"
    journal = GatewayDbJournal(engine)
    await journal.append("s-tz", {"role": "user", "content": "x", "timestamp": "x"}, agent_id=agent)
    summary = await journal.summary("s-tz", agent_id=agent)
    assert summary is not None
    stored = datetime.fromisoformat(summary["created_at"])
    assert abs((datetime.now(timezone.utc) - stored).total_seconds()) < 120

    # 换一个把会话时区设成东八区的连接来读，应当读到同一个时间。
    shifted = create_async_engine(_DB_URL, pool_size=1, max_overflow=0)
    try:
        from sqlalchemy import event, text

        @event.listens_for(shifted.sync_engine, "connect")
        def _set_timezone(dbapi_connection: Any, _record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("SET time_zone = '+08:00'")
            cursor.close()

        async with shifted.connect() as conn:
            session_tz = (await conn.execute(text("SELECT @@session.time_zone"))).scalar()
        assert str(session_tz) == "+08:00"
        again = await GatewayDbJournal(shifted).summary("s-tz", agent_id=agent)
    finally:
        await shifted.dispose()
    assert again is not None
    assert again["created_at"] == summary["created_at"]
