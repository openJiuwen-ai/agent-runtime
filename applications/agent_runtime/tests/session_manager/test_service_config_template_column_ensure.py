# coding: utf-8
"""Runtime service_config_template labels / periodic_refresh 启动补列回归。"""

from __future__ import annotations

import pytest
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
from openjiuwen_runtime.foundation.db.table_def import TableDefinition
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Integer,
    JSON,
    MetaData,
    String,
    Table,
    inspect,
)

from agent_runtime.session_manager.config_store import (
    SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
    ensure_service_config_template_pod_labels_and_periodic_refresh,
)

_TYPES = {
    "integer": Integer,
    "string": String,
    "datetime": DateTime,
    "json": JSON,
    "boolean": Boolean,
}

_TARGET_COLUMNS = (
    "pod_labels",
    "periodic_refresh_enabled",
    "periodic_refresh_times",
    "periodic_refresh_timezone",
)


def _as_sqlalchemy_table(definition: TableDefinition) -> Table:
    metadata = MetaData()
    columns = []
    for item in definition.columns:
        type_class = _TYPES[item.data_type]
        column_type = (
            type_class(item.length)
            if item.data_type == "string" and item.length
            else type_class
        )
        columns.append(
            Column(
                item.name,
                column_type,
                primary_key=item.primary_key,
                nullable=item.nullable,
                autoincrement=item.autoincrement,
            )
        )
    return Table(definition.table_name, metadata, *columns)


@pytest.mark.asyncio
async def test_runtime_service_config_template_columns_migrate_legacy_sqlite(
    tmp_path,
) -> None:
    definition = SERVICE_CONFIG_TEMPLATE_TABLE_DEF
    handler = SQLiteHandler(str(tmp_path / "legacy-runtime.db"))
    await handler.connect()
    legacy_columns = [
        column for column in definition.columns if column.name not in _TARGET_COLUMNS
    ]
    legacy_table = _as_sqlalchemy_table(
        TableDefinition(
            table_name=definition.table_name,
            columns=legacy_columns,
            indexes=list(definition.indexes or []),
        )
    )
    async with handler.engine.begin() as connection:
        await connection.run_sync(legacy_table.metadata.create_all)

    await ensure_service_config_template_pod_labels_and_periodic_refresh(handler)
    await ensure_service_config_template_pod_labels_and_periodic_refresh(handler)

    async with handler.engine.begin() as connection:
        columns = await connection.run_sync(
            lambda sync_conn: {
                column["name"]
                for column in inspect(sync_conn).get_columns(definition.table_name)
            }
        )
    assert set(_TARGET_COLUMNS).issubset(columns)
