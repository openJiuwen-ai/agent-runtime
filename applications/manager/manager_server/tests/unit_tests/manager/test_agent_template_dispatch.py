"""Agent templates remain usable without any registration services."""

import pytest

from manager_server.core.agent_definition.service import AgentDefinitionService
from manager_server.core.template import push_template_to_gateway as push
from manager_server.infrastructure.utils import new_uuid4, utc_now

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def _create_template(http, **fields):
    response = await http.post("/api/v1/agent-templates/", json={"template_name": "Agent", **fields})
    assert response.status_code == 200
    template_id = response.json()["data"]["template_id"]
    return f"/api/v1/agent-templates/{template_id}", template_id


async def _create_agent(manager_api, *, data=None):
    path, config_id = await _create_template(manager_api.http, data=data)
    runtime_id = new_uuid4()
    now = utc_now()
    await manager_api.handler.create("service_config_template", {
        "template_id": runtime_id, "template_name": "Runtime", "enabled": True,
        "created_at": now, "updated_at": now,
    })
    row = await AgentDefinitionService(manager_api.handler).create(config_id, runtime_id, "Agent")
    return "/api/v1/agent-definitions/" + row["agent_id"], row, path


async def _grant_config(manager_api, config_id, gateway_id):
    now = utc_now()
    await manager_api.handler.create("instance_agent_resource", {
        "cluster_id": gateway_id, "resource_id": new_uuid4(), "resource_name": "Agent",
        "ref_template_id": config_id, "enabled": True, "match_expr": [],
        "created_at": now, "updated_at": now,
    })


async def test_existing_database_adds_definition_data_without_reset(manager_api):
    from sqlalchemy import text

    from manager_server.models.agent_definition_models import AGENT_DEFINITION_TABLE_DEF

    _, agent, _ = await _create_agent(manager_api)
    engine = manager_api.handler.get_engine()
    async with engine.begin() as connection:
        await connection.execute(text("ALTER TABLE agent_definition DROP COLUMN data"))
    await manager_api.handler.init_table(AGENT_DEFINITION_TABLE_DEF)
    await manager_api.handler.init_table(AGENT_DEFINITION_TABLE_DEF)
    row = await manager_api.handler.get("agent_definition", {"agent_id": agent["agent_id"]})
    assert row.agent_name == agent["agent_name"] and row.data is None


async def test_agent_templates_do_not_use_registration_services(manager_api):
    custom = {"custom_config": [{"client_id": "ordinary", "client_secret": "ordinary-data"}]}
    path, agent, config_path = await _create_agent(manager_api, data=custom)
    await manager_api.handler.update("agent_definition", {"agent_id": agent["agent_id"]}, {
        "data": {"keycloak_client": {"client_secret": "legacy-secret"}},
    })
    http = manager_api.http
    response = await http.get("/api/v1/agent-definitions/")
    assert response.status_code == 200
    assert agent["agent_id"] in response.text and "legacy-secret" not in response.text
    capabilities = "/api/v1/integrations/keycloak/agent-client-registrations/capabilities"
    assert (await http.get(capabilities)).status_code == 404
    for method in ("GET", "POST", "DELETE"):
        assert (await http.request(method, path + "/keycloak-client")).status_code == 404
    assert (await http.post(config_path + "/keycloak-client")).status_code == 404
    assert (await http.delete(path)).status_code == 200
    assert (await http.get(config_path)).json()["data"]["data"] == custom
    assert (await http.delete(config_path)).status_code == 200


@pytest.mark.parametrize("mode", ["bulk", "upsert", "patch"])
async def test_gateway_receives_only_template_configuration(manager_api, monkeypatch, mode):
    custom = {"custom_config": [{"region": "west"}]}
    _, agent, _ = await _create_agent(manager_api, data=custom)
    config_id = agent["agent_config_template_id"]
    await manager_api.handler.update("agent_definition", {"agent_id": agent["agent_id"]}, {
        "data": {"keycloak_client": {"client_secret": "legacy-secret"}},
    })
    expected = {"gateway-a", "gateway-b"}
    for gateway_id in expected:
        await _grant_config(manager_api, config_id, gateway_id)

    async def reachable(*_args):
        return set(expected)

    monkeypatch.setattr(push, "_reachable_gateway_cluster_ids", reachable)
    manager_api.gateway_sim.calls.clear()
    if mode == "patch":
        await push.update_template_on_referencing_gateways(
            manager_api.handler, push.AGENT_TEMPLATES_KIND, config_id, {"data": custom},
        )
    else:
        for gateway_id in expected:
            if mode == "bulk":
                await push.sync_referenced_templates_to_gateway(manager_api.handler, gateway_id)
            else:
                await push.upsert_agent_template_on_gateway(manager_api.handler, gateway_id, config_id)
    calls = [call for call in manager_api.gateway_sim.calls if "/agent-templates" in call[2]]
    assert {call[0] for call in calls} == set(expected)
    for _, _, _, payload in calls:
        assert payload["data"] == custom
