# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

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
@pytest.mark.parametrize("dialect", ["postgresql", "mysql", "mariadb"])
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
