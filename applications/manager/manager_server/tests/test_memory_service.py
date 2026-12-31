# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Two Manager facades, real DB transactions, simulated Runtime transport."""
import asyncio
import json
import os
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
import pytest_asyncio
import yaml
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from openjiuwen_runtime.foundation.db.sqlite_handler import SQLiteHandler
from sqlalchemy.dialects.mysql.mariadb import MariaDBDialect
from sqlalchemy.schema import CreateIndex, CreateTable

from manager_server.core.application_config import memory_service as ms
from manager_server.core.application_config.memory_fields import valid_value
from manager_server.core.application_config.memory_native import parse_memory_config
from manager_server.core.instance.instance_service import apply_health_probe_result
from manager_server.infrastructure.db import get_db_handler
from manager_server.infrastructure.utils import utc_now
from manager_server.models.table_init import init_all_tables
from manager_server.routers.application_config_routers import memory_service_router
from manager_server.routers.auth_guards import get_current_user, require_admin
from manager_server.routers.register import router_register

pytestmark = pytest.mark.asyncio


MEMORY = Path(os.environ.get("AGENT_MEMORY_ROOT", Path(__file__).resolve().parents[5] / "agent-memory"))


def host_schema():
    """Use the sibling source when available. Isolated unit runs simulate a minimal host."""
    source = MEMORY / "jiuwen_memory/config/host_schema.py"
    if source.exists():
        # Load as a package so the host can resolve its bundled YAML via importlib.resources.
        with pytest.MonkeyPatch.context() as env:
            env.syspath_prepend(str(MEMORY))
            return runpy.run_module("jiuwen_memory.config.host_schema")["HOST_CONFIG_SCHEMA"]
    protection = "memory_api.security.default.params."
    retriever = "memory_api.retriever.default.params."
    properties = {
        "max_concurrent": {"native_path": protection + "workload_guard.params.max_concurrent", "default": 4},
        "capacity": {"native_path": protection + "rate_limiter.params.capacity", "default": 30},
        "refill_per_sec": {"native_path": protection + "rate_limiter.params.refill_per_sec", "type": "number"},
        "min_score": {"type": "number", "minimum": 0, "maximum": 1},
        "recall_max": {}, "rerank_max": {}, "over_fetch_factor": {}, "over_fetch_floor": {},
        "memory_types": {"type": "array", "items": {"type": "string", "pattern": r"\S"}},
        "auto_extract": {"native_path": "memory_api.globals.auto_extract", "type": "boolean", "default": True},
        "log_level": {"native_path": "memory_api.logging.level", "type": "string",
                      "enum": ["DEBUG", "INFO", "ERROR"], "default": "INFO"},
        "rerank_enabled": {"native_path": "memory_api.globals.rerank_enabled", "type": "boolean",
                           "apply": "restart_required", "default": True},
    }
    for name, table in ms.TEMPLATES.items():
        properties[name] = {"binding": table, "native_path": "memory_api.globals." + name, "type": "string",
                            "pod_override": table == "model_template",
                            "apply": "hot" if table == "model_template" else "restart_required"}
    for name, meta in properties.items():
        meta.setdefault("type", "integer")
        if meta["type"] == "integer":
            meta.setdefault("minimum", 1)
        meta.setdefault("native_path", retriever + name)
        meta["group"] = "models" if meta.get("binding") else "runtime"
        meta["display"] = "basic" if name in {*ms.TEMPLATES, "max_concurrent", "auto_extract"} else "advanced"
        meta.setdefault("pod_override", True)
    return {"schema_hash": "fixture", "properties": properties, "deployment_paths": [
        protection + "authenticator", "memory_api.markdown_store", "memory_api.kv_store"]}


def confirmation(preview):
    keys = ("schema_hash", "template_versions", "impact_hash")
    return {"expected_" + key: preview[key] for key in keys}


async def submit(service, *args, **kwargs):
    if not kwargs.get("dry_run"):
        preview = await service.edit(ms.MemoryEdit(*args, **kwargs, dry_run=True))
        kwargs.update(confirmation(preview))
    return await service.edit(ms.MemoryEdit(*args, **kwargs))


@pytest_asyncio.fixture(name="service")
async def memory_service(tmp_path, monkeypatch):
    db = SQLiteHandler(str(tmp_path / "test.sqlite"))
    await db.connect()
    await init_all_tables(db)
    now = utc_now()
    await db.create("instance_info", {"cluster_id": "c", "cluster_name": "test", "gateway_host": "gw",
        "runtime_host": "rt", "runtime_status": "online", "created_by": "test", "created_at": now, "updated_at": now})
    template = {"template_name": "example", "model_provider": "openai", "model_id": "one",
                "api_base": "https://example.test", "api_key": "private-key", "enabled": True,
                "created_at": now, "updated_at": now, "parameters": {"dimensions": 128}}
    await db.create("model_template", dict(template, template_id="m", model_type=["chat"]))
    await db.create("embedding_template", dict(template, template_id="e"))
    pods = [{"pod_name": name, "pod_uid": name + "-1", "ephemeral": name == "tmp", "apply_state": "waiting",
             "has_existing_vector_index": False, "uses_deployment_embedder": True,
             "embedder": {"provider": "openai", "model": "one", "dimension": 128}}
            for name in ("a", "b", "tmp")]
    wire = {"current_release_revision": None, "pods": pods, "expected_replicas": 3}

    async def transport(cid, method, path, payload, **kwargs):
        transport.calls.append((method, path))
        if path.endswith("dispatch"):
            wire["current_release_revision"] = payload["release_revision"]
            transport.last = payload
        result = dict(wire, max_existing_revision=max(
            [wire["current_release_revision"] or 0] + [p.get("accepted_release_revision", 0) for p in pods]))
        if path.endswith("pods?include_schema=true"):
            result["schema_result"] = ({"consistent": False, "reason": transport.reason} if transport.reason else
                                       {"consistent": True, "schema": transport.schema,
                                        "schema_hash": transport.schema["schema_hash"]})
        return result

    transport.schema, transport.reason, transport.calls = host_schema(), None, []
    monkeypatch.setattr(ms, "runtime_request", transport)
    try:
        yield ms.MemoryService(db), wire
    finally:
        await db.disconnect()


async def test_mariadb_short_unique_indexes(service):
    svc, _ = service
    assert "snapshot_hash" not in svc.r.c
    dialect = MariaDBDialect()
    for table in (svc.p, svc.r):
        assert "CREATE TABLE" in str(CreateTable(table).compile(dialect=dialect))
        index = next(idx for idx in table.indexes if idx.name == "uq_" + table.name)
        ddl = str(CreateIndex(index).compile(dialect=dialect))
        assert index.unique and len(index.name) <= 64 and index.name in ddl


async def test_mariadb_template_update_advances_second_precision_timestamp(service):
    svc, _ = service
    dialect = MariaDBDialect()
    table = svc.db.get_table("model_template")
    stmt = ms.template_update(table, table.c.template_id == "m", {"enabled": False}, dialect.name)
    sql = str(stmt.compile(dialect=dialect)).replace("`", "").lower()
    assert "update model_template set" in sql
    assert "updated_at=greatest(" in sql and "date_add(model_template.updated_at, interval 1 second))" in sql
    assert "where model_template.template_id =" in sql


async def test_admin_rollout_restart_and_live_status(service, monkeypatch):
    svc, wire = service

    def database():
        return svc.db

    def reader():
        return SimpleNamespace(user_id="reader")

    def admin():
        return SimpleNamespace(user_id="admin")

    app = FastAPI()
    router_register(app)
    app.dependency_overrides[get_db_handler] = database
    app.dependency_overrides[get_current_user] = reader
    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://manager/api/v1/c/memory-service/") as client:
        assert (await client.post("rollout-restart")).status_code == 403
        assert not ms.runtime_request.calls
        app.dependency_overrides[require_admin] = admin
        for rolling in (True, False):
            wire["rollout_in_progress"] = rolling
            assert (await client.get("config")).json()["data"]["rollout_in_progress"] is rolling

        result = {"workload_kind": "Deployment", "restarted_at": "2026-12-24T08:00:00Z", "restarting": True}
        runtime = AsyncMock(return_value=result)
        monkeypatch.setattr(ms, "runtime_request", runtime)
        for name in ("bad_name", "A", "a..b", "a.-b", "-invalid", "invalid-", "a%2Fb", "a" * 254):
            response = await client.post(f"pods/{name}/restart")
            assert response.status_code == 400 and response.json()["detail"] == "INVALID_POD_NAME"
        runtime.assert_not_awaited()
        response = await client.post("rollout-restart")
        assert response.status_code == 200 and response.json()["data"] == result
        runtime.assert_awaited_once_with("c", "POST", "/api/v1/config-plane/rollout-restart", None, handler=svc.db)

        for path, status, detail in (
            ("rollout-restart", 409, "ROLLOUT_IN_PROGRESS"),
            ("pods/a/restart", 409, "ROLLOUT_IN_PROGRESS"),
            ("pods/b/restart", 409, "POD_BUSY"),
            ("pods/agent-memory-0.ns/restart", 409, "POD_CHANGED"),
            ("pods/a/restart", 404, "UNKNOWN_POD"),
            ("rollout-restart", 404, "WORKLOAD_NOT_FOUND"),
        ):
            runtime.side_effect = ValueError(detail)
            response = await client.post(path)
            assert response.status_code == status and response.json()["detail"] == detail


async def test_config_checks_cluster_before_inspection_and_handles_null_schema(service, monkeypatch):
    svc, wire = service
    runtime = AsyncMock(return_value=dict(wire, schema_result=None))
    monkeypatch.setattr(ms, "runtime_request", runtime)
    for release_id in (None, "release"):
        with pytest.raises(HTTPException, match="CLUSTER_NOT_FOUND") as exc:
            await svc.config("missing", ms.MemoryConfigQuery(release_id=release_id))
        assert exc.value.status_code == 404
    runtime.assert_not_awaited()
    result = await svc.config("c", ms.MemoryConfigQuery(include_fields=True))
    assert result["online"] and not result["publish_allowed"]
    assert result["schema_reason"] == "schema_unavailable" and result["schema"] is None


@pytest.fixture(name="memory_app")
def memory_app_fixture(service):
    svc, _ = service

    def database():
        return svc.db

    def admin():
        return SimpleNamespace(user_id="alice")

    app = FastAPI()
    app.include_router(memory_service_router, prefix="/api/v1")
    app.dependency_overrides[get_db_handler] = database
    app.dependency_overrides[require_admin] = admin
    app.dependency_overrides[get_current_user] = admin
    return app


async def test_missing_cluster_rejects_memory_requests_before_runtime(memory_app):
    async with AsyncClient(transport=ASGITransport(app=memory_app), base_url="http://manager/api/v1/") as client:
        parsed = await client.post("clusters/missing/memory-service/config/parse", json={"content": "memory_api: {}"})
        edited = await client.put("missing/memory-service/profiles/cluster/missing",
                                  json={"expected_revision": 0, "spec": {}, "dry_run": True})
        config = await client.get("missing/memory-service/config")
        deleted = await client.delete("missing/memory-service/profiles/pod/a?expected_revision=0")
        rollback = await client.post("missing/memory-service/rollback", json={"release_id": "r"})
        pod = await client.post("missing/memory-service/pods/a/restart")
        rollout = await client.post("missing/memory-service/rollout-restart")
        for response in (parsed, edited, config, deleted, rollback, pod, rollout):
            assert response.status_code == 404 and response.json()["detail"] == "CLUSTER_NOT_FOUND"
    assert not ms.runtime_request.calls


async def test_delete_rejects_negative_revision_before_runtime(memory_app):
    async with AsyncClient(transport=ASGITransport(app=memory_app), base_url="http://manager/api/v1/") as client:
        response = await client.delete("c/memory-service/profiles/pod/a?expected_revision=-1")
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "expected_revision"]
    assert not ms.runtime_request.calls


async def test_cas_history_and_scope(service, memory_app):
    svc, _ = service
    app = memory_app
    async with AsyncClient(transport=ASGITransport(app=app),
                           base_url="http://manager/api/v1/c/memory-service/") as client:
        body = {"expected_revision": 0, "expected_release_revision": 0,
                "spec": {"max_concurrent": 4, "llm_template_id": "m"}}
        empty = await client.put("profiles/pod/a", json=dict(body, spec={}, dry_run=True))
        assert empty.status_code == 400 and empty.json()["detail"] == "INVALID_POD_OVERRIDE"
        initial = (await client.put("profiles/cluster/c", json=dict(body, dry_run=True))).json()["data"]
        assert (await client.put("profiles/cluster/c", json=body)).status_code == 409
        body.update(confirmation(initial))
        assert (await client.get("config")).json()["data"]["release_revision"] == 0
        missing = dict(body)
        del missing["expected_release_revision"]
        assert (await client.put("profiles/cluster/c", json=missing)).status_code == 409
        assert (await client.put("profiles/cluster/c", json=body)).is_success
        assert (await client.put("profiles/cluster/c", json=body)).status_code == 409
        for spec in ({"api_key": "private-key"}, {"rerank_enabled": False}, {"embedder_template_id": "e"}):
            invalid = dict(body, spec=spec, pod_uid="tmp-1")
            assert (await client.put("profiles/pod/tmp", json=invalid)).status_code == 400
        # Concurrent previews at R1 cannot both be committed. Retry the loser on R2.
        edits = [("a", 32), ("b", 6)]
        results = await asyncio.gather(*(submit(ms.MemoryService(svc.db),
            "c", "pod", p, 0, p, patch={"max_concurrent": n}, expected_release=1)
            for p, n in edits), return_exceptions=True)
        conflicts = [i for i, r in enumerate(results) if isinstance(r, HTTPException)]
        assert len(conflicts) == 1 and results[conflicts[0]].status_code == 409
        p, n = edits[conflicts[0]]
        await submit(svc, "c", "pod", p, 0, p, patch={"max_concurrent": n}, expected_release=2)
        state = (await client.get("config?limit=3")).json()["data"]
        assert "private-key" not in json.dumps(state)
        assert state["release_revision"] == 3 and len(state["profiles"]) == 3
        assert state["releases"][1]["status"] == "superseded"
        rid = state["releases"][0]["release_id"]
        a = state["profiles"][1]
        change = {"expected_revision": 1, "spec": {"max_concurrent": 8, "llm_template_id": "m"}}
        preview = (await client.put("profiles/cluster/c", json=dict(change, dry_run=True))).json()["data"]
        assert preview["counts"] == {"hot": 1, "unchanged": 2, "restart_required": 0}
        assert [p["pod_name"] for p in preview["pods"] if p["masked_fields"]] == ["a", "b"]
        assert preview["templates"][0]["model"] == "one" and "private-key" not in str(preview)
        delete = f"profiles/pod/a?expected_revision={a['revision']}"
        removal = (await client.delete(delete + "&dry_run=true")).json()["data"]
        assert removal["counts"]["hot"] == 1
        versions = confirmation(removal)
        versions["expected_template_versions"] = json.dumps(versions["expected_template_versions"])
        assert (await client.delete(delete)).status_code == 409
        stale_delete = "profiles/pod/a?expected_revision=0&expected_release_revision=3"
        assert (await client.delete(stale_delete)).status_code == 409
        assert (await client.delete(delete + "&expected_release_revision=2")).status_code == 409
        assert (await client.delete(delete + "&expected_release_revision=3&" + urlencode(versions))).is_success
        change.update(confirmation(preview), expected_release_revision=preview["release_revision"])
        assert (await client.put("profiles/cluster/c", json=change)).status_code == 409
        await submit(svc, "c", "pod", "b", state["profiles"][2]["revision"], "bob",
                       patch={"capacity": 10}, expected_release=4)
        history = (await client.get("config?release_id=" + rid)).json()["data"]["history"]
        restore = dict(body, spec=history[1]["spec"], expected_release_revision=5)
        prior = (await client.put("profiles/pod/a", json=dict(restore, dry_run=True))).json()["data"]
        assert (await client.put("profiles/pod/a", json=dict(restore, **confirmation(prior)))).is_success
        assert (await svc.config("c", ms.MemoryConfigQuery(limit=1)))["profiles"][2]["spec"] == {"capacity": 10}
        data = (await client.post("rollback", json={"release_id": rid, "dry_run": True})).json()["data"]
        assert data["release_revision"] == 6 and data["diff"][0]["target_key"] == "b"
        assert (await client.post("rollback", json={"release_id": rid})).status_code == 409
        for expected, code in [(3, 409), (6, 200)]:
            payload = {"release_id": rid, "expected_release_revision": expected, **confirmation(data)}
            resp = await client.post("rollback", json=payload)
            assert resp.status_code == code
        assert (await svc.config("c", ms.MemoryConfigQuery(limit=1)))["profiles"][2]["spec"]["max_concurrent"] == 6


async def test_template_cascade_and_online_repair(service, monkeypatch):
    svc, wire = service
    await submit(svc, "c", "cluster", "c", 0, "alice", expected_release=0,
                   patch={"llm_template_id": "m", "embedder_template_id": "e"})
    for patch in ({"model_id": "other"}, {"enabled": False}, {"parameters": {"dimensions": 16}}):
        with pytest.raises(HTTPException) as error:
            await svc.mutate_template("embedder_template_id", "e", patch)
        assert error.value.status_code == 422
    with pytest.raises(HTTPException) as error:
        await svc.mutate_template("llm_template_id", "m", None)
    assert error.value.detail["references"][0]["target_key"] == "c"
    with monkeypatch.context() as mp:
        async def crash(*args, **kwargs):
            raise InterruptedError
        mp.setattr(svc, "sync", crash)
        with pytest.raises(InterruptedError):
            await svc.mutate_template("llm_template_id", "m", {"enabled": False})
    for revision in (1, None):
        wire["current_release_revision"] = revision
        await apply_health_probe_result(svc.db, cluster_id="c", service_type="runtime", alive=True)
        assert wire["current_release_revision"] == 2
        assert ms.runtime_request.last["profiles"][0]["spec"]["llm"]["enabled"] is False
    for index, pod in enumerate(wire["pods"]):
        rev = 2 if index else 1
        pod.update(apply_state="synced", accepted_release_revision=rev, applied_release_revision=rev)
    assert (await svc.sync("c"))["status"] == "applying"
    wire["pods"][0].update(pod_uid="new", accepted_release_revision=2, applied_release_revision=2)
    assert (await svc.sync("c"))["status"] == "succeeded"
    rid = (await svc.config("c", ms.MemoryConfigQuery(limit=2)))["releases"][1]["release_id"]
    with pytest.raises(HTTPException, match="TEMPLATE_DISABLED"):
        await submit(svc, "c", "cluster", "c", None, "alice", rollback=rid, expected_release=2)


async def test_purged_release_supersedes_dispatch_during_heartbeat(service, monkeypatch):
    svc, _ = service
    await submit(svc, "c", "cluster", "c", 0, "alice", patch={}, expected_release=0)
    async with svc.db.session_factory() as session:
        latest = await svc.latest(session, "c")

    async def purge_during_probe(*args, **kwargs):
        await svc.db.delete("pod_config_release", {"cluster_id": "c"})
        return {"current_release_revision": None}

    runtime = AsyncMock(side_effect=purge_during_probe)
    monkeypatch.setattr(ms, "runtime_request", runtime)
    assert await apply_health_probe_result(svc.db, cluster_id="c", service_type="runtime", alive=True)
    with pytest.raises(HTTPException, match="SUPERSEDED") as error:
        await svc.dispatch("c", latest)
    assert error.value.status_code == 409
    runtime.assert_awaited_once_with("c", "GET", "/api/v1/config-plane/pods", None, handler=svc.db)


async def test_orphan_profile_does_not_block_template_update_or_delete(service):
    svc, _ = service
    await submit(svc, "c", "cluster", "c", 0, "alice", patch={"llm_template_id": "m"}, expected_release=0)
    await svc.db.delete("instance_info", {"cluster_id": "c"})
    ms.runtime_request.calls.clear()
    assert await ms.template_references(svc.db, "llm_template_id", {}) == {}
    updated = await svc.mutate_template("llm_template_id", "m", {"model_id": "new"})
    assert updated.model_id == "new"
    await svc.preflight("llm_template_id", "m")
    assert await svc.mutate_template("llm_template_id", "m", None)
    assert not ms.runtime_request.calls


async def test_template_update_skips_cluster_removed_before_lock(service, monkeypatch):
    svc, wire = service
    now = utc_now()
    await svc.db.create("instance_info", {"cluster_id": "b", "cluster_name": "removed", "gateway_host": "gw",
                        "runtime_host": "rt", "created_by": "test", "created_at": now, "updated_at": now})
    for cid in ("b", "c"):
        wire["current_release_revision"] = None
        await submit(svc, cid, "cluster", cid, 0, "alice", patch={"llm_template_id": "m"}, expected_release=0)
    locked = svc.locked

    async def remove_before_lock(session, cid):
        if cid == "b":
            instances = svc.db.get_table("instance_info")
            await session.execute(instances.delete().where(instances.c.cluster_id == cid))
        return await locked(session, cid)

    monkeypatch.setattr(svc, "locked", remove_before_lock)
    ms.runtime_request.calls.clear()
    updated = await svc.mutate_template("llm_template_id", "m", {"model_id": "new"})
    assert updated.model_id == "new"
    assert ms.runtime_request.calls == [("POST", "/api/v1/config-plane/dispatch")]
    async with svc.db.session_factory() as session:
        assert (await svc.latest(session, "b")).release_revision == 1
        assert (await svc.latest(session, "c")).release_revision == 2


async def test_reference_race_and_uid_expiry(service):
    svc, wire = service
    await submit(svc, "c", "cluster", "c", 0, "alice", patch={}, expected_release=0)
    await submit(svc, "c", "pod", "tmp", 0, "alice", uid="tmp-1", expected_release=1, patch={"capacity": 8})
    wire["pods"][-1]["pod_uid"] = "tmp-2"
    await svc.sync("c")
    assert len((await svc.config("c"))["profiles"]) == 1
    bind, disable = await asyncio.gather(
        submit(svc, "c", "pod", "a", 0, "alice", expected_release=3, patch={"llm_template_id": "m"}),
        ms.MemoryService(svc.db).mutate_template("llm_template_id", "m", {"enabled": False}),
        return_exceptions=True)
    assert disable.enabled is False
    if isinstance(bind, Exception):
        assert isinstance(bind, HTTPException) and bind.detail in {"TEMPLATE_DISABLED", "REVISION_CONFLICT"}
    else:
        assert ms.runtime_request.last["profiles"][1]["spec"]["llm"]["enabled"] is False


async def test_template_service_counts_and_current_release(service):
    from manager_server.core.template.embedding_template import EmbeddingTemplateService
    from manager_server.core.template.model_template import ModelTemplateService

    svc, _ = service
    await submit(svc, "c", "cluster", "c", 0, "alice", expected_release=0,
                   patch={"llm_template_id": "m", "embedder_template_id": "e"})
    for resource, tid in [(ModelTemplateService(svc.db), "m"), (EmbeddingTemplateService(svc.db), "e")]:
        item = await resource.get(tid)
        assert item.reference_count == 1
        assert item.memory_references == [{"cluster_id": "c", "cluster_name": "test",
                                           "target_type": "cluster", "target_key": "c"}]
        with pytest.raises(HTTPException, match="MEMORY_TEMPLATE_IN_USE"):
            await resource.delete(tid)
    changed, edit = await asyncio.gather(
        svc.mutate_template("llm_template_id", "m", {"model_id": "new"}),
        submit(ms.MemoryService(svc.db), "c", "pod", "a", 0, "alice", expected_release=1,
                                      patch={"max_concurrent": 32}), return_exceptions=True)
    assert changed.model_id == "new"
    if isinstance(edit, HTTPException):
        assert edit.detail == "REVISION_CONFLICT"
        await submit(svc, "c", "pod", "a", 0, "alice", expected_release=2, patch={"max_concurrent": 32})
    state = await svc.config("c", ms.MemoryConfigQuery(limit=3))
    assert state["release_revision"] == 3
    assert state["profiles"][1]["spec"] == {"max_concurrent": 32}
    assert ms.runtime_request.last["profiles"][0]["spec"]["llm"]["model"] == "new"


@pytest.mark.parametrize("endpoint", [
    "https://example.test/v1?api-version=2024-10-21", "https://example.test/v1#route",
    "https://user:pass@example.test/v1", "https://example.test:65536/v1", "https://[invalid/v1",
    "file:///local", "https:///v1",
])
async def test_llm_address_rejected_only_for_memory_bindings(service, endpoint):
    svc, _ = service
    args = ("c", "cluster", "c", 0, "alice")
    patch = {"llm_template_id": "m"}
    preview = await svc.edit(ms.MemoryEdit(*args, patch=patch, dry_run=True))
    await svc.mutate_template("llm_template_id", "m", {"api_base": endpoint})
    for options in ({"dry_run": True}, {"expected_release": 0, **confirmation(preview)}):
        with pytest.raises(HTTPException, match="UNSUPPORTED_LLM_TEMPLATE") as error:
            await svc.edit(ms.MemoryEdit(*args, patch=patch, **options))
        assert error.value.status_code == 422
    assert not (await svc.config("c", ms.MemoryConfigQuery(limit=1)))["releases"]
    assert all(method == "GET" for method, _ in ms.runtime_request.calls)


@pytest.mark.parametrize("enabled", [True, False])
async def test_bad_historical_endpoint_does_not_block_unbinding(service, enabled):
    svc, _ = service
    binding = {"llm_template_id": "m"}
    await submit(svc, "c", "cluster", "c", 0, "a", patch=binding, expected_release=0)
    # Simulate a legacy binding which predates endpoint validation.
    await svc.db.update("model_template", {"template_id": "m"},
                        {"api_base": "http://user:secret@[bad", "enabled": enabled})
    args = ("c", "cluster", "c", 1, "a")
    if not enabled:
        preview = await submit(svc, *args, patch={**binding, "capacity": 5}, dry_run=True)
        assert preview["templates"][0]["endpoint"] == ""
    preview = await submit(svc, *args, patch={}, dry_run=True)
    assert preview["templates"][0]["endpoint"] == "" and "secret" not in json.dumps(preview)
    await submit(svc, *args, patch={}, expected_release=1)
    assert (await svc.config("c"))["profiles"][0]["spec"] == {}


async def test_bound_llm_address_checked_before_gateway_and_release(service, monkeypatch):
    from manager_server.core.template import model_template
    from manager_server.schemas.template_schemas import ModelTemplateUpdateBody

    svc, _ = service
    await submit(svc, "c", "cluster", "c", 0, "a", patch={"llm_template_id": "m"}, expected_release=0)
    push = AsyncMock()
    monkeypatch.setattr(model_template, "update_template_on_referencing_gateways", push)
    change = {"api_base": "https://example.test/v1?api-version=2024-10-21"}
    with pytest.raises(HTTPException, match="UNSUPPORTED_LLM_TEMPLATE"):
        await model_template.ModelTemplateService(svc.db).update("m", ModelTemplateUpdateBody(**change))
    push.assert_not_awaited()
    with pytest.raises(HTTPException, match="UNSUPPORTED_LLM_TEMPLATE"):
        await svc.mutate_template("llm_template_id", "m", change)
    assert (await svc.config("c"))["release_revision"] == 1
    assert (await svc.db.get("model_template", {"template_id": "m"})).api_base == "https://example.test"


async def test_preview_follows_each_pods_applied_revision_across_releases(service):
    svc, wire = service
    args = ("c", "cluster", "c")
    await submit(svc, *args, 0, "a", patch={}, expected_release=0)
    for pod in wire["pods"]:
        pod.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    disabled = {"rerank_enabled": False}
    await submit(svc, *args, 1, "a", patch={}, advanced=disabled, expected_release=1)
    a, b, tmp = wire["pods"]
    a.update(accepted_release_revision=2, apply_state="restart_required", restart_required_fields=["rerank_enabled"])
    b.update(accepted_release_revision=2, applied_release_revision=2)
    tmp.update(apply_state="waiting", accepted_release_revision=0, applied_release_revision=0)
    options = {"patch": {"max_concurrent": 9}, "advanced": disabled}
    preview = await svc.edit(ms.MemoryEdit(*args, 2, "a", **options, dry_run=True))
    assert [p["apply"] for p in preview["pods"]] == ["restart_required", "hot", "hot"]
    assert preview["pods"][0]["restart_required_fields"] == ["rerank_enabled"]
    await svc.edit(ms.MemoryEdit(*args, 2, "a", **options, expected_release=2, **confirmation(preview)))
    a.update(accepted_release_revision=3)
    b.update(accepted_release_revision=3, applied_release_revision=3)
    revert = await svc.edit(ms.MemoryEdit(*args, 3, "a", patch={"max_concurrent": 9}, dry_run=True))
    assert [p["apply"] for p in revert["pods"]] == ["hot", "restart_unknown", "hot"]
    assert not revert["pods"][0]["restart_required_fields"]
    a.update(applied_release_revision=0)
    unknown = await svc.edit(ms.MemoryEdit(*args, 3, "a", patch={}, dry_run=True))
    assert unknown["pods"][0]["apply"] == "restart_unknown"
    assert unknown["counts"]["restart_unknown"] == 2
    with pytest.raises(HTTPException, match="REVISION_CONFLICT"):
        await svc.edit(ms.MemoryEdit(*args, 3, "a", patch={"max_concurrent": 9},
                                     expected_release=3, **confirmation(revert)))


async def test_takeover_distinguishes_running_from_first_start(service):
    svc, wire = service
    running, waiting, _ = wire["pods"]
    model = {"provider": "openai", "model": "one", "dimension": 128}
    running.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1,
                   embedder=model, uses_deployment_embedder=True)
    waiting.update(accepted_release_revision=1, applied_release_revision=0,
                   embedder=model, uses_deployment_embedder=True)
    preview = await svc.edit(ms.MemoryEdit("c", "cluster", "c", 0, "a", patch={}, dry_run=True))
    assert preview["release_revision"] == 1
    assert [p["apply"] for p in preview["pods"]] == ["restart_unknown", "hot", "hot"]
    assert preview["counts"]["restart_unknown"] == 1


@pytest.mark.parametrize("enabled", [True, False])
async def test_inherited_restart_setting_may_differ_from_schema_default(service, enabled):
    svc, wire = service
    args = ("c", "cluster", "c")
    await submit(svc, *args, 0, "a", patch={}, expected_release=0)
    pod = wire["pods"][0]
    pod.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    spec = {"capacity": 8, "rerank_enabled": enabled}
    preview = await svc.edit(ms.MemoryEdit(*args, 1, "a", patch=spec, dry_run=True))
    assert preview["pods"][0]["apply"] == "restart_unknown"
    assert preview["pods"][0]["fields"] == ["capacity", "rerank_enabled"]
    await svc.edit(ms.MemoryEdit(*args, 1, "a", patch=spec, expected_release=1, **confirmation(preview)))
    pod.update(accepted_release_revision=2, applied_release_revision=2)
    reset = await svc.edit(ms.MemoryEdit(*args, 2, "a", patch={}, dry_run=True))
    assert reset["pods"][0]["apply"] == "restart_unknown"
    changed = await svc.edit(ms.MemoryEdit(*args, 2, "a", patch={"rerank_enabled": not enabled}, dry_run=True))
    assert changed["pods"][0]["restart_required_fields"] == ["rerank_enabled"]


async def test_missed_revert_compares_against_applied_revision(service):
    svc, wire = service
    args = ("c", "cluster", "c")
    for revision, patch in enumerate([{}, {"rerank_enabled": False}, {}]):
        await submit(svc, *args, revision, "a", patch=patch, expected_release=revision)
    pod = wire["pods"][0]
    pod.update(apply_state="apply_failed", accepted_release_revision=2, applied_release_revision=1,
               restart_required_fields=["rerank_enabled"])
    preview = await svc.edit(ms.MemoryEdit(*args, 3, "a", patch={"capacity": 8}, dry_run=True))
    assert preview["pods"][0]["apply"] == "hot"
    assert not preview["pods"][0]["restart_required_fields"]
    retry = await svc.edit(ms.MemoryEdit(*args, 3, "a", patch={"rerank_enabled": False}, dry_run=True))
    assert retry["pods"][0]["apply"] == "restart_unknown"


async def test_embedding_credentials_cannot_be_reconstructed_from_historical_template_ids(service):
    svc, wire = service
    await submit(svc, "c", "cluster", "c", 0, "a", expected_release=0, patch={"embedder_template_id": "e"})
    await svc.mutate_template("embedder_template_id", "e", {"api_key": "rotated"})
    wire["pods"][0].update(apply_state="restart_required", accepted_release_revision=2,
                           applied_release_revision=1, restart_required_fields=["embedder.api_key"])
    preview = await svc.edit(ms.MemoryEdit("c", "cluster", "c", 1, "a", dry_run=True,
                                           patch={"embedder_template_id": "e", "capacity": 8}))
    assert preview["pods"][0]["restart_required_fields"] == ["embedder.api_key"]


@pytest.mark.parametrize("initially_bound", [True, False])
async def test_missed_embedding_binding_change_uses_applied_profile(service, initially_bound):
    svc, wire = service
    args = ("c", "cluster", "c")
    binding = {"embedder_template_id": "e"}
    initial, desired = (binding, {}) if initially_bound else ({}, binding)
    await submit(svc, *args, 0, "a", patch=initial, expected_release=0)
    for pod in wire["pods"]:
        pod.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    await submit(svc, *args, 1, "a", patch=desired, expected_release=1)
    missed, pending, current = wire["pods"]
    missed.update(apply_state="apply_failed")
    pending.update(apply_state="restart_required", accepted_release_revision=2, restart_required_fields=["embedder"])
    current.update(accepted_release_revision=2, applied_release_revision=2)
    preview = await svc.edit(ms.MemoryEdit(*args, 2, "a", patch={**desired, "capacity": 8}, dry_run=True))
    assert [p["apply"] for p in preview["pods"]] == ["restart_required", "restart_required", "hot"]
    assert preview["pods"][0]["restart_required_fields"] == ["embedder"]
    revert = await svc.edit(ms.MemoryEdit(*args, 2, "a", patch={**initial, "capacity": 8}, dry_run=True))
    assert revert["pods"][0]["apply"] == ("restart_unknown" if initially_bound else "hot")


async def test_preview_after_missed_embedding_template_update(service):
    svc, wire = service
    binding = {"embedder_template_id": "e", "rerank_enabled": True}
    await submit(svc, "c", "cluster", "c", 0, "a", patch=binding, expected_release=0)
    missed, current, waiting = wire["pods"]
    missed.update(apply_state="unreachable")
    await svc.mutate_template("embedder_template_id", "e", {"api_base": "https://updated.test/v1"})
    missed.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    current.update(apply_state="synced", accepted_release_revision=2, applied_release_revision=2)
    waiting.update(accepted_release_revision=1, applied_release_revision=0)
    change = {"patch": {**binding, "capacity": 8}}
    preview = await svc.edit(ms.MemoryEdit("c", "cluster", "c", 1, "a", **change, dry_run=True))
    assert preview["release_revision"] == 2
    assert [p["apply"] for p in preview["pods"]] == ["restart_unknown", "hot", "hot"]
    assert preview["counts"]["restart_unknown"] == 1
    assert preview["pods"][0]["restart_required_fields"] == []
    mixed = await svc.edit(ms.MemoryEdit("c", "cluster", "c", 1, "a", dry_run=True,
                                         patch={**change["patch"], "rerank_enabled": False}))
    assert mixed["pods"][0]["apply"] == "restart_required"
    assert mixed["pods"][0]["restart_required_fields"] == ["rerank_enabled"]
    missed.update(accepted_release_revision=2, applied_release_revision=2)
    edit_req = ms.MemoryEdit("c", "cluster", "c", 1, "a", **change, expected_release=2, **confirmation(preview))
    with pytest.raises(HTTPException, match="REVISION_CONFLICT"):
        await svc.edit(edit_req)


async def test_embedding_driver_is_independent_of_llm_and_vector_identity(service):
    svc, _ = service
    template = {"model_provider": "DashScope", "api_base": "https://example.test/compatible-mode/v1"}
    await svc.mutate_template("llm_template_id", "m", template)
    await svc.mutate_template("embedder_template_id", "e", template)
    await submit(svc, "c", "cluster", "c", 0, "alice", expected_release=0,
                 patch={"llm_template_id": "m", "embedder_template_id": "e"})
    spec = ms.runtime_request.last["profiles"][0]["spec"]
    assert spec["llm"]["target"] == "dashscope"
    assert spec["embedder"]["target"] == "openai"
    assert spec["embedder"]["provider"] == "dashscope"
    with pytest.raises(HTTPException, match="UNSUPPORTED_EMBEDDER_TEMPLATE"):
        await svc.mutate_template("embedder_template_id", "e", {"api_base": "https://example.test/api/v1"})
    bad_url = {"api_base": "https://example.test:abc/compatible-mode/v1"}
    with pytest.raises(HTTPException, match="UNSUPPORTED_EMBEDDER_TEMPLATE"):
        await svc.mutate_template("embedder_template_id", "e", bad_url)
    assert (await svc.config("c"))["release_revision"] == 1


@pytest.mark.parametrize("changes", [
    {"model_provider": "anthropic"},
    {"model_provider": "dashscope", "api_base": "https://example.test/api/v1"},
    {"api_base": "https://user:pass@example.test/v1"},
    {"api_base": "https://example.test:abc/v1"},
    {"api_base": "https://example.test:65536/v1"},
    {"api_base": "https://[invalid/v1"},
])
async def test_invalid_embedder_rejected_before_first_release(service, changes):
    svc, _ = service
    await svc.mutate_template("embedder_template_id", "e", changes)
    edit_req = ms.MemoryEdit("c", "cluster", "c", 0, "alice", patch={"embedder_template_id": "e"}, dry_run=True)
    with pytest.raises(HTTPException, match="UNSUPPORTED_EMBEDDER_TEMPLATE") as error:
        await svc.edit(edit_req)
    assert error.value.status_code == 422
    state = await svc.config("c", ms.MemoryConfigQuery(limit=1))
    assert not state["releases"] and not state["profiles"]
    assert all(method == "GET" for method, _ in ms.runtime_request.calls)


async def test_first_release_requires_known_deployment_embedder_or_valid_binding(service):
    svc, wire = service
    args = ("c", "cluster", "c", 0, "alice")
    preview = await svc.edit(ms.MemoryEdit(*args, patch={}, dry_run=True))
    peer = wire["pods"][1]
    for override in ({"uses_deployment_embedder": False}, {"embedder": dict(peer["embedder"], model="different")}):
        with pytest.raises(HTTPException, match=ms.REINDEX):
            ms.check_baseline(dict(wire, pods=[wire["pods"][0], dict(peer, **override)], expected_replicas=2), None)
    wire["pods"][0].update(embedder=None, uses_deployment_embedder=False,
                           accepted_release_revision=0, applied_release_revision=0)
    for options in ({"dry_run": True}, dict(expected_release=0, **confirmation(preview))):
        with pytest.raises(HTTPException, match="MEMORY_BASELINE_UNKNOWN") as error:
            await svc.edit(ms.MemoryEdit(*args, patch={}, **options))
        assert error.value.status_code == 422
    state = await svc.config("c", ms.MemoryConfigQuery(limit=1))
    assert not state["profiles"] and not state["releases"]
    assert wire["current_release_revision"] is None
    result = await submit(svc, *args, patch={"embedder_template_id": "e"}, expected_release=0)
    assert result["release_revision"] == 1


async def test_takeover_checks_live_index_and_continues_revision(service):
    svc, wire = service
    wire["current_release_revision"] = 103
    pod = wire["pods"][0]
    pod.update(accepted_release_revision=105, has_existing_vector_index=True, embedder=None)
    options = {"patch": {"embedder_template_id": "e"}, "expected_release": 105}
    with pytest.raises(HTTPException, match="MEMORY_BASELINE_UNKNOWN"):
        await submit(svc, "c", "cluster", "c", 0, "alice", **options)
    pod["embedder"] = {"provider": "openai", "model": "other", "dimension": 128}
    with pytest.raises(HTTPException, match=ms.REINDEX):
        await submit(svc, "c", "cluster", "c", 0, "alice", **options)
    pod["embedder"]["model"] = "one"
    for invalid in ({"apply_state": "unreachable"}, {"has_existing_vector_index": None}):
        with pytest.raises(HTTPException, match="MEMORY_BASELINE_UNKNOWN"):
            ms.check_baseline(dict(wire, pods=[dict(pod, **invalid)], expected_replicas=1), pod["embedder"])
    with pytest.raises(HTTPException, match="MEMORY_BASELINE_UNKNOWN"):
        ms.check_baseline(dict(wire, expected_replicas=4), pod["embedder"])
    preview = await submit(svc, "c", "cluster", "c", 0, "alice", dry_run=True, **options)
    assert preview["release_revision"] == 105
    with pytest.raises(HTTPException, match="REVISION_CONFLICT"):
        await submit(svc, "c", "cluster", "c", 0, "alice", expected_release=0, patch=options["patch"])
    assert (await submit(svc, "c", "cluster", "c", 0, "alice", **options))["release_revision"] == 106


async def test_takeover_of_remounted_pvc_pins_accepted_embedder_before_startup(service):
    svc, wire = service
    pod = wire["pods"][0]
    pod.update(accepted_release_revision=1, applied_release_revision=0, has_existing_vector_index=False,
               embedder={"provider": "openai", "model": "one", "dimension": 128})
    args = ("c", "cluster", "c", 0, "a")
    change = {"patch": {"embedder_template_id": "e"}, "expected_release": 1}
    preview = await svc.edit(ms.MemoryEdit(*args, **change, dry_run=True))
    pod["embedder"]["model"] = "other"
    with pytest.raises(HTTPException, match=ms.REINDEX):
        await svc.edit(ms.MemoryEdit(*args, **change, dry_run=True))
    with pytest.raises(HTTPException, match=ms.REINDEX):
        await svc.edit(ms.MemoryEdit(*args, **change, **confirmation(preview)))
    state = await svc.config("c", ms.MemoryConfigQuery(limit=1))
    assert not state["profiles"] and not state["releases"]
    assert wire["current_release_revision"] is None


async def test_deployment_default_can_only_switch_to_and_from_same_embedder(service):
    svc, wire = service
    for pod in wire["pods"]:
        pod.update(embedder={"provider": "openai", "model": "one", "dimension": 128},
                   has_existing_vector_index=True, uses_deployment_embedder=True)
    await submit(svc, "c", "cluster", "c", 0, "a", patch={}, expected_release=0)
    for pod in wire["pods"]:
        pod.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    change = {"patch": {"embedder_template_id": "e"}, "expected_release": 1}
    wire["pods"][-1]["embedder"]["provider"] = "other"
    with pytest.raises(HTTPException, match=ms.REINDEX):
        await submit(svc, "c", "cluster", "c", 1, "a", **change)
    wire["pods"][-1]["embedder"]["provider"] = "openai"
    await submit(svc, "c", "cluster", "c", 1, "a", **change)
    assert ms.runtime_request.last["service_kind"] == "agentmemory"
    wire["pods"][0]["uses_deployment_embedder"] = False
    with pytest.raises(HTTPException, match=ms.REINDEX):
        await submit(svc, "c", "cluster", "c", 2, "a", patch={}, expected_release=2)
    wire["pods"][0]["uses_deployment_embedder"] = True
    assert (await submit(svc, "c", "cluster", "c", 2, "a", patch={}, expected_release=2))["release_revision"] == 3


async def test_advanced_allowlist_and_inherited_convergence(service):
    svc, wire = service
    state = await svc.config("c", ms.MemoryConfigQuery(include_fields=True))
    assert "fields" not in state
    fields = state["schema"]["properties"]
    assert fields["embedder_template_id"]["pod_override"] is False
    assert fields["min_score"]["minimum"] == 0 and fields["min_score"]["maximum"] == 1
    assert fields["max_concurrent"]["default"] == 4
    assert fields["over_fetch_floor"]["display"] == "advanced"
    assert "prompts" not in fields
    assert "schema" not in await svc.config("c")
    for advanced in ({"max_concurrent": 2}, {"prompts": {}}, {"storage": {}}, {"api_key": "x"},
                     {"base_url": "x"}, {"port": 22}, {"over_fetch_floor": 0}, {"rerank_enabled": 1}):
        with pytest.raises(HTTPException) as err:
            await submit(svc, "c", "cluster", "c", 0, "a", patch={}, advanced=advanced, dry_run=True)
        assert err.value.status_code == 400
    await submit(svc, "c", "cluster", "c", 0, "a", patch={"llm_template_id": "m"},
                   advanced={"over_fetch_floor": 3}, expected_release=0)
    await svc.mutate_template("llm_template_id", "m", {"enabled": False})
    await submit(svc, "c", "pod", "a", 0, "a", expected_release=2, patch={"max_concurrent": 32})
    wire["pods"][1].update(apply_state="unreachable")
    wire["pods"][0].update(apply_state="synced", accepted_release_revision=3, applied_release_revision=3)
    state = await svc.config("c", ms.MemoryConfigQuery(limit=2))
    assert state["releases"][0]["target_selector"]["target_type"] == "cluster"
    assert state["status"] == "partial_failed" and state["releases"][1]["status"] == "superseded"
    for pod in wire["pods"]:
        pod.update(apply_state="synced", accepted_release_revision=3, applied_release_revision=3)
    assert (await svc.sync("c"))["status"] == "succeeded"


async def test_pod_replacement_restores_inheritance_and_checks_advanced_fields(service):
    svc, wire = service
    for spec, advanced in [
        ({"capacity": 4}, {"capacity": 6}), ({"min_score": 1.1}, {}),
        ({"workload_guard": {"max_concurrent": 32}}, {}), ({"auto_extract": "true"}, {}),
        ({"llm": {"model": "one"}}, {}), ({}, {"memory_types": [" "]}), ({}, ["rerank_enabled"]),
    ]:
        with pytest.raises(HTTPException) as error:
            await submit(svc, "c", "cluster", "c", 0, "a", patch=spec, advanced=advanced, dry_run=True)
        assert error.value.status_code == 400
    with pytest.raises(HTTPException) as error:
        await submit(svc, "c", "cluster", "c", 0, "a", patch={"storage_backend": "pg"}, dry_run=True)
    assert error.value.status_code == 422
    defaults = {"max_concurrent": 8, "auto_extract": False, "min_score": 0.2,
                "over_fetch_factor": 2, "rerank_enabled": True}
    await submit(svc, "c", "cluster", "c", 0, "a", patch=defaults, expected_release=0)
    for p in wire["pods"]:
        p.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    with pytest.raises(HTTPException, match="INVALID_POD_OVERRIDE"):
        await submit(svc, "c", "pod", "tmp", 0, "a", uid="tmp-1", patch={},
                       advanced={"rerank_enabled": False}, dry_run=True)
    await submit(svc, "c", "pod", "a", 0, "a", patch={"max_concurrent": 32},
                   advanced={"rerank_enabled": False}, expected_release=1)
    wire["pods"][0]["pod_uid"] = "new-uid"
    change = {"patch": {"max_concurrent": 16}}
    preview = await submit(svc, "c", "pod", "a", 2, "a", **change, dry_run=True)
    # Removing R2's override only requires a restart if the replacement actually booted with it.
    assert preview["counts"] == {"restart_required": 0, "hot": 1, "unchanged": 2}
    wire["pods"][0].update(accepted_release_revision=2, applied_release_revision=2)
    preview = await submit(svc, "c", "pod", "a", 2, "a", **change, dry_run=True)
    assert preview["counts"] == {"restart_required": 1, "hot": 0, "unchanged": 2}
    assert preview["pods"][0]["restart_required_fields"] == ["rerank_enabled"]
    assert preview["diff"][0]["after"] == change["patch"]
    await submit(svc, "c", "pod", "a", 2, "a", **change, expected_release=2)
    assert ms.runtime_request.last["profiles"][1]["spec"] == change["patch"]
    assert ms.runtime_request.last["profiles"][0]["spec"] == defaults


async def test_restore_resolves_live_same_model_and_reports_restart_without_keys(service):
    svc, wire = service
    embed = {"template_name": "alternate", "template_id": "e2", "model_provider": "openai", "model_id": "one",
             "api_base": "https://second.test", "api_key": "alt-key", "enabled": True,
             "parameters": {"dimensions": 128}, "created_at": utc_now(), "updated_at": utc_now()}
    await svc.db.create("embedding_template", embed)
    await submit(svc, "c", "cluster", "c", 0, "a", patch={"embedder_template_id": "e"}, expected_release=0)
    rid = (await svc.config("c", ms.MemoryConfigQuery(limit=1)))["releases"][0]["release_id"]
    for p in wire["pods"]:
        p.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    await submit(svc, "c", "cluster", "c", 1, "a", patch={"embedder_template_id": "e2"}, expected_release=1)
    await svc.mutate_template("embedder_template_id", "e", {
        "api_base": "https://updated.test/v1?token=hidden", "api_key": "rotated-key"})
    behind = await submit(svc, "c", "cluster", "c", None, "a", rollback=rid, dry_run=True)
    assert behind["counts"]["restart_unknown"] == 3
    for p in wire["pods"]:
        p.update(accepted_release_revision=2, applied_release_revision=2)
    preview = await submit(svc, "c", "cluster", "c", None, "a", rollback=rid, dry_run=True)
    assert preview["release_revision"] == 2 and preview["counts"]["restart_required"] == 3
    assert preview["pods"][0]["restart_required_fields"] == ["embedder.base_url", "embedder.api_key"]
    assert preview["templates"][0]["endpoint"] == "https://updated.test/v1"
    assert not any(secret in str(preview) for secret in ("pass", "hidden", "rotated-key", "alt-key"))
    for p in wire["pods"]:
        p.update(apply_state="restart_required", accepted_release_revision=3,
                 restart_required_fields=["embedder.base_url"])
    result = await submit(svc, "c", "cluster", "c", None, "a", rollback=rid, expected_release=2)
    assert result["status"] == "applying"
    assert ms.runtime_request.last["profiles"][0]["spec"]["embedder"]["api_key"] == "rotated-key"
    state = await svc.config("c", ms.MemoryConfigQuery(limit=1))
    assert state["releases"][0]["rollback_from_id"] == rid
    assert "rotated-key" not in str(state)
    await svc.mutate_template("embedder_template_id", "e", {"api_key": "new-key"})
    assert ms.runtime_request.last["release_revision"] == 4
    assert ms.runtime_request.last["profiles"][0]["spec"]["embedder"]["api_key"] == "new-key"


async def test_first_offline_push_keeps_null_result_summary(service, monkeypatch):
    svc, _ = service
    original = ms.runtime_request

    async def offline_dispatch(cid, method, path, *args, **kwargs):
        if path.endswith("dispatch"):
            raise ValueError("offline")
        return await original(cid, method, path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(ms, "runtime_request", offline_dispatch)
        pushed = await submit(svc, "c", "cluster", "c", 0, "a", patch={}, expected_release=0)
    assert pushed == {"pods": [], "online": False, "release_revision": 1, "status": "partial_failed"}
    async with svc.db.session_factory() as session:
        latest = await svc.latest(session, "c")
        assert latest.status == "partial_failed" and latest.result_summary is None


async def test_offline_after_commit_keeps_last_status_until_all_replicas_recover(service, monkeypatch):
    svc, wire = service
    await submit(svc, "c", "cluster", "c", 0, "a", patch={}, expected_release=0)
    for p in wire["pods"]:
        p.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    assert (await svc.sync("c"))["status"] == "succeeded"

    original = ms.runtime_request

    async def disconnected(cid, method, path, *args, **kwargs):
        if path.endswith("dispatch") or disconnected.failed:
            disconnected.failed = True
            raise ValueError("offline")
        return await original(cid, method, path, *args, **kwargs)
    disconnected.failed = False

    with monkeypatch.context() as mp:
        mp.setattr(ms, "runtime_request", disconnected)
        await submit(svc, "c", "cluster", "c", 1, "a", patch={"log_level": "DEBUG"}, expected_release=1)
        state = await svc.config("c", ms.MemoryConfigQuery(limit=1))
        assert not state["online"] and state["status"] == "partial_failed"
        assert state["release_revision"] == 2 and state["current_release_revision"] == 1
        assert state["pods"] == wire["pods"]
    for p in wire["pods"]:
        p.update(accepted_release_revision=2, applied_release_revision=2)
    missing = wire["pods"].pop()
    assert (await svc.sync("c"))["status"] == "applying"
    wire["pods"].append(dict(missing, apply_state="apply_failed", applied_release_revision=1))
    assert (await svc.sync("c"))["status"] == "partial_failed"
    wire["pods"][-1].update(apply_state="synced", applied_release_revision=2)
    assert (await svc.sync("c"))["status"] == "succeeded"


async def test_native_config_import_is_read_only_and_reuses_field_contract(service, memory_app):
    svc, wire = service
    app = memory_app
    url = "/api/v1/clusters/c/memory-service/config/parse"
    yaml_text = """
memory_api:
  globals:
    llm_model: one
    llm_base_url: https://example.test/
    llm_api_key: pasted-secret
    embedder_dim: 128
    rerank_enabled: false
    auto_extract: true
  embedder:
    default:
      target: openai
      params: {model: one, base_url: https://example.test, api_key: pasted-secret}
  security:
    default:
      params:
        workload_guard: {params: {max_concurrent: 16}}
        rate_limiter: {params: {capacity: 50, refill_per_sec: 1.5}}
        authenticator: issuer
  retriever:
    default:
      params: {min_score: 0.4, memory_types: [fact], recall_max: 80, rerank_max: 40, over_fetch_floor: 20, over_fetch_factor: 3}
  markdown_store: {default: {params: {root: /data}}}
  kv_store: {default: {params: {password: pasted-secret}}}
"""
    log_path = ms.runtime_request.schema["properties"]["log_level"]["native_path"]
    _, section, option = log_path.split(".")
    native = yaml.safe_load(yaml_text)
    native["memory_api"].setdefault(section, {})[option] = "DEBUG"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://manager") as client:
        response = await client.post(url, json={"content": yaml.safe_dump(native, sort_keys=False)})
        assert response.status_code == 200
        assert "pasted-secret" not in response.text and "private-key" not in response.text
        data = response.json()["data"]
        assert data["matched"]["llm_template_id"] == {"template_id": "m", "template_name": "example"}
        assert data["unmatched"] == []
        assert data["spec"] == {"llm_template_id": "m", "embedder_template_id": "e", "max_concurrent": 16,
            "capacity": 50, "refill_per_sec": 1.5, "over_fetch_factor": 3, "min_score": 0.4, "memory_types": ["fact"],
            "recall_max": 80, "rerank_max": 40, "over_fetch_floor": 20, "log_level": "DEBUG", "auto_extract": True,
            "rerank_enabled": False}
        assert set(data["restart_required_fields"]) == {"embedder_template_id", "rerank_enabled"}
        expected_hot = set(ms.runtime_request.schema["properties"]) - set(data["restart_required_fields"])
        assert set(data["hot_fields"]) == expected_hot
        assert data["deployment_paths"] == [
            "memory_api.security.default.params.authenticator", "memory_api.markdown_store", "memory_api.kv_store"]
        assert data["blocked_credentials"] == [
            "memory_api.globals.llm_api_key", "memory_api.embedder.default.params.api_key"]
        native = {}
        for key, field in ms.runtime_request.schema["properties"].items():
            *parts, name = field["native_path"].split(".")
            node = native
            for part in parts:
                node = node.setdefault(part, {})
            node[name] = data["spec"][key]
        again = await client.post(url, json={"content": json.dumps(native)})
        assert again.json()["data"]["spec"] == data["spec"]
        named = await client.post(url, json={"content": """
memory_api:
  security: {default: {params: {rate_limiter: ingress, workload_guard: auth_budget}}}
  rate_limiter: {ingress: {target: token_bucket, params: {capacity: 30}}}
  workload_guard: {auth_budget: {target: semaphore, params: {max_concurrent: 8}}}
"""})
        assert named.json()["data"]["spec"] == {"capacity": 30, "max_concurrent": 8}
        assert wire["current_release_revision"] is None
        assert not (await svc.config("c", ms.MemoryConfigQuery(limit=1)))["profiles"]
        for content, code, paths in [
            ("memory_api: {globals: {rerank_enabld: 1}, retriever: {default: {params: {unknown: 2}}}}",
             "UNSUPPORTED_MEMORY_CONFIG_PATHS", ["memory_api.globals.rerank_enabld",
                                                "memory_api.retriever.default.params.unknown"]),
            (("memory_api: {retriever: {defualt: {params: {recall_max: 41}}, "
              "custom: {params: {rerank_enabled: false}}}}"),
             "UNSUPPORTED_MEMORY_CONFIG_PATHS", ["memory_api.retriever.custom.params.rerank_enabled",
                                                "memory_api.retriever.defualt.params.recall_max"]),
            (json.dumps({"memory_api": {section: {option: "TRACE"}, "rate_limiter": {"params": {"capacity": -1}}}}),
             "INVALID_MEMORY_FIELD", [log_path, "memory_api.security.default.params.rate_limiter.params.capacity"]),
        ]:
            error = await client.post(url, json={"content": content})
            assert error.status_code == 400 and error.json()["detail"]["code"] == code
            assert error.json()["detail"]["paths"] == paths
        for malformed in ("memory_api: [pasted-secret", "memory_api: {}\nmemory_api: {}", "{}", "[]",
                          "memory_api: &recursive {globals: *recursive}"):
            error = await client.post(url, json={"content": malformed})
            assert error.status_code == 400 and "pasted-secret" not in error.text


async def test_template_candidates_and_native_binding_require_unique_usable_dimension(service):
    svc, _ = service
    template = {"model_provider": "openai", "model_id": "one", "api_base": "https://example.test",
                "api_key": "private-key", "enabled": True, "created_at": utc_now(), "updated_at": utc_now()}
    for name, params in [("legacy", {"dimension": 128}), ("missing", {"batch_size": 5})]:
        await svc.db.create("embedding_template", dict(template, template_id=name, template_name=name,
                                                       parameters=params))
    options = (await svc.config("c"))["embedder_template_ids"]
    assert {item["template_id"]: item["dimension"] for item in options} == {"legacy": 128, "missing": None, "e": 128}
    assert "parameters" not in str(options)
    for values in [{"embedder_model": "one", "embedder_base_url": "https://example.test"},
                   {"embedder_template_id": "missing"}, {"embedder_template_id": "deleted"},
                   {"embedder_api_key": "pasted-secret", "embedder_model": "missing"}]:
        result = await parse_memory_config(svc.db, "c", json.dumps({"memory_api": {"globals": values}}))
        assert result["unmatched"] == ["embedder_template_id"] and result["spec"] == {}
        assert "pasted-secret" not in str(result)
    with pytest.raises(HTTPException, match="EMBEDDER_DIMENSION_REQUIRED"):
        await submit(svc, "c", "cluster", "c", 0, "a", patch={"embedder_template_id": "missing"}, dry_run=True)
    await submit(svc, "c", "cluster", "c", 0, "a", patch={"llm_template_id": "m"}, expected_release=0)
    await submit(svc, "c", "pod", "a", 0, "a", patch={"llm_template_id": "m"}, expected_release=1)
    await svc.mutate_template("llm_template_id", "m", {"enabled": False})
    disabled = await parse_memory_config(svc.db, "c", """
memory_api:
  llm: {default: {params: {model: one, base_url: https://example.test, api_key: null}}}
""")
    assert disabled["unmatched"] == ["llm_template_id"] and disabled["spec"] == {}
    counts = await ms.template_references(svc.db, "llm_template_id", {"m": 1})
    assert {(r["cluster_name"], r["target_type"], r["target_key"]) for r in counts["m"]["memory_refs"]} == {
        ("test", "cluster", "c"), ("test", "pod", "a")}


@pytest.mark.parametrize("instance", ["default", "special", "inline"])
async def test_native_retriever_params_override_globals(service, instance):
    svc, _ = service
    retriever = {"params": {"rerank_enabled": False, "recall_max": 41}}
    engine = {"retriever": retriever if instance == "inline" else instance}
    api = {"engine": {"default": {"params": engine}}, "globals": {"rerank_enabled": True, "recall_max": 8}}
    if instance != "inline":
        api["retriever"] = {instance: retriever}
    result = await parse_memory_config(svc.db, "c", json.dumps({"memory_api": api}))
    assert result["spec"] == {"rerank_enabled": False, "recall_max": 41}
    assert result["restart_required_fields"] == ["rerank_enabled"]
    retriever["params"]["unsupported"] = 1
    with pytest.raises(HTTPException, match="UNSUPPORTED_MEMORY_CONFIG_PATHS"):
        await parse_memory_config(svc.db, "c", json.dumps({"memory_api": api}))


@pytest.mark.parametrize("inline", [False, True])
async def test_import_uses_only_selected_retriever(service, inline):
    svc, _ = service
    selected = {"params": {"recall_max": 41}}
    retrievers = {"default": {"params": {"rerank_enabled": False, "recall_max": 100}}}
    if not inline:
        retrievers["special"] = selected
    api = {"globals": {"rerank_enabled": True}, "retriever": retrievers,
           "engine": {"default": {"params": {"retriever": selected if inline else "special"}}}}
    result = await parse_memory_config(svc.db, "c", json.dumps({"memory_api": api}))
    assert result["spec"] == {"rerank_enabled": True, "recall_max": 41}
    del retrievers["default"]["params"]["recall_max"]
    assert (await parse_memory_config(svc.db, "c", json.dumps({"memory_api": api})))["spec"] == result["spec"]


async def test_complete_image_defaults_named_instances_and_conflicts(service):
    svc, _ = service
    example = MEMORY / "docker/jiuwenswarm-ee/config.example.yml"
    if not example.exists() or not (MEMORY / "jiuwen_memory/config/host_schema.py").exists():
        pytest.skip("Cross-repository contract test needs AGENT_MEMORY_ROOT")
    raw = example.read_text(encoding="utf-8")
    result = await parse_memory_config(svc.db, "c", raw)
    assert result["spec"] == {"rerank_enabled": True, "recall_max": 100, "over_fetch_factor": 4,
                              "over_fetch_floor": 60, "rerank_max": 60, "min_score": 0}
    assert not result["matched"] and not result["unmatched"]
    assert {"memory_api.kv_store", "memory_api.audit", "memory_api.markdown_store",
            "memory_api.shadow_index"} <= set(result["deployment_paths"])
    assert set(result["ignored_defaults"]) == set(ms.runtime_request.schema["system_defaults"])
    for old, new, path in [("embedder_dim: 64", "embedder_dim: 128", "globals.embedder_dim"),
                           ("default: fixed_window", "default: custom", "chunker"),
                           ("vector_enabled: true", "vector_enabled: 1", "globals.vector_enabled")]:
        with pytest.raises(HTTPException, match="custom_unmanaged") as error:
            await parse_memory_config(svc.db, "c", raw.replace(old, new))
        assert error.value.detail["paths"] == ["memory_api." + path]
    named = """
memory_api:
  globals: {max_concurrent: 3, recall_max: 30}
  security: {default: {params: {workload_guard: shared_budget}}}
  workload_guard: {shared_budget: {target: semaphore, params: {max_concurrent: 7}}}
  engine: {default: {params: {retriever: special}}}
  retriever: {special: {params: {recall_max: 65}}}
"""
    assert (await parse_memory_config(svc.db, "c", named))["spec"] == {"max_concurrent": 7, "recall_max": 65}
    named_image = raw.replace("retriever: default", "retriever: special").replace(
        "retriever:\n    default:", "retriever:\n    special:")
    assert (await parse_memory_config(svc.db, "c", named_image))["spec"] == result["spec"]
    with pytest.raises(HTTPException, match="conflicting_binding"):
        await parse_memory_config(svc.db, "c", "memory_api: {globals: {llm_template_id: m, llm_api_key: null}}")
    with pytest.raises(HTTPException, match="conflicting_values"):
        await parse_memory_config(svc.db, "c", """memory_api:
  rate_limiter: {params: {capacity: 9}}
  security: {default: {params: {rate_limiter: {params: {capacity: 10}}}}}
""")


async def test_schema_fallback_never_authorizes_publication_or_stops_repair(service, monkeypatch, tmp_path):
    svc, wire = service
    transport = ms.runtime_request
    transport.reason = "schema_unavailable"
    state = await svc.config("c", ms.MemoryConfigQuery(include_fields=True))
    assert state["schema_source"] == "none" and not state["schema"] and not state["publish_allowed"]
    transport.reason = None
    await submit(svc, "c", "cluster", "c", 0, "a", patch={"llm_template_id": "m"}, expected_release=0)
    for reason in ["mixed_versions", "missing_replicas", "schema_unavailable"]:
        transport.reason = reason
        state = await ms.MemoryService(svc.db).config("c", ms.MemoryConfigQuery(include_fields=True))
        assert state["schema_reason"] == reason and state["schema_source"] == "cache"
        assert state["schema"] and not state["publish_allowed"] and not state["schema_consistent"]
        for dry_run in [False, True]:
            with pytest.raises(HTTPException, match="MEMORY_SCHEMA_UNAVAILABLE"):
                await svc.edit(ms.MemoryEdit("c", "cluster", "c", 1, "a", patch={}, dry_run=dry_run))
    await svc.mutate_template("llm_template_id", "m", {"enabled": False})
    wire["current_release_revision"] = None
    await svc.sync("c")
    assert wire["current_release_revision"] == 2
    assert not transport.last["profiles"][0]["spec"]["llm"]["enabled"]

    async def offline(*args, **kwargs):
        raise ValueError("offline")

    cold = SQLiteHandler(str(tmp_path / "test.sqlite"))
    await cold.connect()
    try:
        await init_all_tables(cold)
        with monkeypatch.context() as mp:
            mp.setattr(ms, "runtime_request", offline)
            for source, manager in (("cache", svc), ("none", ms.MemoryService(cold))):
                state = await manager.config("c", ms.MemoryConfigQuery(include_fields=True))
                assert not state["online"] and not state["publish_allowed"] and state["schema_source"] == source
                assert state["profiles"][0]["spec"] == {"llm_template_id": "m"}
                with pytest.raises(HTTPException, match="MEMORY_SCHEMA_UNAVAILABLE"):
                    await manager.edit(ms.MemoryEdit("c", "cluster", "c", 1, "a", patch={}, dry_run=True))
    finally:
        await cold.disconnect()
    transport.reason = None
    assert (await svc.config("c"))["publish_allowed"]


async def test_read_and_history_never_dispatch_or_persist_status(service):
    svc, wire = service
    calls = ms.runtime_request.calls
    probe = ("GET", "/api/v1/config-plane/pods?include_schema=true")
    await apply_health_probe_result(svc.db, cluster_id="c", service_type="runtime", alive=True)
    assert not calls
    assert (await svc.config("c"))["publish_allowed"]
    assert calls == [probe]
    calls.clear()
    await submit(svc, "c", "cluster", "c", 0, "a", patch={}, expected_release=0)
    assert calls == [probe, probe, ("POST", "/api/v1/config-plane/dispatch")]
    calls.clear()
    wire["current_release_revision"] = None
    wire["pods"][0]["apply_state"] = "unreachable"
    ms.runtime_request.reason = "schema_unavailable"
    state = await svc.config("c", ms.MemoryConfigQuery(limit=1))
    assert calls == [probe] and state["status"] == "partial_failed"
    assert state["releases"][0]["status"] == state["status"]
    rid = state["releases"][0]["release_id"]
    calls.clear()
    assert await svc.config("c", ms.MemoryConfigQuery(limit=1, release_id=rid)) == {"history": state["profiles"]}
    with pytest.raises(HTTPException, match="RELEASE_NOT_FOUND"):
        await svc.config("c", ms.MemoryConfigQuery(limit=1, release_id='unknown'))
    assert not calls
    async with svc.db.session_factory() as session:
        release = await svc.latest(session, "c")
        assert release.status == "applying" and release.result_summary["current_release_revision"] == 1
    await apply_health_probe_result(svc.db, cluster_id="c", service_type="runtime", alive=True)
    assert wire["current_release_revision"] == 1


async def test_live_convergence_before_heartbeat_preserves_completed_history_and_pod_scope(service):
    svc, wire = service
    wire["pods"][0]["apply_state"] = "apply_failed"
    await submit(svc, "c", "cluster", "c", 0, "a", patch={}, expected_release=0)
    for pod in wire["pods"]:
        pod.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1)
    state = await svc.config("c", ms.MemoryConfigQuery(limit=10))
    assert state["releases"][0]["status"] == state["status"] == "succeeded"
    async with svc.db.session_factory() as session:
        assert (await svc.latest(session, "c")).status == "partial_failed"
    await submit(svc, "c", "pod", "a", 0, "a", patch={"capacity": 8}, expected_release=1)
    releases = (await svc.config("c", ms.MemoryConfigQuery(limit=10)))["releases"]
    assert releases[0]["target_selector"]["target_type"] == "pod"
    assert releases[1]["status"] == "succeeded"
    assert (await svc.config("c", ms.MemoryConfigQuery(limit=1, offset=1)))["releases"] == releases[1:]


async def test_preview_binds_schema_locked_template_and_live_impact(service):
    svc, wire = service
    args = ("c", "cluster", "c", 0, "a")
    patch = {"llm_template_id": "m"}
    preview = await svc.edit(ms.MemoryEdit(*args, patch=patch, dry_run=True))
    assert preview["template_versions"]["model_template/m"]
    await svc.mutate_template("llm_template_id", "m", {"api_key": "rotated"})
    with pytest.raises(HTTPException, match="REVISION_CONFLICT"):
        await svc.edit(ms.MemoryEdit(*args, patch=patch, expected_release=0, **confirmation(preview)))
    preview = await svc.edit(ms.MemoryEdit(*args, patch=patch, dry_run=True))
    ms.runtime_request.schema["schema_hash"] = "updated"
    with pytest.raises(HTTPException, match="REVISION_CONFLICT"):
        await svc.edit(ms.MemoryEdit(*args, patch=patch, expected_release=0, **confirmation(preview)))
    preview = await svc.edit(ms.MemoryEdit(*args, patch=patch, dry_run=True))
    wire["pods"][0]["pod_uid"] = "new"
    with pytest.raises(HTTPException, match="REVISION_CONFLICT"):
        await svc.edit(ms.MemoryEdit(*args, patch=patch, expected_release=0, **confirmation(preview)))
    assert wire["current_release_revision"] is None


async def test_new_restart_property_and_reverting_omissions_preserve_overrides(service):
    svc, wire = service
    fields = ms.runtime_request.schema["properties"]
    fields["result_floor"] = dict(fields["recall_max"], native_path="memory_api.retriever.default.params.min_results",
                                  minimum=0, maximum=10, default=0, apply="restart_required")
    for invalid in [True, 1.0, 12]:
        with pytest.raises(HTTPException, match="INVALID_MEMORY_FIELD"):
            await svc.edit(ms.MemoryEdit("c", "cluster", "c", 0, "test", patch={"result_floor": invalid}, dry_run=True))
    await submit(svc, "c", "cluster", "c", 0, "test", expected_release=0,
                 patch={"log_level": "DEBUG", "max_concurrent": 7, "result_floor": 0})
    await submit(svc, "c", "pod", "a", 0, "test", expected_release=1, patch={"max_concurrent": 50})
    for pod in wire["pods"]:
        pod.update(apply_state="synced", accepted_release_revision=2, applied_release_revision=2)
    raw = "memory_api: {retriever: {default: {params: {min_results: 3}}}, globals: {max_concurrent: 8}}"
    patch = (await parse_memory_config(svc.db, "c", raw))["spec"]
    args = ("c", "cluster", "c", 1, "test")
    preview = await svc.edit(ms.MemoryEdit(*args, patch=patch, dry_run=True))
    assert preview["counts"]["restart_required"] == 3
    assert preview["pods"][0]["restart_required_fields"] == ["result_floor"]
    assert preview["diff"][0]["changes"] == [
        {"action": "reset", "field": "log_level", "before": "DEBUG", "after": "INFO"},
        {"action": "modified", "field": "max_concurrent", "before": 7, "after": 8},
        {"action": "modified", "field": "result_floor", "before": 0, "after": 3},
    ]
    await svc.edit(ms.MemoryEdit(*args, patch=patch, expected_release=2, **confirmation(preview)))
    profiles = ms.runtime_request.last["profiles"]
    assert profiles[0]["spec"] == {"result_floor": 3, "max_concurrent": 8}
    assert profiles[1]["spec"] == {"max_concurrent": 50}
    deletion = await svc.edit(ms.MemoryEdit("c", "pod", "a", 2, "test", dry_run=True))
    assert deletion["diff"][0]["changes"][0]["action"] == "deleted"


async def test_schema_bindings_protect_running_empty_space_and_survive_offline_cascade(service):
    svc, wire = service
    fields = ms.runtime_request.schema["properties"]
    fields["vector"] = fields.pop("embedder_template_id")
    fields["extractor"] = fields.pop("llm_template_id")
    for pod in wire["pods"]:
        pod.update(apply_state="synced", accepted_release_revision=1, applied_release_revision=1,
                   has_existing_vector_index=False,
                   embedder={"model": "other", "dimension": 128, "provider": "openai"})
    with pytest.raises(HTTPException, match=ms.REINDEX):
        await svc.edit(ms.MemoryEdit("c", "cluster", "c", 0, "a", patch={"vector": "e"}, dry_run=True))
    for pod in wire["pods"]:
        pod["embedder"]["model"] = "one"
    await submit(svc, "c", "cluster", "c", 0, "a", patch={"vector": "e", "extractor": "m"}, expected_release=1)
    ms.runtime_request.reason = "mixed_versions"
    await svc.mutate_template("llm_template_id", "m", {"enabled": False})
    config = ms.runtime_request.last["profiles"][0]["spec"]
    assert not config["llm"]["enabled"] and config["embedder"]["dimension"] == 128
    with pytest.raises(HTTPException, match=ms.REINDEX):
        await svc.mutate_template("embedder_template_id", "e", {"enabled": False})


async def test_valid_value_enforces_schema_constraints_without_jsonschema():
    int_meta = {"type": "integer", "minimum": 1, "maximum": 10}
    assert valid_value(1, int_meta) and valid_value(10, int_meta)
    for bad in (0, 11, 1.0, True, "1"):
        assert not valid_value(bad, int_meta)

    num_meta = {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1}
    assert valid_value(0.5, num_meta)
    for bad in (0, 1, -0.1, float("nan"), float("inf"), True):
        assert not valid_value(bad, num_meta)

    assert valid_value(True, {"type": "boolean"}) and not valid_value(1, {"type": "boolean"})
    assert not valid_value(True, {"type": "integer", "enum": [1]})
    assert valid_value("INFO", {"type": "string", "enum": ["DEBUG", "INFO"]})
    assert not valid_value("TRACE", {"type": "string", "enum": ["DEBUG", "INFO"]})

    str_meta = {"type": "string", "minLength": 2, "maxLength": 4, "pattern": r"\S"}
    assert valid_value("ab", str_meta) and valid_value(" a ", str_meta)
    for bad in ("a", "abcde", "  ", 12):
        assert not valid_value(bad, str_meta)
    assert not valid_value("a", {"type": "string", "pattern": "["})

    arr_meta = {
        "type": "array",
        "minItems": 1,
        "maxItems": 2,
        "items": {"type": "string", "minLength": 1, "pattern": r"\S"},
    }
    assert valid_value(["episodic"], arr_meta)
    for bad in ([], ["a", "b", "c"], [" "], [1], "episodic"):
        assert not valid_value(bad, arr_meta)
    assert not valid_value("x", {"type": "object"})
