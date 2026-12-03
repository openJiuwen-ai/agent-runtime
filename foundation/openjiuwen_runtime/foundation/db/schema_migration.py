# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""幂等 schema 迁移辅助（rename / drop column）。

``init_table`` 会补齐 TableDefinition 中缺失的可空列，但不会改名或删列；
本模块补齐这两类操作，供各服务 ``table_init`` 在 ``init_table`` 前后调用。
"""

from __future__ import annotations

from typing import Iterable

from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.sqlalchemy_handler import SQLAlchemyHandler
from openjiuwen_runtime.foundation.log import get_logger

_log = get_logger(__name__)


def _quote(handler: SQLAlchemyHandler, identifier: str) -> str:
    return handler.quote_identifier(identifier)


async def rename_column_if_exists(
    handler: DBHandler,
    table_name: str,
    old_name: str,
    new_name: str,
) -> None:
    """若表存在且仍有 ``old_name``、尚无 ``new_name``，则重命名列（幂等）。"""
    if not isinstance(handler, SQLAlchemyHandler):
        return

    def migrate(sync_connection) -> None:
        inspector = inspect(sync_connection)
        if not inspector.has_table(table_name):
            return
        cols = {item["name"] for item in inspector.get_columns(table_name)}
        if new_name in cols:
            return
        if old_name not in cols:
            return
        dialect = sync_connection.engine.dialect.name
        q_table = _quote(handler, table_name)
        q_old = _quote(handler, old_name)
        q_new = _quote(handler, new_name)
        if dialect == "mysql":
            # MySQL/MariaDB：CHANGE 需带类型；用现有列类型拼 DDL。
            col_meta = next(
                c for c in inspector.get_columns(table_name) if c["name"] == old_name
            )
            type_sql = col_meta["type"].compile(dialect=sync_connection.engine.dialect)
            nullable = "" if col_meta.get("nullable", True) else " NOT NULL"
            ddl = (
                f"ALTER TABLE {q_table} CHANGE COLUMN {q_old} {q_new} {type_sql}{nullable}"
            )
        else:
            # PostgreSQL / SQLite 3.25+
            ddl = f"ALTER TABLE {q_table} RENAME COLUMN {q_old} TO {q_new}"
        sync_connection.execute(text(ddl))
        _log.warning(
            "Renamed column %s.%s -> %s", table_name, old_name, new_name
        )

    try:
        async with handler.get_engine().begin() as conn:
            await conn.run_sync(migrate)
    except DBAPIError as exc:
        _log.warning(
            "rename_column_if_exists failed table=%s %s->%s: %s",
            table_name,
            old_name,
            new_name,
            exc,
        )
        raise


async def drop_column_if_exists(
    handler: DBHandler,
    table_name: str,
    column_name: str,
) -> None:
    """若表存在且含该列，则 DROP COLUMN（幂等）。"""
    if not isinstance(handler, SQLAlchemyHandler):
        return

    def migrate(sync_connection) -> None:
        inspector = inspect(sync_connection)
        if not inspector.has_table(table_name):
            return
        cols = {item["name"] for item in inspector.get_columns(table_name)}
        if column_name not in cols:
            return
        q_table = _quote(handler, table_name)
        q_col = _quote(handler, column_name)
        sync_connection.execute(
            text(f"ALTER TABLE {q_table} DROP COLUMN {q_col}")
        )
        _log.warning("Dropped column %s.%s", table_name, column_name)

    try:
        async with handler.get_engine().begin() as conn:
            await conn.run_sync(migrate)
    except DBAPIError as exc:
        _log.warning(
            "drop_column_if_exists failed table=%s column=%s: %s",
            table_name,
            column_name,
            exc,
        )
        raise


async def rename_columns(
    handler: DBHandler,
    renames: Iterable[tuple[str, str, str]],
) -> None:
    """批量 ``(table, old, new)`` 重命名。"""
    for table_name, old_name, new_name in renames:
        await rename_column_if_exists(handler, table_name, old_name, new_name)


async def drop_columns(
    handler: DBHandler,
    drops: Iterable[tuple[str, str]],
) -> None:
    """批量 ``(table, column)`` 删除。"""
    for table_name, column_name in drops:
        await drop_column_if_exists(handler, table_name, column_name)
