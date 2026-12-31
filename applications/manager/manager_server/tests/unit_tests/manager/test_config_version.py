# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""配置版本管理：版本号、模板/集群草稿发布、下发与绑定。"""

from __future__ import annotations

import pytest

from conftest import ManagerApiHarness
from manager_server.core.config_version.common import (
    check_publish_version,
    compare_config_version,
    next_config_version,
)

pytestmark = pytest.mark.unit


def test_config_version_helpers():
    assert next_config_version([]) == "1.0.0"
    assert next_config_version(["1.0.0", "1.0.9", "1.0.10"]) == "1.0.11"
    assert compare_config_version("1.0.10", "1.0.9") > 0
    assert check_publish_version("1.0.1", ["1.0.0"]) == "1.0.1"
    with pytest.raises(Exception):
        check_publish_version("1.0.0", ["1.0.0"])
    with pytest.raises(Exception):
        check_publish_version("v1", [])


async def _create_agent(h: ManagerApiHarness, name: str = "version-agent") -> str:
    resp = await h.http.post(
        "/api/v1/agent-templates/",
        json={"template_name": name, "template_ref": {}},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["template_id"]


async def _save_agent_draft(h: ManagerApiHarness, template_id: str) -> None:
    saved = await h.http.put(
        f"/api/v1/agent-templates/{template_id}/draft",
        json={},
    )
    assert saved.status_code == 200, saved.text


async def _save_cluster_draft(h: ManagerApiHarness, cluster_id: str) -> None:
    saved = await h.http.put(f"/api/v1/instances/{cluster_id}/config/draft", json={})
    assert saved.status_code == 200, saved.text


@pytest.mark.asyncio
async def test_template_draft_publish_history_and_delete(manager_api: ManagerApiHarness):
    h = manager_api
    template_id = await _create_agent(h)
    base = f"/api/v1/agent-templates/{template_id}"

    empty = await h.http.get(f"{base}/draft")
    assert empty.status_code == 200
    assert empty.json()["data"] is None

    blocked_publish = await h.http.post(f"{base}/versions", json={})
    assert blocked_publish.status_code == 400
    assert "draft is required to publish" in blocked_publish.text

    renamed = await h.http.patch(
        f"{base}",
        json={"template_name": "draft-name"},
    )
    assert renamed.status_code == 200, renamed.text
    saved = await h.http.put(
        f"{base}/draft",
        json={"ref_snapshot": {"template_ref": {}}},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["ref_snapshot"]["template_name"] == "draft-name"

    published = await h.http.post(
        f"{base}/versions",
        json={"description": "first"},
    )
    assert published.status_code == 200, published.text
    body = published.json()["data"]
    assert body["version"] == "1.0.0"
    assert body["ref_snapshot"]["template_name"] == "draft-name"

    draft_after = await h.http.get(f"{base}/draft")
    assert draft_after.json()["data"] is None

    listed = await h.http.get(f"{base}/versions")
    assert listed.json()["data"]["items"][0]["version"] == "1.0.0"

    detail = await h.http.get(f"{base}/versions/1.0.0")
    assert detail.status_code == 200
    assert detail.json()["data"]["description"] == "first"

    no_draft_again = await h.http.post(f"{base}/versions", json={"version": "1.0.2"})
    assert no_draft_again.status_code == 400
    assert "draft is required to publish" in no_draft_again.text

    await _save_agent_draft(h, template_id)
    too_small = await h.http.post(f"{base}/versions", json={"version": "1.0.0"})
    assert too_small.status_code == 400

    second = await h.http.post(f"{base}/versions", json={"version": "1.0.2"})
    assert second.status_code == 200, second.text
    assert second.json()["data"]["version"] == "1.0.2"

    deleted = await h.http.delete(f"{base}/versions/1.0.0")
    assert deleted.status_code == 200, deleted.text
    missing = await h.http.get(f"{base}/versions/1.0.0")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_cluster_publish_deploy_and_effective_delete_guard(
    manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch
):
    h = manager_api
    cluster_id = await h.create_instance()

    blocked_publish = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions", json={}
    )
    assert blocked_publish.status_code == 400
    assert "draft is required to publish" in blocked_publish.text

    async def _noop_runtime(*_args, **_kwargs):
        return {"success_flag": True, "result": None}

    monkeypatch.setattr(
        "manager_server.core.config_version.cluster_version_service.sync_runtime_config",
        _noop_runtime,
    )
    monkeypatch.setattr(
        "manager_server.core.instance_resource.runtime_config_sync.sync_runtime_config",
        _noop_runtime,
    )

    saved = await h.http.put(f"/api/v1/instances/{cluster_id}/config/draft", json={})
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["basic_snapshot"]["cluster_id"] == cluster_id

    published = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions",
        json={"description": "cluster-first"},
    )
    assert published.status_code == 200, published.text
    assert published.json()["data"]["version"] == "1.0.0"
    assert published.json()["data"]["is_effective"] is False

    head = await h.http.get(f"/api/v1/instances/{cluster_id}/config/versions/head")
    assert head.json()["data"]["latest_version"] == "1.0.0"
    assert head.json()["data"]["effective_version"] is None

    deployed = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions/1.0.0/deploy"
    )
    assert deployed.status_code == 200, deployed.text
    assert deployed.json()["data"]["is_effective"] is True

    blocked = await h.http.delete(
        f"/api/v1/instances/{cluster_id}/config/versions/1.0.0"
    )
    assert blocked.status_code == 400

    no_draft_again = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions", json={}
    )
    assert no_draft_again.status_code == 400
    assert "draft is required to publish" in no_draft_again.text

    await _save_cluster_draft(h, cluster_id)
    second = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions", json={}
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"]["version"] == "1.0.1"
    assert second.json()["data"]["is_effective"] is False

    deleted = await h.http.delete(
        f"/api/v1/instances/{cluster_id}/config/versions/1.0.1"
    )
    assert deleted.status_code == 200, deleted.text


@pytest.mark.asyncio
async def test_bind_records_latest_template_version(manager_api: ManagerApiHarness):
    h = manager_api
    cluster_id = await h.create_instance()
    template_id = await _create_agent(h, "bound-agent")
    await _save_agent_draft(h, template_id)
    published = await h.http.post(
        f"/api/v1/agent-templates/{template_id}/versions", json={}
    )
    assert published.status_code == 200, published.text

    created = await h.http.post(
        f"/api/v1/instances/{cluster_id}/agent-resources",
        json={
            "ref_template_id": template_id,
            "match_exprs": [[]],
            "resource_name": "bound-agent",
        },
    )
    assert created.status_code == 200, created.text
    items = created.json()["data"]["items"]
    assert items[0]["ref_version"] == "1.0.0"

    blocked = await h.http.delete(
        f"/api/v1/agent-templates/{template_id}/versions/1.0.0"
    )
    assert blocked.status_code == 400


def _row_field(row: object, key: str) -> object:
    value = getattr(row, key, None)
    if value is None and isinstance(row, dict):
        return row.get(key)
    return value


@pytest.mark.asyncio
async def test_template_catalog_fields_write_live_immediately(manager_api: ManagerApiHarness):
    h = manager_api
    template_id = await _create_agent(h, "live-name")
    patched = await h.http.patch(
        f"/api/v1/agent-templates/{template_id}",
        json={"template_name": "catalog-name", "description": "catalog-desc"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["data"]["template_name"] == "catalog-name"
    assert patched.json()["data"]["description"] == "catalog-desc"

    live = await h.handler.get("agent_template", {"template_id": template_id})
    assert str(_row_field(live, "template_name") or "") == "catalog-name"
    assert _row_field(live, "description") == "catalog-desc"

    draft = await h.http.get(f"/api/v1/agent-templates/{template_id}/draft")
    assert draft.json()["data"] is None

    shown = await h.http.get(f"/api/v1/agent-templates/{template_id}")
    assert shown.json()["data"]["template_name"] == "catalog-name"


@pytest.mark.asyncio
async def test_template_edit_writes_draft_not_live(manager_api: ManagerApiHarness):
    h = manager_api
    template_id = await _create_agent(h, "live-name")
    patched = await h.http.patch(
        f"/api/v1/agent-templates/{template_id}",
        json={"enabled": False},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["data"]["enabled"] is False

    live = await h.handler.get("agent_template", {"template_id": template_id})
    assert bool(_row_field(live, "enabled")) is True

    shown = await h.http.get(f"/api/v1/agent-templates/{template_id}")
    assert shown.json()["data"]["enabled"] is False

    published = await h.http.post(
        f"/api/v1/agent-templates/{template_id}/versions",
        json={"description": "from-draft"},
    )
    assert published.status_code == 200, published.text
    assert published.json()["data"]["ref_snapshot"]["enabled"] is False
    live_after = await h.handler.get("agent_template", {"template_id": template_id})
    assert bool(_row_field(live_after, "enabled")) is False


@pytest.mark.asyncio
async def test_cluster_edit_writes_draft_until_deploy(
    manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch
):
    h = manager_api
    cluster_id = await h.create_instance()
    template_id = await _create_agent(h, "bind-agent")
    await _save_agent_draft(h, template_id)
    published = await h.http.post(
        f"/api/v1/agent-templates/{template_id}/versions", json={}
    )
    assert published.status_code == 200, published.text

    async def _noop_runtime(*_args, **_kwargs):
        return {"success_flag": True, "result": None}

    monkeypatch.setattr(
        "manager_server.core.config_version.cluster_version_service.sync_runtime_config",
        _noop_runtime,
    )
    monkeypatch.setattr(
        "manager_server.core.instance_resource.runtime_config_sync.sync_runtime_config",
        _noop_runtime,
    )

    created = await h.http.post(
        f"/api/v1/instances/{cluster_id}/agent-resources",
        json={
            "ref_template_id": template_id,
            "match_exprs": [[]],
            "resource_name": "draft-bind",
        },
        headers={"X-Manager-Config-Draft": "1"},
    )
    assert created.status_code == 200, created.text

    live_rows = await h.handler.list_records(
        "instance_agent_resource", {"cluster_id": cluster_id}, limit=20, offset=0
    )
    assert live_rows == []

    listed = await h.http.get(
        f"/api/v1/instances/{cluster_id}/agent-resources",
        headers={"X-Manager-Config-Draft": "1"},
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["data"]["total"] == 1

    published_cluster = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions",
        json={"description": "bind-draft"},
    )
    assert published_cluster.status_code == 200, published_cluster.text
    live_after_publish = await h.handler.list_records(
        "instance_agent_resource", {"cluster_id": cluster_id}, limit=20, offset=0
    )
    assert live_after_publish == []

    deployed = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions/1.0.0/deploy"
    )
    assert deployed.status_code == 200, deployed.text
    live_after_deploy = await h.handler.list_records(
        "instance_agent_resource", {"cluster_id": cluster_id}, limit=20, offset=0
    )
    assert len(live_after_deploy) == 1


@pytest.mark.asyncio
async def test_deploy_overlays_pinned_model_templates_with_full_payload(
    manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch
):
    h = manager_api
    cluster_id = await h.create_instance()

    model = await h.http.post(
        "/api/v1/model-templates",
        json={
            "template_name": "pin-model",
            "model_id": "pin-model-id",
            "model_provider": "openai",
            "api_base": "https://example.invalid/v1",
            "api_key": "test-placeholder",
            "model_type": ["default"],
        },
    )
    assert model.status_code == 200, model.text
    model_id = model.json()["data"]["template_id"]

    agent = await h.http.post(
        "/api/v1/agent-templates/",
        json={
            "template_name": "pin-agent",
            "template_ref": {"default_model": [model_id]},
        },
    )
    assert agent.status_code == 200, agent.text
    template_id = agent.json()["data"]["template_id"]
    await _save_agent_draft(h, template_id)
    published = await h.http.post(
        f"/api/v1/agent-templates/{template_id}/versions", json={}
    )
    assert published.status_code == 200, published.text
    frozen = published.json()["data"]["snapshot"]["default_model"][0]
    assert frozen["api_base"] == "https://example.invalid/v1"
    assert frozen["model_provider"] == "openai"
    assert "api_key" not in frozen

    # 兼容已经发布的旧快照：只有展示字段，没有模型必填连接信息。
    version_row = await h.handler.get(
        "resource_template_version",
        {
            "template_type": "agent_template",
            "template_id": template_id,
            "version": "1.0.0",
        },
    )
    await h.handler.update(
        "resource_template_version",
        {"id": version_row.id if hasattr(version_row, "id") else version_row["id"]},
        {
            "snapshot": {
                "default_model": [
                    {
                        "template_id": model_id,
                        "template_name": "pin-model",
                        "description": None,
                        "enabled": True,
                        "data": None,
                        "model_id": "pin-model-id",
                    }
                ]
            }
        },
    )

    async def _noop_runtime(*_args, **_kwargs):
        return {"success_flag": True, "result": None}

    monkeypatch.setattr(
        "manager_server.core.config_version.cluster_version_service.sync_runtime_config",
        _noop_runtime,
    )
    monkeypatch.setattr(
        "manager_server.core.instance_resource.runtime_config_sync.sync_runtime_config",
        _noop_runtime,
    )

    created = await h.http.post(
        f"/api/v1/instances/{cluster_id}/agent-resources",
        json={
            "ref_template_id": template_id,
            "match_exprs": [[]],
            "resource_name": "pin-agent",
            "ref_version": "1.0.0",
        },
    )
    assert created.status_code == 200, created.text
    await _save_cluster_draft(h, cluster_id)
    cluster_published = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions", json={}
    )
    assert cluster_published.status_code == 200, cluster_published.text

    h.gateway_sim.calls.clear()
    deployed = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions/1.0.0/deploy"
    )
    assert deployed.status_code == 200, deployed.text

    model_posts = [
        payload
        for _cluster, method, path, payload in h.gateway_sim.calls
        if method == "POST" and path == "/api/v1/model-templates"
    ]
    assert model_posts, h.gateway_sim.calls
    overlay = next(item for item in model_posts if item.get("template_id") == model_id)
    assert overlay["api_base"] == "https://example.invalid/v1"
    assert overlay["api_key"] == "test-placeholder"
    assert overlay["model_provider"] == "openai"


@pytest.mark.asyncio
async def test_cluster_draft_rejects_duplicate_log_masking_priority(
    manager_api: ManagerApiHarness,
):
    h = manager_api
    cluster_id = await h.create_instance()
    headers = {"X-Manager-Config-Draft": "1"}
    first = await h.http.post(
        f"/api/v1/instances/{cluster_id}/log-masking-rules",
        json={
            "rule_name": "custom-a",
            "pattern": "aaa",
            "replacement": "******",
            "priority": 7,
            "enabled": True,
        },
        headers=headers,
    )
    assert first.status_code == 200, first.text
    second = await h.http.post(
        f"/api/v1/instances/{cluster_id}/log-masking-rules",
        json={
            "rule_name": "custom-b",
            "pattern": "bbb",
            "replacement": "******",
            "priority": 7,
            "enabled": True,
        },
        headers=headers,
    )
    assert second.status_code == 400, second.text
    assert "priority already used by an enabled rule in this cluster" in second.text

    saved = await h.http.put(f"/api/v1/instances/{cluster_id}/config/draft", json={})
    assert saved.status_code == 200, saved.text
    published = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions", json={}
    )
    assert published.status_code == 200, published.text


def _memory_runtime(schema):
    pods = [{
        "pod_name": "memory-0",
        "pod_uid": "memory-0-1",
        "ephemeral": False,
        "apply_state": "waiting",
        "has_existing_vector_index": False,
        "uses_deployment_embedder": True,
        "embedder": {"provider": "openai", "model": "one", "dimension": 128},
    }]
    wire = {"current_release_revision": None, "pods": pods, "expected_replicas": 1}

    async def transport(cid, method, path, payload, **_kwargs):
        _ = cid, method
        if str(path).endswith("dispatch"):
            wire["current_release_revision"] = payload["release_revision"]
            transport.last = payload
        result = dict(
            wire,
            max_existing_revision=wire["current_release_revision"] or 0,
        )
        if str(path).endswith("pods?include_schema=true"):
            result["schema_result"] = {
                "consistent": True,
                "schema": schema,
                "schema_hash": schema["schema_hash"],
            }
        return result

    transport.last = None
    return transport


@pytest.mark.asyncio
async def test_memory_service_follows_cluster_draft_publish_and_deploy(
    manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch
):
    from manager_server.core.application_config import memory_service as ms

    def confirmation(preview):
        keys = ("schema_hash", "template_versions", "impact_hash")
        return {"expected_" + key: preview[key] for key in keys}

    schema = {
        "schema_hash": "fixture",
        "properties": {
            "max_concurrent": {
                "type": "integer",
                "minimum": 1,
                "default": 4,
                "native_path": "memory_api.security.default.params.workload_guard.params.max_concurrent",
                "group": "runtime",
                "display": "basic",
                "pod_override": True,
            }
        },
        "deployment_paths": [],
    }

    h = manager_api
    cluster_id = await h.create_instance()
    transport = _memory_runtime(schema)
    monkeypatch.setattr(ms, "runtime_request", transport)

    async def _noop_runtime(*_args, **_kwargs):
        return {"success_flag": True, "result": None}

    monkeypatch.setattr(
        "manager_server.core.config_version.cluster_version_service.sync_runtime_config",
        _noop_runtime,
    )
    monkeypatch.setattr(
        "manager_server.core.instance_resource.runtime_config_sync.sync_runtime_config",
        _noop_runtime,
    )

    headers = {"X-Manager-Config-Draft": "1"}
    body = {
        "expected_revision": 0,
        "expected_release_revision": 0,
        "spec": {"max_concurrent": 8},
        "dry_run": True,
    }
    preview = await h.http.put(
        f"/api/v1/{cluster_id}/memory-service/profiles/cluster/{cluster_id}",
        json=body,
        headers=headers,
    )
    assert preview.status_code == 200, preview.text
    confirm = dict(body, dry_run=False, **confirmation(preview.json()["data"]))
    saved = await h.http.put(
        f"/api/v1/{cluster_id}/memory-service/profiles/cluster/{cluster_id}",
        json=confirm,
        headers=headers,
    )
    assert saved.status_code == 200, saved.text

    live_profiles = await h.handler.list_records(
        "pod_config_profile", {"cluster_id": cluster_id}, limit=20, offset=0
    )
    live_releases = await h.handler.list_records(
        "pod_config_release", {"cluster_id": cluster_id}, limit=20, offset=0
    )
    assert live_profiles == []
    assert live_releases == []

    drafted = await h.http.get(
        f"/api/v1/{cluster_id}/memory-service/config",
        headers=headers,
    )
    assert drafted.status_code == 200, drafted.text
    assert drafted.json()["data"]["profiles"][0]["spec"]["max_concurrent"] == 8

    live_view = await h.http.get(f"/api/v1/{cluster_id}/memory-service/config")
    assert live_view.status_code == 200, live_view.text
    assert live_view.json()["data"]["profiles"] == []

    published = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions",
        json={"description": "memory-draft"},
    )
    assert published.status_code == 200, published.text
    snapshot = published.json()["data"]["other_config_snapshot"]["memory_service"]
    assert snapshot[0]["spec"]["max_concurrent"] == 8
    still_live = await h.handler.list_records(
        "pod_config_profile", {"cluster_id": cluster_id}, limit=20, offset=0
    )
    assert still_live == []

    deployed = await h.http.post(
        f"/api/v1/instances/{cluster_id}/config/versions/1.0.0/deploy"
    )
    assert deployed.status_code == 200, deployed.text
    after = await h.handler.list_records(
        "pod_config_profile", {"cluster_id": cluster_id}, limit=20, offset=0
    )
    assert len(after) == 1
    releases = await h.handler.list_records(
        "pod_config_release", {"cluster_id": cluster_id}, limit=20, offset=0
    )
    assert len(releases) == 1
