from __future__ import annotations

from uuid import uuid4

import pytest
from conftest import ManagerApiHarness

from manager_server.core.authz import AuthzService
from manager_server.core.import_export.cluster import ClusterImportExportAdapter
from manager_server.core.import_export.registry import ImportExportContext, WorkbookData
from manager_server.core.import_export.workbook import dump_workbook, load_workbook_data
from manager_server.core.user_console.agent_identity import build_agent_id
from manager_server.infrastructure.utils import utc_now
from manager_server.models.authz_models import AUTHZ_ROLE_USER_TABLE_DEF


def _sheet_map(workbook: WorkbookData):
    return {sheet.name: sheet for sheet in workbook.sheets}


@pytest.mark.asyncio
async def test_cluster_snapshot_restores_agent_definition_and_checks_dependencies(manager_api):
    handler = manager_api.handler
    cluster_id = await manager_api.create_instance(name="agent-definition-snapshot")
    now = utc_now()
    audit = {"created_at": now, "updated_at": now}
    agent_template_id, advanced_id = str(uuid4()), str(uuid4())
    await handler.create("advanced_config_template", {
        **audit, "template_id": advanced_id, "template_name": "Advanced",
    })
    await handler.create("agent_template", {
        **audit, "template_id": agent_template_id, "template_name": "Agent",
        "template_ref": {"advanced_config": [advanced_id]},
    })
    await manager_api.post_json("/container-templates", {
        "template_name": "Snapshot Main", "container_id": "snapshot-main",
        "name": "runner", "image": "example/runner:test",
        "command": ["sh", "-c"], "args": ["printf 'a'\nprintf 'b'", " trailer "],
    })
    runtime = await manager_api.post_json("/service-config-templates", {
        "template_name": "Runtime", "main_container_id": "snapshot-main",
        "pod_labels": {"app.kubernetes.io/name": "runner"},
    })
    runtime_id = runtime["template_id"]
    for table, template_id in (
        ("instance_agent_resource", agent_template_id), ("instance_service_resource", runtime_id),
    ):
        await handler.create(table, {
            **audit, "resource_id": table, "resource_name": table, "cluster_id": cluster_id,
            "ref_template_id": template_id,
        })
    definition_id = build_agent_id(runtime_id, agent_template_id)
    definition = {"agent_id": definition_id, "agent_name": "Test Agent",
                  "agent_config_template_id": agent_template_id, "runtime_template_id": runtime_id}
    await handler.create("agent_definition", {
        **audit, **definition, "data": {"keycloak_client": {"secret": "never-export"}},
    })

    adapter = ClusterImportExportAdapter()
    context = ImportExportContext(handler)
    payload = dump_workbook(await adapter.export(context, cluster_id))
    workbook = load_workbook_data(payload, expected_resource_type="cluster")
    sheets = _sheet_map(workbook)
    assert sheets["26_AgentDefinitions"].rows == [definition]
    assert [row["template_id"] for row in sheets["24_AdvancedConfigs"].rows] == [advanced_id]
    assert all(row["object_type"] != "agent_definition" for row in sheets["90_ExtraFields"].rows)

    await handler.delete("agent_definition", {"agent_id": definition_id})
    await handler.delete("advanced_config_template", {"template_id": advanced_id})
    missing = load_workbook_data(payload, expected_resource_type="cluster")
    missing_sheets = _sheet_map(missing)
    missing_sheets["24_AdvancedConfigs"].rows.clear()
    extras = missing_sheets["90_ExtraFields"]
    extras.rows = [row for row in extras.rows if row["object_type"] != "advanced_config_template"]
    report = await adapter.preflight(context, missing)
    assert any(action["action"] == "missing_dependency" and action["object_id"] == advanced_id
               for action in report["actions"]), report
    report = await adapter.preflight(context, workbook)
    assert report["can_import"], [a for a in report["actions"] if a["action"] not in {"create", "reuse"}]
    outcome = await adapter.apply(context, workbook)
    assert outcome["created_manager_objects"] == 2
    restored = await handler.get("agent_definition", {"agent_id": definition_id})
    assert restored.agent_name == "Test Agent"
    assert restored.data is None


@pytest.mark.asyncio
async def test_cluster_snapshot_exports_and_restores_a2ui_slot(manager_api):
    """Agent 模板 a2ui 槽位引用的配方应随集群快照导出，并在删除后可重新导入。"""
    handler = manager_api.handler
    cluster_id = await manager_api.create_instance(name="a2ui-slot-snapshot")
    now = utc_now()
    audit = {"created_at": now, "updated_at": now}
    agent_template_id, a2ui_id = str(uuid4()), str(uuid4())
    await handler.create(
        "a2ui_template",
        {
            **audit,
            "template_id": a2ui_id,
            "template_name": "A2UI recipe",
            "enabled": True,
            "a2ui_enabled": True,
            "protocol_version": "0.8",
            "stream_validation_enabled": True,
            "dev_smoke_tools_enabled": False,
            "data": {"theme": "dark"},
        },
    )
    await handler.create(
        "agent_template",
        {
            **audit,
            "template_id": agent_template_id,
            "template_name": "Agent with A2UI",
            "template_ref": {"a2ui": [a2ui_id]},
        },
    )
    await manager_api.post_json(
        "/container-templates",
        {
            "template_name": "A2UI Main",
            "container_id": "a2ui-main",
            "name": "runner",
            "image": "example/runner:test",
        },
    )
    runtime = await manager_api.post_json(
        "/service-config-templates",
        {
            "template_name": "A2UI Runtime",
            "main_container_id": "a2ui-main",
            "pod_labels": {"app.kubernetes.io/name": "runner"},
        },
    )
    runtime_id = runtime["template_id"]
    await handler.create(
        "instance_agent_resource",
        {
            **audit,
            "resource_id": "a2ui-agent-resource",
            "resource_name": "a2ui-agent-resource",
            "cluster_id": cluster_id,
            "ref_template_id": agent_template_id,
        },
    )
    await handler.create(
        "instance_service_resource",
        {
            **audit,
            "resource_id": "a2ui-runtime-resource",
            "resource_name": "a2ui-runtime-resource",
            "cluster_id": cluster_id,
            "ref_template_id": runtime_id,
        },
    )

    adapter = ClusterImportExportAdapter()
    context = ImportExportContext(handler)
    payload = dump_workbook(await adapter.export(context, cluster_id))
    workbook = load_workbook_data(payload, expected_resource_type="cluster")
    sheets = _sheet_map(workbook)
    assert [row["template_id"] for row in sheets["27_A2uiConfigs"].rows] == [a2ui_id]
    a2ui_row = sheets["27_A2uiConfigs"].rows[0]
    assert a2ui_row["a2ui_enabled"] is True
    assert a2ui_row["protocol_version"] == "0.8"
    assert any(
        row.get("object_type") == "a2ui_template"
        and row.get("object_id") == a2ui_id
        and row.get("field_path") == "data.theme"
        and row.get("value") == "dark"
        for row in sheets["90_ExtraFields"].rows
    ), [
        row
        for row in sheets["90_ExtraFields"].rows
        if row.get("object_type") == "a2ui_template"
    ]
    assert any(
        row.get("slot") == "a2ui" and row.get("ref_expression") == a2ui_id
        for row in sheets["11_AgentTemplateRefs"].rows
    ), sheets["11_AgentTemplateRefs"].rows

    await handler.delete("a2ui_template", {"template_id": a2ui_id})
    missing = load_workbook_data(payload, expected_resource_type="cluster")
    missing_sheets = _sheet_map(missing)
    missing_sheets["27_A2uiConfigs"].rows.clear()
    extras = missing_sheets["90_ExtraFields"]
    extras.rows = [row for row in extras.rows if row["object_type"] != "a2ui_template"]
    report = await adapter.preflight(context, missing)
    assert any(
        action["action"] == "missing_dependency" and action["object_id"] == a2ui_id
        for action in report["actions"]
    ), report

    report = await adapter.preflight(context, workbook)
    assert report["can_import"], [
        action for action in report["actions"] if action["action"] not in {"create", "reuse"}
    ]
    outcome = await adapter.apply(context, workbook)
    assert outcome["created_manager_objects"] >= 1
    restored = await handler.get("a2ui_template", {"template_id": a2ui_id})
    assert restored is not None
    assert restored.template_name == "A2UI recipe"
    assert restored.a2ui_enabled is True
    assert restored.data == {"theme": "dark"}


def _without_role_sheets(workbook: WorkbookData) -> WorkbookData:
    return WorkbookData(
        resource_type=workbook.resource_type,
        resource_id=workbook.resource_id,
        resource_name=workbook.resource_name,
        sheets=[sheet for sheet in workbook.sheets if not sheet.name.startswith("4")],
        format_version=workbook.format_version,
        metadata=dict(workbook.metadata),
    )


async def _prepare_cluster_role_fixture(
    manager_api: ManagerApiHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    user_id = "cluster-direct-user"
    unrelated_user_id = "unrelated-role-user"

    async def fake_identity_request(
        method: str,
        path: str,
        _authorization: str | None,
        body: dict | None = None,
    ):
        assert method == "GET"
        assert body is None
        if path == f"/v1/users/{user_id}":
            return {
                "user_id": user_id,
                "username": user_id,
                "identity_provider": "local",
                "display_name": "Cluster Direct User",
                "status": "active",
            }
        raise AssertionError(f"unexpected identity request: {path}")

    monkeypatch.setattr(
        "manager_server.core.import_export.cluster._identity_request",
        fake_identity_request,
    )
    cluster_id = await manager_api.create_instance(name="cluster-role-roundtrip")
    grant = await manager_api.http.post(
        f"/api/v1/instances/{cluster_id}/users",
        json={"ids": [user_id]},
    )
    assert grant.status_code == 200, grant.text

    authz = AuthzService(manager_api.handler)
    role = await authz.create_role(
        role_id="cluster_reader",
        name="Cluster Reader",
        description="Role dependency round trip",
        scope="user",
        permission_ids=[],
        operator_id="test-operator",
    )
    await authz.assign_role_users(
        role["role_id"],
        [user_id, unrelated_user_id],
        "test-operator",
    )
    return cluster_id, user_id, unrelated_user_id, role


@pytest.mark.asyncio
async def test_cluster_export_contains_only_direct_user_role_closure(
    manager_api: ManagerApiHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    cluster_id, user_id, unrelated_user_id, role = await _prepare_cluster_role_fixture(
        manager_api,
        monkeypatch,
    )
    adapter = ClusterImportExportAdapter()
    workbook = await adapter.export(
        ImportExportContext(manager_api.handler, "Bearer test"),
        cluster_id,
    )
    loaded = load_workbook_data(dump_workbook(workbook), expected_resource_type="cluster")
    sheets = _sheet_map(loaded)

    assert sheets["40_Roles"].rows == [
        {
            "role_id": role["role_id"],
            "name": role["name"],
            "description": role["description"],
            "scope": role["scope"],
            "is_system": role["is_system"],
            "enabled": role["enabled"],
        }
    ]
    assert sheets["41_RolePermissions"].rows == []
    assert sheets["42_RoleAssignments"].rows == [
        {"role_id": role["role_id"], "user_id": user_id, "expires_at": None}
    ]
    assert unrelated_user_id not in {
        str(item.get("user_id") or "") for item in sheets["42_RoleAssignments"].rows
    }


@pytest.mark.asyncio
async def test_cluster_import_restores_role_and_assignment(
    manager_api: ManagerApiHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    cluster_id, user_id, _, role = await _prepare_cluster_role_fixture(
        manager_api,
        monkeypatch,
    )
    authz = AuthzService(manager_api.handler)
    adapter = ClusterImportExportAdapter()
    context = ImportExportContext(
        manager_api.handler,
        "Bearer test",
        operator_id="test-operator",
    )
    workbook = await adapter.export(context, cluster_id)
    assert await authz.delete_role(role["role_id"], "test-operator") is True

    report = await adapter.preflight(context, workbook)
    result = await adapter.apply(context, workbook)

    assert report["can_import"] is True
    assert report["summary"]["create"] == 2
    assert result["created_manager_objects"] == 2
    restored = await authz.get_role(role["role_id"])
    assert restored is not None
    assert restored["name"] == role["name"]
    assignment = await manager_api.handler.get(
        AUTHZ_ROLE_USER_TABLE_DEF.table_name,
        {"role_id": role["role_id"], "user_id": user_id},
    )
    assert assignment is not None


@pytest.mark.asyncio
async def test_cluster_import_accepts_legacy_workbook_without_role_sheets(
    manager_api: ManagerApiHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    cluster_id, _, _, _ = await _prepare_cluster_role_fixture(manager_api, monkeypatch)
    adapter = ClusterImportExportAdapter()
    context = ImportExportContext(manager_api.handler, "Bearer test")
    workbook = _without_role_sheets(await adapter.export(context, cluster_id))

    report = await adapter.preflight(context, workbook)

    assert report["can_import"] is True
    assert not any(
        str(item.get("object_type") or "").startswith("authz_") for item in report["actions"]
    )


@pytest.mark.asyncio
async def test_cluster_import_rejects_partial_role_sheet_set(
    manager_api: ManagerApiHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    cluster_id, _, _, _ = await _prepare_cluster_role_fixture(manager_api, monkeypatch)
    adapter = ClusterImportExportAdapter()
    context = ImportExportContext(manager_api.handler, "Bearer test")
    workbook = await adapter.export(context, cluster_id)
    workbook.sheets = [sheet for sheet in workbook.sheets if sheet.name != "42_RoleAssignments"]

    with pytest.raises(ValueError, match="incomplete role sheet set"):
        await adapter.preflight(context, workbook)


@pytest.mark.asyncio
async def test_cluster_snapshot_restores_missing_settings_policies_and_new_organization(
    manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch,
):
    from manager_server.core.quota.cluster_sync import sync_quota_policies_to_gateway

    handler = manager_api.handler
    cluster_id = await manager_api.create_instance(name="snapshot-complete")
    audit = {"cluster_id": cluster_id, "created_at": utc_now(), "updated_at": utc_now()}
    limit = 9_007_199_254_740_991
    payloads = {
        "content_masking_config": {"enabled": True, "rules": [{"title": "Sample", "pattern": "sample"}]},
        "workspace_quota_policy": {
            "policy_id": "ws", "policy_name": "Workspace", "match_expr": [],
            "limit_bytes": limit,
        },
        "team_quota_policy": {
            "policy_id": "team", "policy_name": "Team", "match_expr": [],
            "max_teams_per_org": 7,
        },
        "team_swarmflow_policy": {
            "policy_id": "flow", "policy_name": "Swarmflow", "match_expr": [],
        },
    }
    for table, values in payloads.items():
        await handler.create(table, {**audit, **values})
    await handler.create("instance_grant", {
        **audit, "subject_type": "org", "subject_id": "snapshot-org", "login_policy": "allow",
    })

    group_path = "/v1/orgs/snapshot-org"
    user_path = "/v1/users/snapshot-user"
    source_group = {"group_id": "snapshot-org", "display_name": "Snapshot Org", "status": "disabled"}
    source_user = {"user_id": "snapshot-user", "username": "snapshot-user",
                   "identity_provider": "local", "status": "disabled"}
    identity = {
        group_path: source_group.copy(), user_path: source_user.copy(),
        f"{group_path}/members": {"users": [{"user_id": "snapshot-user"}]},
    }

    async def request(method, path, _authorization, *, body=None):
        if method == "GET":
            return identity.get(path)
        if path in {"/v1/users/", "/v1/orgs/"}:
            key = "user_id" if path == "/v1/users/" else "group_id"
            assert body is not None
            identity_id = body.get(key)
            assert identity_id
            identity[f"{path}{identity_id}"] = {**body, "status": "active"}
        elif method == "PATCH":
            record = identity.get(path)
            assert record is not None, f"unexpected identity target {path}"
            assert body is not None
            record.update(body)
        elif path == f"{group_path}/members":
            identity[path] = {"users": [{"user_id": user} for user in body["user_ids"]]}
        else:
            pytest.fail(f"unexpected identity request {method} {path}")
        return {}

    monkeypatch.setattr("manager_server.core.import_export.cluster._identity_request", request)
    adapter = ClusterImportExportAdapter()
    context = ImportExportContext(handler)
    exported = await adapter.export(context, cluster_id)
    workbook = load_workbook_data(dump_workbook(exported), expected_resource_type="cluster")
    sheets = _sheet_map(workbook)
    assert sheets["22_OrganizationMembers"].rows == [{"group_id": "snapshot-org", "user_id": "snapshot-user"}]
    assert int(sheets["35_WorkspaceQuotaPolicies"].rows[0]["limit_bytes"]) == limit
    sheets["02_Users"].rows[0]["initial_password"] = "Snapshot-Pass-fixture!"
    identity.clear()
    for table in payloads:
        await handler.delete(table, {"cluster_id": cluster_id})

    quota = sheets["35_WorkspaceQuotaPolicies"].rows[0]
    quota["cluster_id"] = "different-cluster"
    report = await adapter.preflight(context, workbook)
    assert not report["can_import"]
    assert any(action["detail"] == "record must belong to the workbook cluster"
               for action in report["actions"])
    quota["cluster_id"] = cluster_id

    outcome = await adapter.apply(context, workbook)
    assert outcome["created_manager_objects"] == len(payloads)
    assert outcome["pending_sync"] == [cluster_id]
    for table, values in payloads.items():
        row = await handler.get(table, {"cluster_id": cluster_id})
        for key, value in values.items():
            assert getattr(row, key) == value
    assert identity[group_path]["status"] == "disabled"
    assert identity[user_path]["status"] == "disabled"
    assert identity[f"{group_path}/members"]["users"] == [{"user_id": "snapshot-user"}]

    requests = []

    async def gateway_request(cluster, method, path, body):
        requests.append((cluster, method, path, body))
        return {"success_flag": True}

    monkeypatch.setattr("manager_server.core.quota.cluster_sync.gateway_request", gateway_request)
    await sync_quota_policies_to_gateway(handler, cluster_id)
    gateway_policies = {(method, path, body.get("policy_id")) for _, method, path, body in requests}
    assert gateway_policies == {
        ("PUT", "/api/v1/workspace-quota/policies", "ws"),
        ("PUT", "/api/v1/team-quota/policies", "team"),
        ("PUT", "/api/v1/team-swarmflow/policies", "flow"),
    }
    assert next(body for _, _, _, body in requests if body["policy_id"] == "ws")["limit_bytes"] == limit

    report = await adapter.preflight(context, workbook)
    assert report["can_import"] and set(report["summary"]) == {"reuse"}, report["actions"]


@pytest.mark.asyncio
async def test_quota_replay_continues_across_pages_after_rejected_policy(
    manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch,
):
    from sqlalchemy import insert

    from manager_server.core.quota.cluster_sync import sync_quota_policies_to_gateway

    handler = manager_api.handler
    table = handler.get_table("workspace_quota_policy")
    now = utc_now()
    audit = {"cluster_id": "quota-replay", "created_at": now, "updated_at": now}
    rows = []
    for i in range(501):
        rows.append({
            **audit, "policy_id": f"ws-{i}", "policy_name": f"Workspace {i}", "limit_bytes": 1024,
        })
    async with handler.session_factory() as session, session.begin():
        await session.execute(insert(table), rows)
    await handler.create("team_quota_policy", {**audit, "policy_id": "team-next"})

    attempted = []

    async def gateway_request(_cluster, _method, _path, body):
        policy_id = body.get("policy_id")
        attempted.append(policy_id)
        if policy_id == "ws-500":
            raise ValueError("Gateway rejected policy")
        return {"success_flag": True}

    monkeypatch.setattr("manager_server.core.quota.cluster_sync.gateway_request", gateway_request)
    result = await sync_quota_policies_to_gateway(handler, "quota-replay")
    assert attempted[:-1] == [f"ws-{i}" for i in range(500, -1, -1)]
    assert attempted[-1] == "team-next"
    assert result["workspace_quota_policy"] == {"synced": 500, "failed_policy_ids": ["ws-500"]}
    assert result["team_quota_policy"] == {"synced": 1, "failed_policy_ids": []}
