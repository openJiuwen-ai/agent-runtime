# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""Expert package template 的 swarmflow 列废弃回归。

swarmflow 企业策略已迁至集群级 ``team_swarmflow_policy``（配额管理页），
expert_package_template 不再读写该配置：请求体拒绝 swarmflow 键、出参不再
携带该字段；DB 列保留（存量库不迁移、不删除），``swarmflow`` 列的存量数据
视为无效遗留。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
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

from manager_server.core.template.expert_package_template import (
    ExpertPackageTemplateService,
    row_to_out,
)
from manager_server.infrastructure.utils import utc_now
from manager_server.models.table_init import (
    _ensure_expert_package_template_swarmflow_column,
    init_all_tables,
)
from manager_server.models.template_models import EXPERT_PACKAGE_TEMPLATE_TABLE_DEF
from manager_server.schemas.template_schemas import (
    ExpertPackageTemplateCreateBody,
    ExpertPackageTemplateUpdateBody,
)

_PACKAGES = [{"kind": "agent_group", "asset_id": "presentation-generation", "version": ""}]

_TYPES = {
    "integer": Integer,
    "string": String,
    "datetime": DateTime,
    "json": JSON,
    "boolean": Boolean,
}


def _as_sqlalchemy_table(definition) -> Table:
    metadata = MetaData()
    columns = []
    for item in definition.columns:
        type_class = _TYPES[item.data_type]
        column_type = (
            type_class(item.length) if item.data_type == "string" and item.length else type_class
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


def _row(swarmflow: object | None) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        template_id="tpl-1",
        template_name="ep",
        description=None,
        packages=[{"kind": "agent_group", "asset_id": "a", "version": ""}],
        swarmflow=swarmflow,
        enabled=True,
        revision=0,
        created_at=None,
        updated_at=None,
    )


def test_bodies_ignore_swarmflow() -> None:
    # 迁移后请求体里的 swarmflow 键被忽略（Body 沿用既有 ignore 语义，不收紧为 forbid），
    # 不再进入落库与出参
    create = ExpertPackageTemplateCreateBody.model_validate(
        {
            "template_name": "ep",
            "packages": _PACKAGES,
            "swarmflow": {"allowed": False},
        }
    )
    assert "swarmflow" not in create.model_dump()
    update = ExpertPackageTemplateUpdateBody.model_validate({"swarmflow": {"allowed": False}})
    assert "swarmflow" not in update.model_dump(exclude_unset=True)


def test_row_to_out_drops_swarmflow() -> None:
    out = row_to_out(_row({"allowed": False}))
    assert "swarmflow" not in out.model_dump()
    assert not hasattr(out, "swarmflow")


def test_expert_package_template_def_keeps_swarmflow_column() -> None:
    # DB 列保留不删：存量库不需要迁移，写入路径已不再触碰该列
    columns = {column.name for column in EXPERT_PACKAGE_TEMPLATE_TABLE_DEF.columns}
    assert "swarmflow" in columns


@pytest.mark.asyncio
async def test_service_persists_without_swarmflow(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        "manager_server.core.template.expert_package_template."
        "update_template_on_referencing_gateways",
        AsyncMock(),
    )
    handler = SQLiteHandler(str(tmp_path / "manager.db"))
    await handler.connect()
    await init_all_tables(handler)
    service = ExpertPackageTemplateService(handler)

    created = await service.create(
        ExpertPackageTemplateCreateBody.model_validate(
            {"template_name": "ep", "packages": _PACKAGES}
        )
    )
    assert "swarmflow" not in created.model_dump()
    fetched = await service.get(created.template_id)
    assert "swarmflow" not in fetched.model_dump()

    await service.update(
        created.template_id,
        ExpertPackageTemplateUpdateBody.model_validate(
            {"template_name": "ep-2", "expected_revision": created.revision}
        ),
    )
    updated = await service.get(created.template_id)
    assert updated.template_name == "ep-2"
    assert "swarmflow" not in updated.model_dump()


@pytest.mark.asyncio
async def test_swarmflow_column_migrates_legacy_sqlite(tmp_path) -> None:
    definition = EXPERT_PACKAGE_TEMPLATE_TABLE_DEF
    handler = SQLiteHandler(str(tmp_path / "legacy.db"))
    await handler.connect()
    legacy_columns = [column for column in definition.columns if column.name != "swarmflow"]
    legacy_table = _as_sqlalchemy_table(
        TableDefinition(
            table_name=definition.table_name,
            columns=legacy_columns,
            indexes=definition.indexes,
        )
    )
    async with handler.engine.begin() as connection:
        await connection.run_sync(legacy_table.metadata.create_all)
    async with handler.engine.begin() as connection:
        await connection.execute(
            legacy_table.insert().values(
                template_id="tpl-legacy",
                template_name="ep",
                packages=[],
                enabled=True,
                revision=0,
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )

    await _ensure_expert_package_template_swarmflow_column(handler)
    # 重复执行幂等
    await _ensure_expert_package_template_swarmflow_column(handler)

    async with handler.engine.begin() as connection:
        columns = await connection.run_sync(
            lambda sync_conn: {
                column["name"]
                for column in inspect(sync_conn).get_columns(definition.table_name)
            }
        )
    assert "swarmflow" in columns
