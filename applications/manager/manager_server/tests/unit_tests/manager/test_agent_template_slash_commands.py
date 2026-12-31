"""Agent template slash commands: API persistence, validation and Gateway synchronization."""

from __future__ import annotations

import pytest

from conftest import ManagerApiHarness

pytestmark = pytest.mark.unit

_SLASH_COMMANDS = {"mcp": ["list", "show"], "compact": []}


async def _create(h: ManagerApiHarness, data: dict) -> dict:
    response = await h.http.post(
        "/api/v1/agent-templates/",
        json={"template_name": "slash-commands-test", "data": data},
    )
    assert response.status_code == 200
    return response.json()["data"]


@pytest.mark.asyncio
async def test_slash_commands_round_trip_omit_and_clear(manager_api: ManagerApiHarness):
    h = manager_api
    data = {"slash_commands": dict(_SLASH_COMMANDS), "other_setting": {"keep": True}}
    created = await _create(h, data)
    path = f"/api/v1/agent-templates/{created['template_id']}"
    assert created["data"] == data
    assert (await h.http.get(path)).json()["data"]["data"] == data

    renamed = await h.http.patch(path, json={"template_name": "renamed"})
    assert renamed.status_code == 200
    assert renamed.json()["data"]["data"] == data

    cleared = await h.http.patch(path, json={"data": {"other_setting": {"keep": True}}})
    assert cleared.status_code == 200
    assert cleared.json()["data"]["data"] == {"other_setting": {"keep": True}}


@pytest.mark.asyncio
async def test_legacy_and_empty_slash_commands_read_as_unchecked(manager_api: ManagerApiHarness):
    h = manager_api
    created = await _create(h, {"other_setting": {"keep": True}})
    path = f"/api/v1/agent-templates/{created['template_id']}"
    assert "slash_commands" not in created["data"]

    empty = await h.http.patch(path, json={"data": {"slash_commands": {}}})
    assert empty.status_code == 200
    assert empty.json()["data"]["data"] == {"slash_commands": {}}


def test_slash_command_catalog_lists_all_selectable_commands():
    from manager_server.schemas.template_schemas import AGENT_SLASH_COMMAND_CATALOG

    assert AGENT_SLASH_COMMAND_CATALOG == {
        "compact": (),
        "mcp": ("list", "show"),
        "plan": (),
    }


@pytest.mark.parametrize("slash_commands", [
    {"mcp": ["list"]},
    {"mcp": ["show"]},
    {"mcp": ["list", "show"]},
    {"mcp": ["show"], "compact": []},
    {"plan": []},
    {"plan": [], "compact": [], "mcp": ["list"]},
])
@pytest.mark.asyncio
async def test_mcp_slash_commands_accept_argument_selections(
    manager_api: ManagerApiHarness, slash_commands,
):
    h = manager_api
    created = await _create(h, {"slash_commands": dict(slash_commands)})
    assert created["data"]["slash_commands"] == slash_commands
    path = f"/api/v1/agent-templates/{created['template_id']}"
    assert (await h.http.get(path)).json()["data"]["data"]["slash_commands"] == slash_commands


@pytest.mark.parametrize("invalid", [
    {"mcp": []},
    {"mcp": ["list_tools"]},
    {"mcp": ["bogus"]},
    {"mcp": ["list", "list_tools"]},
    {"mcp": "list"},
    {"mcp": {}},
    {"mcp": None},
    {"mcp": [1]},
    {"mcp": ["list"], "bogus": []},
    {"compact": ["list"]},
    {"compact": ["list_tools"]},
    {"compact": "text"},
    {"compact": {}},
    {"compact": None},
    {"compact": [1]},
    {"plan": ["list"]},
    {"plan": "all"},
    {"fork": []},
    [],
    "text",
    1,
    None,
])
@pytest.mark.asyncio
async def test_invalid_slash_commands_rejected_on_create_and_update(
    manager_api: ManagerApiHarness, invalid,
):
    h = manager_api
    invalid_data = {"slash_commands": invalid}
    rejected = await h.http.post(
        "/api/v1/agent-templates/",
        json={"template_name": "invalid", "data": invalid_data},
    )
    assert rejected.status_code == 422

    created = await _create(h, {"slash_commands": dict(_SLASH_COMMANDS)})
    path = f"/api/v1/agent-templates/{created['template_id']}"
    rejected = await h.http.patch(path, json={"data": invalid_data})
    assert rejected.status_code == 422
    assert (await h.http.get(path)).json()["data"]["data"]["slash_commands"] == _SLASH_COMMANDS


@pytest.mark.asyncio
async def test_slash_commands_published_and_updated_on_referencing_gateway(
    manager_api: ManagerApiHarness,
):
    h = manager_api
    jid = await h.create_instance()
    await h.handler.update("instance_info", {"cluster_id": jid}, {"gateway_status": "online"})
    created = await _create(h, {"slash_commands": dict(_SLASH_COMMANDS)})
    template_id = created["template_id"]
    response = await h.http.post(
        f"/api/v1/instances/{jid}/agent-resources",
        json={"ref_template_id": template_id, "resource_name": "published", "match_exprs": [[]]},
    )
    assert response.status_code == 200
    publications = [
        body for _jid, method, path, body in h.gateway_sim.calls
        if method == "POST" and path == "/api/v1/agent-templates"
    ]
    assert publications == []

    from manager_server.core.template.push_template_to_gateway import (
        sync_referenced_templates_to_gateway,
    )

    h.gateway_sim.calls.clear()
    await sync_referenced_templates_to_gateway(h.handler, jid)
    publications = [
        body for _jid, method, path, body in h.gateway_sim.calls
        if method == "POST" and path == "/api/v1/agent-templates"
    ]
    assert publications[-1]["data"]["slash_commands"] == _SLASH_COMMANDS

    response = await h.http.patch(
        f"/api/v1/agent-templates/{template_id}",
        json={"data": {"slash_commands": dict(_SLASH_COMMANDS), "other_setting": {"keep": True}}},
    )
    assert response.status_code == 200
    pushes = [
        body for _jid, method, path, body in h.gateway_sim.calls
        if method == "PATCH" and path == f"/api/v1/agent-templates/{template_id}"
    ]
    assert pushes == []
    stored = (await h.http.get(f"/api/v1/agent-templates/{template_id}")).json()["data"]["data"]
    assert stored["slash_commands"] == _SLASH_COMMANDS
    assert stored["other_setting"] == {"keep": True}

    cleared = await h.http.patch(
        f"/api/v1/agent-templates/{template_id}",
        json={"data": {"other_setting": {"keep": True}}},
    )
    assert cleared.status_code == 200
    stored = (await h.http.get(f"/api/v1/agent-templates/{template_id}")).json()["data"]["data"]
    assert "slash_commands" not in stored
    assert stored["other_setting"] == {"keep": True}
