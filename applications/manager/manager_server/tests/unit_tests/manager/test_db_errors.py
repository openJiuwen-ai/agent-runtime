"""跨方言唯一键冲突判定。"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from manager_server.infrastructure.db_errors import is_unique_violation


def _integrity(orig: BaseException) -> IntegrityError:
    return IntegrityError("INSERT", {}, orig)


def test_mysql_duplicate_entry_is_unique_violation() -> None:
    orig = Exception(1062, "Duplicate entry 'x' for key 'PRIMARY'")
    assert is_unique_violation(_integrity(orig))


def test_postgres_unique_violation_by_pgcode_or_sqlstate() -> None:
    by_pgcode = Exception("duplicate key value violates unique constraint")
    by_pgcode.pgcode = "23505"  # type: ignore[attr-defined]
    by_sqlstate = Exception("duplicate key value violates unique constraint")
    by_sqlstate.sqlstate = "23505"  # type: ignore[attr-defined]
    assert is_unique_violation(_integrity(by_pgcode))
    assert is_unique_violation(_integrity(by_sqlstate))


def test_sqlite_unique_constraint_is_unique_violation() -> None:
    orig = Exception("UNIQUE constraint failed: source_config_template.template_id")
    orig.sqlite_errorcode = 2067  # type: ignore[attr-defined]
    assert is_unique_violation(_integrity(orig))


def test_sqlite_unique_constraint_text_fallback() -> None:
    orig = Exception("UNIQUE constraint failed: authz_permission.permission_id")
    assert is_unique_violation(_integrity(orig))


def test_sqlite_not_null_is_not_unique_violation() -> None:
    orig = Exception("NOT NULL constraint failed: authz_permission.name")
    orig.sqlite_errorcode = 1299  # type: ignore[attr-defined]
    assert not is_unique_violation(_integrity(orig))


def test_mysql_other_errno_is_not_unique_violation() -> None:
    orig = Exception(1048, "Column 'name' cannot be null")
    assert not is_unique_violation(_integrity(orig))


@pytest.mark.asyncio
async def test_real_sqlite_unique_conflict(manager_api) -> None:
    from manager_server.models.template_models import SOURCE_CONFIG_TEMPLATE_TABLE_DEF

    table = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
    row = await manager_api.handler.get(table, {"template_id": "swarmskillhub"})
    assert row is not None
    payload = {
        "template_id": "swarmskillhub",
        "template_name": "dup",
        "description": "dup",
        "kind": "skill",
        "source_entry": dict(row.source_entry),
        "enabled": True,
        "data": {},
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }
    with pytest.raises(IntegrityError) as caught:
        await manager_api.handler.create(table, payload)
    assert is_unique_violation(caught.value)
