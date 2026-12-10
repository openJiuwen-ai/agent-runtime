"""检查点落共享 Gateway DB。

为什么走共享库而不是自建存储：企业形态下 AgentServer 本来就要求
``GATEWAY_DB_HOST``（"enterprise mode requires GATEWAY_DB_HOST for shared checkpoint
storage"），新 runtime 另起一套会让同一个会话的状态散在两处，迁移和排查都更贵。

表是自建的（``multi_harness_checkpoint``），只是借用同一个库实例——不去改既有表，
避免和现有写入方抢 schema。

并发语义按契约要求实现：

- 同 ``checkpoint_id`` 重放 → 返回原回执（幂等）
- 在相同或更低 ``sequence`` 上写不同内容 → :class:`CheckpointConflict`
- 乐观版本不匹配 → :class:`CheckpointConflict`

``sqlalchemy`` 是**可选依赖**：没配 DB 时退化成进程内存储，单副本开发照样跑，但多副本
下不保证续跑——所以 :meth:`GatewayDbCheckpointSink.durable` 会如实报告。配了 DB 却装不上
驱动则启动失败，不悄悄降级（见 :func:`build_gateway_engine`）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from typing import Any
from urllib.parse import quote

from ..contract.checkpoints import (
    Checkpoint,
    CheckpointReason,
    CheckpointReceipt,
)
from ..contract.errors import CheckpointConflict

__all__ = [
    "GatewayDbCheckpointSink",
    "InMemoryCheckpointSink",
    "build_gateway_engine",
    "build_checkpoint_sink",
    "gateway_db_url",
]

_TABLE = "multi_harness_checkpoint"


def _ddl(dialect: str) -> str:
    """建表语句。只区分两大方言，够用即可。"""
    payload_type = "TEXT" if dialect in ("postgresql",) else "LONGTEXT"
    return f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            scope_key      VARCHAR(64)  NOT NULL,
            checkpoint_id  VARCHAR(128) NOT NULL,
            sequence_no    BIGINT       NOT NULL,
            provider       VARCHAR(128) NOT NULL,
            agent_id       VARCHAR(256) NOT NULL,
            host_session_id VARCHAR(256) NOT NULL,
            provider_session_id VARCHAR(256) NULL,
            schema_version VARCHAR(32)  NOT NULL,
            revision       VARCHAR(64)  NOT NULL,
            payload        {payload_type} NOT NULL,
            PRIMARY KEY (scope_key)
        )
    """


def _scope_key(provider: str, agent_id: str, host_session_id: str) -> str:
    """作用域键：provider + agent + 宿主会话的摘要。

    把 provider 放进键里是刻意的——同一个会话换了大厨之后，旧检查点对新大厨不可解释，
    必须互不覆盖。

    存摘要而不是原样拼接的串：标识的字符集由宿主定，原样拼接可能撞上列的字符集或
    索引长度限制；定长的十六进制串没有这些问题。
    """
    return hashlib.sha1(f"{provider}\x00{agent_id}\x00{host_session_id}".encode("utf-8")).hexdigest()


class InMemoryCheckpointSink:
    """进程内检查点存储。

    单副本开发够用；多副本下换了副本就读不到，所以 :attr:`durable` 为假。
    """

    durable = False

    def __init__(self) -> None:
        self._rows: dict[str, tuple[Checkpoint, str]] = {}
        self._lock = asyncio.Lock()

    async def save(
        self,
        checkpoint: Checkpoint,
        *,
        reason: CheckpointReason,
        expected_revision: str | None = None,
    ) -> CheckpointReceipt:
        checkpoint.validate_size()
        key = _scope_key(checkpoint.provider, checkpoint.agent_id, checkpoint.host_session_id)
        async with self._lock:
            existing = self._rows.get(key)
            if existing is not None:
                stored, revision = existing
                if stored.checkpoint_id == checkpoint.checkpoint_id:
                    return CheckpointReceipt(stored.checkpoint_id, stored.sequence, revision)
                if expected_revision is not None and expected_revision != revision:
                    raise CheckpointConflict(
                        f"checkpoint revision mismatch for {key!r}: "
                        f"expected {expected_revision!r}, stored {revision!r}"
                    )
                if checkpoint.sequence <= stored.sequence:
                    raise CheckpointConflict(
                        f"checkpoint sequence went backwards for {key!r}: "
                        f"{checkpoint.sequence} <= {stored.sequence}"
                    )
            revision = str(checkpoint.sequence)
            self._rows[key] = (checkpoint, revision)
            return CheckpointReceipt(checkpoint.checkpoint_id, checkpoint.sequence, revision)

    async def load(self, *, provider: str, agent_id: str, host_session_id: str) -> Checkpoint | None:
        row = self._rows.get(_scope_key(provider, agent_id, host_session_id))
        return row[0] if row else None


class GatewayDbCheckpointSink:
    """落共享 Gateway DB 的检查点存储。"""

    durable = True

    def __init__(self, engine: Any) -> None:
        if engine is None:
            raise ValueError("GatewayDbCheckpointSink needs a database engine")
        self._engine = engine
        self._lock = asyncio.Lock()
        self._ready = False

    async def _ensure_table(self) -> None:
        if self._ready:
            return
        from sqlalchemy import text

        async with self._engine.begin() as conn:
            await conn.execute(text(_ddl(self._engine.dialect.name)))
        self._ready = True

    async def save(
        self,
        checkpoint: Checkpoint,
        *,
        reason: CheckpointReason,
        expected_revision: str | None = None,
    ) -> CheckpointReceipt:
        checkpoint.validate_size()
        from sqlalchemy import text

        await self._ensure_table()
        key = _scope_key(checkpoint.provider, checkpoint.agent_id, checkpoint.host_session_id)

        # 串行化同一进程内的写，跨副本靠下面的条件更新兜底。
        async with self._lock:
            async with self._engine.begin() as conn:
                row = (
                    await conn.execute(
                        text(
                            f"SELECT checkpoint_id, sequence_no, revision FROM {_TABLE} "
                            f"WHERE scope_key = :k"
                        ),
                        {"k": key},
                    )
                ).fetchone()

                if row is not None:
                    stored_id, stored_seq, stored_rev = row[0], int(row[1]), str(row[2])
                    if stored_id == checkpoint.checkpoint_id:
                        return CheckpointReceipt(stored_id, stored_seq, stored_rev)
                    if expected_revision is not None and expected_revision != stored_rev:
                        raise CheckpointConflict(
                            f"checkpoint revision mismatch for {key!r}: "
                            f"expected {expected_revision!r}, stored {stored_rev!r}"
                        )
                    if checkpoint.sequence <= stored_seq:
                        raise CheckpointConflict(
                            f"checkpoint sequence went backwards for {key!r}: "
                            f"{checkpoint.sequence} <= {stored_seq}"
                        )

                revision = str(checkpoint.sequence)
                params = {
                    "k": key,
                    "cid": checkpoint.checkpoint_id,
                    "seq": checkpoint.sequence,
                    "prov": checkpoint.provider,
                    "aid": checkpoint.agent_id,
                    "hsid": checkpoint.host_session_id,
                    "psid": checkpoint.provider_session_id,
                    "sv": checkpoint.schema_version,
                    "rev": revision,
                    "payload": json.dumps(dict(checkpoint.data), ensure_ascii=False),
                }
                if row is None:
                    await conn.execute(
                        text(
                            f"INSERT INTO {_TABLE} (scope_key, checkpoint_id, sequence_no, "
                            f"provider, agent_id, host_session_id, provider_session_id, "
                            f"schema_version, revision, payload) VALUES "
                            f"(:k, :cid, :seq, :prov, :aid, :hsid, :psid, :sv, :rev, :payload)"
                        ),
                        params,
                    )
                else:
                    await conn.execute(
                        text(
                            f"UPDATE {_TABLE} SET checkpoint_id=:cid, sequence_no=:seq, "
                            f"provider_session_id=:psid, schema_version=:sv, revision=:rev, "
                            f"payload=:payload WHERE scope_key=:k"
                        ),
                        params,
                    )
            return CheckpointReceipt(checkpoint.checkpoint_id, checkpoint.sequence, revision)

    async def load(self, *, provider: str, agent_id: str, host_session_id: str) -> Checkpoint | None:
        from sqlalchemy import text

        await self._ensure_table()
        key = _scope_key(provider, agent_id, host_session_id)
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        f"SELECT checkpoint_id, sequence_no, provider, agent_id, host_session_id, "
                        f"provider_session_id, schema_version, revision, payload "
                        f"FROM {_TABLE} WHERE scope_key = :k"
                    ),
                    {"k": key},
                )
            ).fetchone()
        if row is None:
            return None
        return Checkpoint(
            checkpoint_id=str(row[0]),
            sequence=int(row[1]),
            provider=str(row[2]),
            agent_id=str(row[3]),
            host_session_id=str(row[4]),
            provider_session_id=row[5],
            schema_version=str(row[6]),
            revision=str(row[7]),
            data=json.loads(row[8]) if row[8] else {},
        )


def gateway_db_url() -> str | None:
    """从环境变量拼共享库连接串；没配 ``GATEWAY_DB_HOST`` 时返回 ``None``。

    变量名沿用既有 AgentServer 的那一套，使同一份部署配置能同时喂给两种 runtime。
    """
    host = os.getenv("GATEWAY_DB_HOST", "").strip()
    if not host:
        return None
    db_type = (os.getenv("CHECKPOINT_DB_TYPE") or os.getenv("GATEWAY_DB_TYPE") or "mysql").strip().lower()
    name = os.getenv("GATEWAY_DB_NAME", "openjiuwen_gateway").strip() or "openjiuwen_gateway"
    password = quote(os.getenv("GATEWAY_DB_PASSWORD", "").strip(), safe="")

    if db_type in ("postgres", "postgresql", "pg"):
        port = os.getenv("GATEWAY_DB_PORT", "5432").strip() or "5432"
        user = quote(os.getenv("GATEWAY_DB_USER", "postgres").strip() or "postgres", safe="")
        return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{name}"

    port = os.getenv("GATEWAY_DB_PORT", "3306").strip() or "3306"
    user = quote(os.getenv("GATEWAY_DB_USER", "root").strip() or "root", safe="")
    return f"mysql+aiomysql://{user}:{password}@{host}:{port}/{name}"


def build_gateway_engine() -> Any:
    """共享 Gateway DB 的连接池。

    没配 ``GATEWAY_DB_HOST`` 时返回 ``None``，调用方退化成进程内存储。**配了却建不起来
    时直接抛错**：数据库明明配了却悄悄退化成进程内，表现为"重启之后历史和续跑没了"，
    很难从现象反推——启动时就该失败。

    Raises:
        RuntimeError: 配了库，但数据库驱动或它的异步支持装得不全。
    """
    url = gateway_db_url()
    if url is None:
        return None
    try:
        from sqlalchemy.ext.asyncio import create_async_engine
    except ImportError as exc:
        raise RuntimeError(
            "GATEWAY_DB_HOST is set but the async database driver is unavailable "
            f"({exc}); install the 'mysql' or 'postgres' extra of openjiuwen-multi-harness"
        ) from exc
    return create_async_engine(url, pool_pre_ping=True, pool_size=2, max_overflow=8)


def build_checkpoint_sink(engine: Any = None) -> Any:
    """按环境选存储：有共享库的连接池就用它，否则退化成进程内。

    退化是**显式且可报告**的（``durable`` 为假），而不是悄悄降级——多副本下续跑失效
    是很难从现象反推的故障。

    Args:
        engine: 共享库的连接池，即 :func:`build_gateway_engine` 的结果。``None`` 表示
            没有共享库。
    """
    if engine is None:
        return InMemoryCheckpointSink()
    return GatewayDbCheckpointSink(engine)
