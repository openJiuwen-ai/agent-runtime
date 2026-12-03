# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""service_config_template pod_labels / periodic_refresh_* 启动补列回归。"""

from __future__ import annotations

import pytest
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
from openjiuwen_runtime.foundation.db.table_def import TableDefinition
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    JSON,
    MetaData,
    String,
    Table,
    inspect,
)

from manager_server.models.table_init import (
    _ensure_service_config_template_pod_labels_and_periodic_refresh,
)
from manager_server.models.template_models import SERVICE_CONFIG_TEMPLATE_TABLE_DEF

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


def _as_sqlalchemy_table(definition) -> Table:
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
    table = Table(definition.table_name, metadata, *columns)
    for item in definition.indexes:
        Index(
            item.name or f"ix_{definition.table_name}_{'_'.join(item.columns)}",
            *(table.c[name] for name in item.columns),
            unique=item.unique,
        )
    return table


@pytest.mark.asyncio
async def test_service_config_template_columns_migrate_legacy_sqlite(tmp_path) -> None:
    definition = SERVICE_CONFIG_TEMPLATE_TABLE_DEF
    handler = SQLiteHandler(str(tmp_path / "legacy.db"))
    await handler.connect()
    legacy_columns = [
        column for column in definition.columns if column.name not in _TARGET_COLUMNS
    ]
    legacy_table = _as_sqlalchemy_table(
        TableDefinition(
            table_name=definition.table_name,
            columns=legacy_columns,
            indexes=definition.indexes,
        )
    )
    async with handler.engine.begin() as connection:
        await connection.run_sync(legacy_table.metadata.create_all)

    await _ensure_service_config_template_pod_labels_and_periodic_refresh(handler)
    # 重复执行幂等
    await _ensure_service_config_template_pod_labels_and_periodic_refresh(handler)

    async with handler.engine.begin() as connection:
        columns = await connection.run_sync(
            lambda sync_conn: {
                column["name"]
                for column in inspect(sync_conn).get_columns(definition.table_name)
            }
        )
    assert set(_TARGET_COLUMNS).issubset(columns)
