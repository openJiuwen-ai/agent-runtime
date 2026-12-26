"""权限种子在 SQLite 唯一冲突上保持幂等。"""

from __future__ import annotations

import pytest

from conftest import ManagerApiHarness
from manager_server.core.authz.service import PERMISSION_SEEDS, _seed_insert
from manager_server.infrastructure.utils import utc_now
from manager_server.models.authz_models import AUTHZ_PERMISSION_TABLE_DEF


@pytest.mark.asyncio
async def test_sqlite_authz_seed_insert_unique_conflict_is_idempotent(
    manager_api: ManagerApiHarness,
):
    seed = PERMISSION_SEEDS[0]
    now = utc_now()
    await _seed_insert(
        manager_api.handler,
        AUTHZ_PERMISSION_TABLE_DEF.table_name,
        {
            **seed,
            "enabled": True,
            "created_at": now,
            "created_by": "system",
            "updated_at": now,
            "updated_by": "system",
        },
    )
    row = await manager_api.handler.get(
        AUTHZ_PERMISSION_TABLE_DEF.table_name,
        {"permission_id": seed["permission_id"]},
    )
    assert row is not None
