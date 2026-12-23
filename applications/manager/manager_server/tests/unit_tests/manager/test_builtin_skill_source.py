"""管理面预置内置技能源，以及存量 Agent 模板一次性回填。"""

from __future__ import annotations

import pytest

from conftest import ManagerApiHarness
from manager_server.core.template.builtin_skill_source import (
    BUILTIN_SKILL_SOURCE_ID,
    backfill_agent_templates_with_builtin_skill_source,
    find_builtin_skill_source,
    seed_builtin_skill_source,
)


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
async def test_backfill_binds_existing_templates_once(manager_api: ManagerApiHarness):
    created = await manager_api.http.post(
        "/api/v1/agent-templates/",
        json={"template_name": "legacy-agent", "template_ref": {}},
    )
    assert created.status_code == 200, created.text
    template_id = created.json()["data"]["template_id"]
    assert created.json()["data"]["template_ref"] == {}

    await backfill_agent_templates_with_builtin_skill_source(manager_api.handler)
    updated = await manager_api.http.get(f"/api/v1/agent-templates/{template_id}")
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["template_ref"]["source_config"] == [BUILTIN_SKILL_SOURCE_ID]

    unchecked = await manager_api.http.patch(
        f"/api/v1/agent-templates/{template_id}",
        json={"template_ref": {}},
    )
    assert unchecked.status_code == 200, unchecked.text
    await backfill_agent_templates_with_builtin_skill_source(manager_api.handler)
    after = await manager_api.http.get(f"/api/v1/agent-templates/{template_id}")
    assert after.json()["data"]["template_ref"] == {}
