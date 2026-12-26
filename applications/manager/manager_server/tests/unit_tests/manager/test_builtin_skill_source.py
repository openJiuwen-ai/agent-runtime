"""管理面预置内置技能源。"""

from __future__ import annotations

import pytest

from conftest import ManagerApiHarness
from manager_server.core.template.builtin_skill_source import (
    BUILTIN_SKILL_SOURCE_ID,
    _insert_builtin_skill_source,
    find_builtin_skill_source,
    seed_builtin_skill_source,
)
from manager_server.infrastructure.utils import utc_now
from manager_server.models.template_models import SOURCE_CONFIG_TEMPLATE_TABLE_DEF


@pytest.mark.asyncio
async def test_seed_creates_builtin_swarmskillhub_once(manager_api: ManagerApiHarness):
    row = await find_builtin_skill_source(manager_api.handler)
    assert row is not None
    assert row.template_id == BUILTIN_SKILL_SOURCE_ID
    assert row.source_entry["source_id"] == BUILTIN_SKILL_SOURCE_ID
    assert row.source_entry["endpoint_ref"] == "https://swarmskills.openjiuwen.com"
    assert row.enabled is True

    await seed_builtin_skill_source(manager_api.handler)
    listed = await manager_api.http.get(
        "/api/v1/source-config-templates",
        params={"kind": "skill", "page_size": 200},
    )
    assert listed.status_code == 200, listed.text
    items = listed.json()["data"]["items"]
    matched = [
        item for item in items
        if (item.get("source_entry") or {}).get("source_id") == BUILTIN_SKILL_SOURCE_ID
    ]
    assert len(matched) == 1


@pytest.mark.asyncio
async def test_sqlite_duplicate_insert_is_treated_as_idempotent(
    manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch
):
    async def _no_display_conflict(*_args, **_kwargs):
        return None

    async def _missing_row(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        "manager_server.core.template.builtin_skill_source._assert_plaza_display_name_unique",
        _no_display_conflict,
    )
    monkeypatch.setattr(manager_api.handler, "get", _missing_row)
    await _insert_builtin_skill_source(manager_api.handler)
    row = await find_builtin_skill_source(manager_api.handler)
    assert row is not None
    assert row.template_id == BUILTIN_SKILL_SOURCE_ID


async def _matched_builtin_sources(handler) -> list:
    table = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
    rows = await handler.list_records(table, {"kind": "skill"}, limit=200, offset=0)
    return [
        row for row in rows
        if (getattr(row, "source_entry", None) or {}).get("source_id") == BUILTIN_SKILL_SOURCE_ID
    ]


@pytest.mark.asyncio
async def test_occupied_builtin_template_id_does_not_insert_duplicate(
    manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch
):
    async def _no_display_conflict(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        "manager_server.core.template.builtin_skill_source._assert_plaza_display_name_unique",
        _no_display_conflict,
    )
    await _insert_builtin_skill_source(manager_api.handler)
    matched = await _matched_builtin_sources(manager_api.handler)
    assert len(matched) == 1
    assert matched[0].template_id == BUILTIN_SKILL_SOURCE_ID


@pytest.mark.asyncio
async def test_seed_uses_new_template_id_when_builtin_id_occupied_by_other_source(
    manager_api: ManagerApiHarness,
):
    table = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
    builtin = await find_builtin_skill_source(manager_api.handler)
    assert builtin is not None
    deleted = await manager_api.handler.delete(
        table, {"template_id": builtin.template_id}
    )
    assert deleted
    now = utc_now()
    await manager_api.handler.create(
        table,
        {
            "template_id": BUILTIN_SKILL_SOURCE_ID,
            "template_name": "Occupied Builtin Id",
            "description": "non-builtin row occupying template_id",
            "kind": "skill",
            "source_entry": {
                "source_id": "company-hub",
                "provider_type": "swarmskillhub",
                "enabled": True,
                "endpoint_ref": "https://hub.example",
                "capabilities": ["search", "check_updates", "get_artifact"],
                "download_policy": {"allowed_hosts": ["hub.example"]},
                "options": {"display_name": "Company Hub"},
            },
            "enabled": True,
            "data": {},
            "created_at": now,
            "updated_at": now,
        },
    )

    await seed_builtin_skill_source(manager_api.handler)

    row = await find_builtin_skill_source(manager_api.handler)
    assert row is not None
    assert row.template_id != BUILTIN_SKILL_SOURCE_ID
    assert row.source_entry["source_id"] == BUILTIN_SKILL_SOURCE_ID
    occupied = await manager_api.handler.get(table, {"template_id": BUILTIN_SKILL_SOURCE_ID})
    assert occupied is not None
    assert occupied.source_entry["source_id"] == "company-hub"
    matched = await _matched_builtin_sources(manager_api.handler)
    assert len(matched) == 1


@pytest.mark.asyncio
async def test_seed_uses_fallback_display_name_when_default_occupied(
    manager_api: ManagerApiHarness,
):
    table = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
    builtin = await find_builtin_skill_source(manager_api.handler)
    assert builtin is not None
    deleted = await manager_api.handler.delete(
        table, {"template_id": builtin.template_id}
    )
    assert deleted
    now = utc_now()
    await manager_api.handler.create(
        table,
        {
            "template_id": "company-hub",
            "template_name": "Company Hub",
            "description": "occupied display name",
            "kind": "skill",
            "source_entry": {
                "source_id": "company-hub",
                "provider_type": "swarmskillhub",
                "enabled": True,
                "endpoint_ref": "https://hub.example",
                "capabilities": ["search", "check_updates", "get_artifact"],
                "download_policy": {"allowed_hosts": ["hub.example"]},
                "options": {"display_name": "SwarmSkillHub"},
            },
            "enabled": True,
            "data": {},
            "created_at": now,
            "updated_at": now,
        },
    )

    await seed_builtin_skill_source(manager_api.handler)

    row = await find_builtin_skill_source(manager_api.handler)
    assert row is not None
    assert row.source_entry["source_id"] == BUILTIN_SKILL_SOURCE_ID
    assert row.source_entry["options"]["display_name"] == "SwarmSkillHub (内置)"
    occupied = await manager_api.handler.get(table, {"template_id": "company-hub"})
    assert occupied is not None
    assert occupied.source_entry["options"]["display_name"] == "SwarmSkillHub"
