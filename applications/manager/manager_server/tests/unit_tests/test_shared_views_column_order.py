# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest


class _Dialect:
    def __init__(self, name: str):
        self.name = name
        self.identifier_preparer = SimpleNamespace(quote=lambda value: value)


class _Connection:
    def __init__(self, name: str):
        self.dialect = _Dialect(name)
        self.statements: list[str] = []

    async def execute(self, statement):
        self.statements.append(str(statement))


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["postgresql", "mysql", "mariadb", "sqlite"])
async def test_agent_resource_view_appends_new_column_at_end(dialect: str) -> None:
    from manager_server.core.user_console.shared_views import create_views

    connection = _Connection(dialect)
    await create_views(connection)
    sql = connection.statements[-1]

    assert "AS upload_local_skill" in sql
    assert "AS allow_custom_connector" in sql
    assert "AS allow_skill_publish" in sql
    assert "AS upload_local_expert" in sql
    assert sql.index("AS upload_local_skill") < sql.index("AS allow_custom_connector")
    assert sql.index("AS allow_custom_connector") < sql.index("AS allow_skill_publish")
    assert sql.index("AS allow_skill_publish") < sql.index("AS upload_local_expert")
    select_list = sql.split(" FROM ", 1)[0]
    assert select_list.rstrip().endswith("AS upload_local_expert")


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["postgresql", "mysql", "mariadb"])
async def test_server_dialects_use_create_or_replace(dialect: str) -> None:
    from manager_server.core.user_console.shared_views import create_views

    connection = _Connection(dialect)
    await create_views(connection)

    assert len(connection.statements) == 5
    assert all("CREATE OR REPLACE" in s for s in connection.statements)
    assert not any("DROP VIEW" in s for s in connection.statements)
    if dialect in {"mysql", "mariadb"}:
        assert all("SQL SECURITY DEFINER" in s for s in connection.statements)
    else:
        assert not any("SECURITY DEFINER" in s for s in connection.statements)


@pytest.mark.asyncio
async def test_sqlite_drops_then_creates_without_server_security() -> None:
    from manager_server.core.user_console.shared_views import create_views

    connection = _Connection("sqlite")
    await create_views(connection)

    assert len(connection.statements) == 10
    drops = [s for s in connection.statements if s.startswith("DROP VIEW IF EXISTS")]
    creates = [s for s in connection.statements if s.startswith("CREATE VIEW ")]
    assert len(drops) == 5 and len(creates) == 5
    assert not any("OR REPLACE" in s or "SECURITY DEFINER" in s
                   for s in connection.statements)
    # Every DROP immediately precedes its CREATE for the same view.
    for drop, create in zip(drops, creates):
        view_name = drop.split()[-1]
        assert view_name in create


@pytest.mark.asyncio
async def test_unknown_dialect_is_rejected() -> None:
    from manager_server.core.user_console.shared_views import create_views

    connection = _Connection("oracle")
    with pytest.raises(ValueError):
        await create_views(connection)


@asynccontextmanager
async def _begin(connection: "_Connection"):
    yield connection


def _handler_for(dialect: str) -> tuple["_Connection", SimpleNamespace]:
    connection = _Connection(dialect)
    engine = SimpleNamespace(
        dialect=connection.dialect,
        url=SimpleNamespace(database="test_db"),
        begin=lambda: _begin(connection),
    )
    handler = SimpleNamespace(get_engine=lambda: engine, schema=None, user=None)
    return connection, handler


@pytest.mark.asyncio
async def test_sqlite_startup_publishes_views_with_account_env(monkeypatch) -> None:
    from manager_server.core.user_console.shared_views import initialize_user_access

    monkeypatch.setenv("WEB_SERVER_DB_USER", "user_web_reader")
    monkeypatch.setenv("WEB_SERVER_DB_PASSWORD", "user_web_reader")
    connection, handler = _handler_for("sqlite")

    await initialize_user_access(handler)

    drops = [s for s in connection.statements if s.startswith("DROP VIEW IF EXISTS")]
    creates = [s for s in connection.statements if s.startswith("CREATE VIEW ")]
    assert len(drops) == 5 and len(creates) == 5
    # SQLite takes the shared startup path but has no lock or account SQL.
    assert not any(
        "GET_LOCK" in s or "CREATE USER" in s.upper() or "GRANT SELECT" in s.upper()
        for s in connection.statements
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["postgresql", "mysql", "mariadb"])
async def test_server_dialects_without_account_stay_untouched(monkeypatch, dialect) -> None:
    from manager_server.core.user_console.shared_views import initialize_user_access

    monkeypatch.delenv("WEB_SERVER_DB_USER", raising=False)
    connection, handler = _handler_for(dialect)

    await initialize_user_access(handler)

    assert connection.statements == []
