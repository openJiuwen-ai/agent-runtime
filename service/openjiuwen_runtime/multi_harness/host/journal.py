"""会话时间线：历史回放的数据来源。

为什么放在框架里：对话在宿主看来就是"按时间顺序给用户看过的一串内容"。把这一串
内容记下来、之后原样再放一遍，与具体是哪家 harness 无关——各家产出的都是同一套
协议事件，接入层把它们翻成前端认的样子之后才存进来。

本模块只负责**按会话有序地存和取**，不规定记录长什么样。唯一的约定是：用户说的话
标 ``role="user"``、正文放在 ``content``，会话列表靠它取标题。

时间线按"智能体加会话 id"分开存，每个方法都带 ``agent_id``，列表也只列这一个智能体
名下的。宿主要按租户隔离时，给每个租户一个不同的 ``agent_id`` 就行（见
:mod:`..app.tenancy`）。

和检查点一样落共享 Gateway DB，理由相同：会话状态不该散在两处。没配库时退化成
进程内存储，刷新页面后历史就没了，所以 :attr:`GatewayDbJournal.durable` 如实报告。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol

__all__ = [
    "Journal",
    "InMemoryJournal",
    "GatewayDbJournal",
    "build_journal",
    "scope_key",
    "to_iso",
]

_TABLE = "multi_harness_timeline"

#: 会话标题取用户第一句话的前多少个字符。
_TITLE_CHARS = 40


def scope_key(agent_id: str, session_id: str) -> str:
    """会话在存储里的作用域键。

    用摘要而不是把标识原样拼进去：标识的字符集由宿主定，原样拼接可能撞上列的字符集
    或索引长度限制；定长的十六进制串没有这些问题。
    """
    return hashlib.sha1(f"{agent_id}\x00{session_id}".encode("utf-8")).hexdigest()


def to_iso(value: Any) -> str:
    """时间戳或数据库时间对象 → ISO 8601（UTC）。"""
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)


def _summary(
    session_id: str, created_at: str, updated_at: str, messages: int, title: str
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "created_at": created_at,
        "updated_at": updated_at,
        "title": title,
        "messages": messages,
    }


def _title_of(records: list[dict[str, Any]]) -> str:
    for record in records:
        if record.get("role") == "user" and isinstance(record.get("content"), str):
            return str(record["content"]).strip()[:_TITLE_CHARS]
    return ""


class Journal(Protocol):
    """会话时间线的存储接口。"""

    #: 重启之后记录还在不在。
    durable: bool

    async def append(self, session_id: str, record: Mapping[str, Any], *, agent_id: str) -> None:
        """追加一条记录。"""
        ...

    async def read(
        self, session_id: str, *, agent_id: str, limit: int = 200
    ) -> list[dict[str, Any]]:
        """读一个会话最近的若干条记录，按时间先后排列。"""
        ...

    async def summary(self, session_id: str, *, agent_id: str) -> dict[str, Any] | None:
        """一个会话的摘要：起止时间、标题、条数。从没记录过返回 ``None``。"""
        ...

    async def sessions(
        self, *, agent_id: str, limit: int = 20, offset: int = 0
    ) -> list[dict[str, Any]]:
        """列会话，最近有更新的在前。每项的形状同 :meth:`summary`。"""
        ...

    async def count(self, *, agent_id: str) -> int:
        """有记录的会话总数。"""
        ...

    async def clear(self, session_id: str, *, agent_id: str) -> None:
        """删掉一个会话的全部记录。"""
        ...

    async def close(self) -> None:
        """释放连接。"""
        ...


class InMemoryJournal:
    """进程内时间线。单副本开发够用；重启即失，所以 :attr:`durable` 为假。"""

    durable = False

    def __init__(self, *, max_records: int = 50_000) -> None:
        self._max_records = max_records
        self._sessions: dict[tuple[str, str], list[tuple[float, dict[str, Any]]]] = {}
        self._count = 0
        self._lock = asyncio.Lock()

    async def append(self, session_id: str, record: Mapping[str, Any], *, agent_id: str) -> None:
        async with self._lock:
            rows = self._sessions.get((agent_id, session_id))
            if rows is None:
                rows = []
                self._sessions[(agent_id, session_id)] = rows
            rows.append((time.time(), dict(record)))
            self._count += 1
            self._evict()

    async def read(
        self, session_id: str, *, agent_id: str, limit: int = 200
    ) -> list[dict[str, Any]]:
        rows = self._sessions.get((agent_id, session_id)) or []
        return [dict(record) for _, record in rows[-limit:]]

    async def summary(self, session_id: str, *, agent_id: str) -> dict[str, Any] | None:
        rows = self._sessions.get((agent_id, session_id)) or []
        if not rows:
            return None
        return _summary(
            session_id,
            to_iso(rows[0][0]),
            to_iso(rows[-1][0]),
            len(rows),
            _title_of([record for _, record in rows]),
        )

    async def sessions(
        self, *, agent_id: str, limit: int = 20, offset: int = 0
    ) -> list[dict[str, Any]]:
        summaries = [
            summary
            for owner, session_id in reversed(list(self._sessions))
            if owner == agent_id
            and (summary := await self.summary(session_id, agent_id=agent_id)) is not None
        ]
        return summaries[offset:offset + limit]

    async def count(self, *, agent_id: str) -> int:
        return sum(
            1 for (owner, _), rows in self._sessions.items() if owner == agent_id and rows
        )

    async def clear(self, session_id: str, *, agent_id: str) -> None:
        async with self._lock:
            rows = self._sessions.pop((agent_id, session_id), None)
            if rows:
                self._count -= len(rows)

    async def close(self) -> None:
        return

    def _evict(self) -> None:
        """总量封顶。整会话地淘汰最早写入的那个——按条淘汰会把一个会话的历史拦腰截断。"""
        for key in list(self._sessions):
            if self._count <= self._max_records:
                return
            self._count -= len(self._sessions.pop(key))


class GatewayDbJournal:
    """落共享 Gateway DB 的时间线。"""

    durable = True

    def __init__(self, engine: Any) -> None:
        self._engine = engine
        self._lock = asyncio.Lock()
        self._ready = False

    async def _ensure_table(self) -> None:
        if self._ready:
            return
        from sqlalchemy import text

        statements = _ddl(self._engine.dialect.name)
        async with self._engine.begin() as conn:
            for statement in statements:
                await conn.execute(text(statement))
        self._ready = True

    async def append(self, session_id: str, record: Mapping[str, Any], *, agent_id: str) -> None:
        from sqlalchemy import text

        await self._ensure_table()
        async with self._lock:
            async with self._engine.begin() as conn:
                await conn.execute(
                    text(
                        f"INSERT INTO {_TABLE} "
                        f"(scope_key, agent_id, session_id, role, payload, created_at) "
                        f"VALUES (:scope, :agent, :session, :role, :payload, :created_at)"
                    ),
                    {
                        "scope": scope_key(agent_id, session_id),
                        "agent": agent_id,
                        "session": session_id,
                        "role": str(record.get("role") or ""),
                        "payload": json.dumps(dict(record), ensure_ascii=False),
                        # 自己填 UTC 时间而不靠库的默认值：默认值取的是数据库所在时区的
                        # 本地时间，读出来按 UTC 解释会差出几个小时的"会话更新于"。
                        "created_at": datetime.now(timezone.utc).replace(tzinfo=None),
                    },
                )

    async def read(
        self, session_id: str, *, agent_id: str, limit: int = 200
    ) -> list[dict[str, Any]]:
        from sqlalchemy import text

        await self._ensure_table()
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        f"SELECT payload FROM {_TABLE} WHERE scope_key = :scope "
                        f"ORDER BY seq_id DESC LIMIT :limit"
                    ),
                    {"scope": scope_key(agent_id, session_id), "limit": limit},
                )
            ).fetchall()
        # 取的是"最近 N 条"，库按倒序给的，这里翻回时间先后。
        return [json.loads(row[0]) for row in reversed(rows)]

    async def sessions(
        self, *, agent_id: str, limit: int = 20, offset: int = 0
    ) -> list[dict[str, Any]]:
        from sqlalchemy import text

        await self._ensure_table()
        params = {"agent": agent_id, "limit": limit, "offset": offset}
        async with self._engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        f"SELECT session_id, MIN(created_at), MAX(created_at), COUNT(*) "
                        f"FROM {_TABLE} WHERE agent_id = :agent "
                        f"GROUP BY session_id ORDER BY MAX(created_at) DESC "
                        f"LIMIT :limit OFFSET :offset"
                    ),
                    params,
                )
            ).fetchall()
            titles = await self._titles(conn, agent_id, [str(row[0]) for row in rows])

        return [
            _summary(
                str(row[0]), to_iso(row[1]), to_iso(row[2]), int(row[3]), titles.get(str(row[0]), "")
            )
            for row in rows
        ]

    async def summary(self, session_id: str, *, agent_id: str) -> dict[str, Any] | None:
        from sqlalchemy import text

        await self._ensure_table()
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        f"SELECT MIN(created_at), MAX(created_at), COUNT(*) FROM {_TABLE} "
                        f"WHERE scope_key = :scope"
                    ),
                    {"scope": scope_key(agent_id, session_id)},
                )
            ).fetchone()
            if row is None or not row[2]:
                return None
            titles = await self._titles(conn, agent_id, [session_id])
        return _summary(session_id, to_iso(row[0]), to_iso(row[1]), int(row[2]), titles.get(session_id, ""))

    async def count(self, *, agent_id: str) -> int:
        from sqlalchemy import text

        await self._ensure_table()
        async with self._engine.connect() as conn:
            row = (
                await conn.execute(
                    text(f"SELECT COUNT(DISTINCT session_id) FROM {_TABLE} WHERE agent_id = :agent"),
                    {"agent": agent_id},
                )
            ).fetchone()
        return int(row[0]) if row else 0

    async def _titles(self, conn: Any, agent_id: str, session_ids: list[str]) -> dict[str, str]:
        """取每个会话的第一句用户话。分两步查，避免用字符串聚合函数拼 JSON。"""
        from sqlalchemy import bindparam, text

        if not session_ids:
            return {}
        # ``IN :参数`` 要声明成"展开型"参数，驱动才会把列表展成占位符。
        firsts = (
            await conn.execute(
                text(
                    f"SELECT session_id, MIN(seq_id) FROM {_TABLE} "
                    f"WHERE agent_id = :agent AND role = 'user' "
                    f"AND session_id IN :ids GROUP BY session_id"
                ).bindparams(bindparam("ids", expanding=True)),
                {"agent": agent_id, "ids": session_ids},
            )
        ).fetchall()
        by_seq = {int(seq): str(session_id) for session_id, seq in firsts}
        if not by_seq:
            return {}
        payloads = (
            await conn.execute(
                text(f"SELECT seq_id, payload FROM {_TABLE} WHERE seq_id IN :seqs").bindparams(
                    bindparam("seqs", expanding=True)
                ),
                {"seqs": list(by_seq)},
            )
        ).fetchall()
        titles: dict[str, str] = {}
        for seq_id, payload in payloads:
            try:
                titles[by_seq[int(seq_id)]] = _title_of([json.loads(payload)])
            except (ValueError, TypeError):
                continue
        return titles

    async def clear(self, session_id: str, *, agent_id: str) -> None:
        from sqlalchemy import text

        await self._ensure_table()
        async with self._engine.begin() as conn:
            await conn.execute(
                text(f"DELETE FROM {_TABLE} WHERE scope_key = :scope"),
                {"scope": scope_key(agent_id, session_id)},
            )

    async def close(self) -> None:
        await self._engine.dispose()


def build_journal(engine: Any) -> Journal:
    """有共享库的连接池就落库，否则用进程内的（重启即失）。

    Args:
        engine: :func:`~.checkpoint_store.build_gateway_engine` 的结果；``None`` 表示
            没有共享库。
    """
    if engine is None:
        return InMemoryJournal()
    return GatewayDbJournal(engine)


def _ddl(dialect: str) -> list[str]:
    """建表语句。只区分两大方言，够用即可。

    索引放在哪随方言走：MySQL 一族内联在建表语句里最稳妥（老版本没有
    ``CREATE INDEX IF NOT EXISTS``），PostgreSQL 只能单独建。
    """
    is_postgres = dialect in ("postgresql",)
    id_column = "BIGSERIAL" if is_postgres else "BIGINT AUTO_INCREMENT"
    payload_type = "TEXT" if is_postgres else "LONGTEXT"
    # MySQL 一族用 DATETIME 而不是 TIMESTAMP：后者存取时都按**会话时区**换算，应用填的
    # UTC 值会被当成数据库本地时间，库里实际的瞬间就错了（应用自己读回来时换算回去，
    # 所以从应用侧看不出来；直接查库的人才看到错的时间）。
    stamp_type = "TIMESTAMP(6)" if is_postgres else "DATETIME(6)"
    index_name = f"idx_{_TABLE}_scope"
    inline_index = "" if is_postgres else f",\n            KEY {index_name} (scope_key, seq_id)"
    create = f"""
        CREATE TABLE IF NOT EXISTS {_TABLE} (
            seq_id      {id_column} NOT NULL,
            scope_key   VARCHAR(64)   NOT NULL,
            agent_id    VARCHAR(256)  NOT NULL,
            session_id  VARCHAR(256)  NOT NULL,
            role        VARCHAR(32)   NOT NULL,
            payload     {payload_type} NOT NULL,
            created_at  {stamp_type}  NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (seq_id){inline_index}
        )
    """
    if is_postgres:
        return [create, f"CREATE INDEX IF NOT EXISTS {index_name} ON {_TABLE} (scope_key, seq_id)"]
    return [create]
