# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from agent_runtime import config_plane as plane
from agent_runtime.resource_manager.k8s import (
    READ_TIMEOUT,
    FakeK8sPodClient,
    RealK8sPodClient,
)
from agent_runtime.resource_manager.subprocess_client import SubprocessPodClient
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from redis.exceptions import RedisError

BASE = "http://runtime/api/v1/config-plane/"
AUTH = {"Authorization": "Bearer control"}


def manager(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE,
                             headers={"Authorization": "Bearer manager"})


@pytest.fixture(name="app")
def runtime_app(monkeypatch):
    monkeypatch.setenv("AGENT_MEMORY_CONTROL_TOKEN", "control")
    monkeypatch.setenv("AGENT_MEMORY_MANAGER_TOKEN", "manager")
    monkeypatch.delenv("OPENJIUWEN_SERVICE_REDIS_KEY_PREFIX", raising=False)
    app = FastAPI()
    app.include_router(plane.router)
    pods = [{"pod_name": n, "pod_uid": n + "-1", "ip": None, "ready": True} for n in ("a", "b")]
    app.state.sysctx = SimpleNamespace(redis=FakeRedis(), k8s=AsyncMock())
    app.state.sysctx.k8s.memory_pods.return_value = pods, 2, False
    return app


def snapshot(rev):
    return {"release_revision": rev, "profiles": [
        {"target_type": "cluster", "target_key": "c", "spec": {"llm": {"api_key": "sensitive"}, "capacity": 3}},
        {"target_type": "pod", "target_key": "a", "pod_uid": "a-1",
         "spec": {"llm": {"model": "replacement"}, "max_concurrent": 32}},
    ]}


def report(name="a"):
    return {"pod_name": name, "pod_uid": name + "-1", "accepted_release_revision": 1,
            "applied_release_revision": 1, "apply_state": "synced", "in_flight_requests": 0,
            "active_background_tasks": 0}


async def test_separate_manager_and_memory_credentials(app, monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
        for headers in ({}, AUTH):
            for method, path in (("GET", "pods?include_schema=true"), ("POST", "dispatch"),
                                 ("POST", "pods/a/restart"), ("POST", "rollout-restart")):
                response = await client.request(method, path, headers=headers)
                assert response.status_code == 403 and response.json()["detail"] == "MANAGER_TOKEN_REQUIRED"
        assert (await client.get("schema")).status_code == 404
        for token in ("", "control"):
            monkeypatch.setenv("AGENT_MEMORY_MANAGER_TOKEN", token)
            assert (await client.get("pods", headers=AUTH)).status_code == 503
    app.state.sysctx.k8s.memory_pods.assert_not_called()
    app.state.sysctx.k8s.rollout_restart_memory.assert_not_called()
    assert not await app.state.sysctx.redis.exists(plane.SNAPSHOT)


async def test_dispatch_validates_unselected_profiles_before_cache_write(app):
    redis = app.state.sysctx.redis
    async with manager(app) as client:
        assert (await client.post("dispatch", json=snapshot(1))).is_success
        original = await redis.get(plane.SNAPSHOT)
        invalid = [snapshot(rev) for rev in (True, False, 0, -1, 2.5, "2")]
        invalid.extend(dict(snapshot(2), profiles=value) for value in (None, [], {"a": 1}))
        row = {"target_type": "pod", "target_key": "other"}
        for bad in (None, row, dict(row, spec=[]), dict(row, spec={}, target_key=None),
                    dict(row, spec={}, target_type="other")):
            candidate = snapshot(2)
            candidate["profiles"].append(bad)
            invalid.append(candidate)
        for candidate in invalid:
            result = await client.post("dispatch", json=candidate)
            assert result.status_code == 400 and result.json()["detail"] == "INVALID_SNAPSHOT"
        assert await redis.get(plane.SNAPSHOT) == original
        assert (await client.get("pods")).json()["current_release_revision"] == 1


async def test_redis_errors_fail_with_503(app, monkeypatch):
    redis = app.state.sysctx.redis
    for method in ("hgetall", "hkeys", "pipeline"):
        monkeypatch.setattr(redis, method, Mock(side_effect=RedisError("unavailable")))
    async with manager(app) as client:
        for response in (await client.get("pods"), await client.post("reconcile", headers=AUTH, json=report()),
                         await client.post("dispatch", json=snapshot(1))):
            assert response.status_code == 503 and response.json()["detail"] == "CONFIG_PLANE_UNAVAILABLE"


@pytest.mark.parametrize("pause_at", ["inventory", "success", "rejection", "unreachable", "both_reject"])
async def test_superseded_dispatch_cannot_push_or_commit_stale_results(app, monkeypatch, pause_at):
    ctx = app.state.sysctx
    pods = ctx.k8s.memory_pods.return_value[0][:1]
    pods[0]["ip"] = "127.0.0.1"
    paused, resume = asyncio.Event(), asyncio.Event()
    sent = []

    async def inventory():
        if pause_at == "inventory" and not paused.is_set():
            paused.set()
            await resume.wait()
            return [dict(pods[0], pod_uid="replaced")], 1, False
        return pods, 1, False

    async def apply(client, url, **kwargs):
        revision = kwargs["json"]["release_revision"]
        sent.append(revision)
        code = 422 if pause_at == "both_reject" else 200
        if revision == 2 and pause_at != "inventory":
            paused.set()
            await resume.wait()
            code = {"rejection": 422, "unreachable": 503}.get(pause_at, code)
        data = dict(report(), accepted_release_revision=revision, applied_release_revision=revision)
        return httpx.Response(code, request=httpx.Request("POST", url), json=data)

    ctx.k8s.memory_pods.side_effect = inventory
    monkeypatch.setattr(httpx.AsyncClient, "post", apply)
    async with manager(app) as client:
        old = asyncio.create_task(client.request("POST", "dispatch", json=snapshot(2)))
        try:
            await asyncio.wait_for(paused.wait(), timeout=5)
            new = await client.request("POST", "dispatch", json=snapshot(3))
            assert new.raise_for_status().json()["current_release_revision"] == 3
        finally:
            resume.set()
        stale = await old
    assert stale.status_code == 409 and stale.json()["detail"] == "STALE_REVISION"
    assert sent == ([3] if pause_at == "inventory" else [2, 3])
    if pause_at == "both_reject":
        assert await ctx.redis.hget(plane.STATUS, "rejected:a-1") == b"3"
    else:
        saved = plane.Report.model_validate_json(await ctx.redis.hget(plane.STATUS, "a-1"))
        assert (saved.accepted_release_revision, saved.applied_release_revision) == (3, 3)
        assert not await ctx.redis.hexists(plane.STATUS, "rejected:a-1")


async def test_dispatch_rechecks_snapshot_when_status_transaction_conflicts(app, monkeypatch):
    ctx = app.state.sysctx
    relay = plane.ConfigPlane(ctx)
    await relay.publish(snapshot(2))
    pipe = ctx.redis.pipeline(transaction=True)
    execute = pipe.execute

    async def supersede():
        await relay.publish(snapshot(3))
        return await execute()

    # Change only the snapshot after the status read, immediately before EXEC.
    monkeypatch.setattr(pipe, "execute", supersede)
    monkeypatch.setattr(ctx.redis, "pipeline", Mock(side_effect=[pipe, ctx.redis.pipeline(transaction=True)]))
    with pytest.raises(plane.HTTPException) as stale:
        await relay.remember(plane.Report(**report()), push=snapshot(2), rejected=["b-1"])
    assert stale.value.status_code == 409 and stale.value.detail == "STALE_REVISION"
    assert not await ctx.redis.exists(plane.STATUS)


async def test_reconciliation_preserves_newer_versions_but_refreshes_equal_reports(app):
    ctx = app.state.sysctx
    async with manager(app) as client:
        await client.post("dispatch", json=snapshot(5))
        for accepted, applied, active, expected in [(5, 4, 1, 1), (4, 4, 2, 1), (5, 3, 3, 1), (5, 4, 4, 4)]:
            state = dict(report(), accepted_release_revision=accepted, applied_release_revision=applied,
                         in_flight_requests=active)
            assert (await client.post("reconcile", headers=AUTH, json=state)).is_success
            saved = plane.Report.model_validate_json(await ctx.redis.hget(plane.STATUS, "a-1"))
            assert (saved.accepted_release_revision, saved.applied_release_revision) == (5, 4)
            assert saved.in_flight_requests == expected


async def test_no_lua_reconcile_and_cache_loss(app):
    redis = app.state.sysctx.redis
    async with manager(app) as client:
        async def pull(**kwargs):
            return await client.post("reconcile", headers=AUTH, json=kwargs or report())
        assert (await pull()).status_code == 503
        assert (await client.post("reconcile", json=report())).status_code == 403
        assert (await pull(**{**report(), "pod_uid": "other"})).status_code == 403
        responses = await asyncio.gather(*(client.post("dispatch", json=snapshot(n)) for n in [3, 2]))
        assert responses[0].is_success
        assert (await client.post("dispatch", json=snapshot(1))).status_code == 409
        assert b"sensitive" not in await redis.get(plane.SNAPSHOT)
        assert set(await redis.keys("*")) == {plane.STATUS.encode(), plane.SNAPSHOT.encode()}
        assert (await pull()).json()["desired_config"] == {
            "llm": {"model": "replacement"}, "capacity": 3, "max_concurrent": 32}
        assert "max_concurrent" not in (await pull(**report("b"))).json()["desired_config"]
        model = {"provider": "openai", "model": "one", "dimension": 128}
        ahead = await pull(**dict(report(), apply_state="restart_required", accepted_release_revision=105,
                                  restart_required_fields=["embedder.api_key"], has_existing_vector_index=True,
                                  embedder=dict(model, api_key="private-key")))
        assert ahead.status_code == 503 and ahead.json()["detail"] == "CONFIG_PLANE_SYNCING"
        inventory = (await client.get("pods")).json()
        assert inventory["max_existing_revision"] == 105
        assert inventory["pods"][0]["embedder"] == model
        assert inventory["pods"][0]["has_existing_vector_index"] is True
        assert inventory["pods"][0]["restart_required_fields"] == ["embedder.api_key"]
        assert "private-key" not in str(inventory)
        app.state.sysctx.k8s.memory_pods.return_value[0][0]["pod_uid"] = "new"
        assert (await pull(**{**report(), "pod_uid": "new"})).json()["desired_config"]["llm"] == {
            "api_key": "sensitive"}
        assert not await redis.hexists(plane.STATUS, "a-1")
        await redis.delete(plane.SNAPSHOT, plane.STATUS)
        assert (await client.get("pods")).json()["current_release_revision"] is None
        assert (await pull(**{**report(), "pod_uid": "new"})).status_code == 503
        app.state.sysctx.k8s.memory_pods.side_effect = TimeoutError
        assert (await client.get("pods")).status_code == 503
        assert await redis.hexists(plane.STATUS, "new")


async def test_collect_prunes_old_uids_with_one_status_read(app, monkeypatch):
    redis = app.state.sysctx.redis
    await redis.hset(plane.STATUS, mapping={"old": "{}", "rejected:old": 1, "rejected:a-1": 1})
    monkeypatch.setattr(redis, "hkeys", Mock(wraps=redis.hkeys))
    monkeypatch.setattr(redis, "hgetall", Mock(wraps=redis.hgetall))
    await plane.ConfigPlane(app.state.sysctx).collect()
    redis.hkeys.assert_not_called()
    redis.hgetall.assert_called_once_with(plane.STATUS)
    assert await redis.hlen(plane.STATUS) == 1
    assert await redis.hexists(plane.STATUS, "rejected:a-1")


async def test_reconcile_after_restart_assembles_desired_even_at_accepted_revision(app):
    async with manager(app) as client:
        desired = snapshot(102)
        assert (await client.post("dispatch", json=dict(desired, service_kind="other"))).status_code == 400
        assert (await client.post("dispatch", json=dict(desired, service_kind="agentmemory"))).is_success
        assert (await client.post("dispatch", json=desired)).is_success
        other = snapshot(102)
        other["profiles"][0]["spec"]["capacity"] = 5
        assert (await client.post("dispatch", json=other)).status_code == 409
        assert (await client.post("dispatch", json=snapshot(101))).status_code == 409
        status = dict(report(), accepted_release_revision=102, applied_release_revision=101)
        for state in ("waiting", "apply_failed", "restart_required", "synced"):
            status.update(apply_state=state, applied_release_revision=102 if state == "synced" else 101)
            result = (await client.post("reconcile", headers=AUTH, json=status)).json()
            if state in ("waiting", "apply_failed"):
                assert result["release_revision"] == 102 and result["desired_config"]["capacity"] == 3
            else:
                assert result == {}


@pytest.mark.parametrize("second_token", ["control", "separate"])
async def test_shared_redis_isolates_all_config_plane_keys(app, monkeypatch, second_token):
    ctx = app.state.sysctx
    items = ctx.k8s.memory_pods.return_value[0]
    deployments = (("first", 41, "control"), ("second", 2, second_token))

    def select_deployment(name, token):
        monkeypatch.setenv("OPENJIUWEN_SERVICE_REDIS_KEY_PREFIX", name + ":")
        monkeypatch.setenv("AGENT_MEMORY_CONTROL_TOKEN", token)
        items[:] = [{"pod_name": name, "pod_uid": name + "-1", "ip": None}]
        ctx.k8s.memory_pods.return_value = items, 1, False

    async def read_status(client, url, headers):
        name = items[0]["pod_name"]
        data = ({"properties": {"budget": {}}, "schema_hash": name} if url.endswith("/schema")
                else dict(report(name), schema_hash=name))
        return httpx.Response(200, request=httpx.Request("GET", url), json=data)

    monkeypatch.setattr(httpx.AsyncClient, "get", read_status)
    async with manager(app) as client:
        for name, revision, token in deployments:
            select_deployment(name, token)
            assert (await client.post("dispatch", json=snapshot(revision))).is_success
            items[0]["ip"] = "127.0.0.1"
            response = await client.request("GET", "pods?include_schema=true")
            assert response.json()["schema_result"]["schema_hash"] == name
        for name, revision, token in deployments:
            select_deployment(name, token)
            prefix = name + ":{config_plane}:"
            assert await ctx.redis.hexists(prefix + "status:agentmemory", name + "-1")
            assert await ctx.redis.exists(prefix + "schema:agentmemory")
            pulled = await client.post("reconcile", headers={"Authorization": f"Bearer {token}"}, json=report(name))
            assert pulled.json()["release_revision"] == revision
    assert len(await ctx.redis.keys("*")) == 6


@pytest.mark.parametrize("status_code", [400, 422])
async def test_rejected_release_survives_status_and_reconcile_until_recovery(app, monkeypatch, status_code):
    ctx = app.state.sysctx
    items = ctx.k8s.memory_pods.return_value[0]
    items[0]["ip"] = "127.0.0.1"
    live = report()

    async def reject(client, url, **kwargs):
        return httpx.Response(status_code, request=httpx.Request("POST", url))

    async def read_status(client, url, headers):
        return httpx.Response(200, request=httpx.Request("GET", url), json=live)

    monkeypatch.setattr(httpx.AsyncClient, "post", reject)
    monkeypatch.setattr(httpx.AsyncClient, "get", read_status)
    async with manager(app) as client:
        async def first(path="pods"):
            return (await client.request("GET", path)).raise_for_status().json()["pods"][0]

        assert (await first())["apply_state"] == "synced"
        pushed = await client.request("POST", "dispatch", json=snapshot(2))
        assert pushed.json()["pods"][0]["apply_state"] == "apply_failed"
        assert (await first("pods?include_schema=true"))["apply_state"] == "apply_failed"
        retry = await client.request("POST", "reconcile", headers=AUTH, json=live)
        assert retry.json()["release_revision"] == 2
        live["in_flight_requests"] = 3
        pod = await first()
        assert pod["apply_state"] == "apply_failed" and pod["applied_release_revision"] == 1
        assert pod["in_flight_requests"] == 3
        live.update(accepted_release_revision=2, applied_release_revision=2)
        assert (await first())["apply_state"] == "synced"
        await client.request("POST", "dispatch", json=snapshot(3))
        items[0]["pod_uid"] = live["pod_uid"] = "new"
        assert (await first())["apply_state"] == "synced"
        await client.request("POST", "dispatch", json=snapshot(4))
        await plane.ConfigPlane(ctx).publish(snapshot(5))
        assert (await first())["apply_state"] == "synced"


async def test_push_and_pull_share_config_and_track_live_uid(app, monkeypatch):
    pods, _, _ = app.state.sysctx.k8s.memory_pods.return_value
    pods[0].update(ip="127.0.0.1", ephemeral=False, pod_uid="replacement")
    pods[1].update(ip="::1", ephemeral=True)
    desired = snapshot(7)
    desired["profiles"][1]["pod_uid"] = None
    desired["profiles"].append({"target_type": "pod", "target_key": "b", "pod_uid": "old",
                                "spec": {"capacity": 100}})
    sent = {}
    post = httpx.AsyncClient.post

    async def capture(client, url, **kwargs):
        if not url.endswith("/internal/v1/config/apply"):
            return await post(client, url, **kwargs)
        assert kwargs["headers"] == AUTH
        data = kwargs["json"]
        sent[data["pod_uid"]] = data
        name = "a" if data["pod_uid"] == "replacement" else "b"
        result = dict(report(name), pod_uid=data["pod_uid"], accepted_release_revision=7,
                      apply_state="apply_failed" if name == "a" else "restart_required",
                      restart_required_fields=["embedder.base_url"])
        return httpx.Response(200, request=httpx.Request("POST", url), json=result)

    monkeypatch.setattr(httpx.AsyncClient, "post", capture)
    async with manager(app) as client:
        result = (await client.post("dispatch", json=desired)).json()
        assert result["max_existing_revision"] == 7
        assert [p["apply_state"] for p in result["pods"]] == ["apply_failed", "restart_required"]
        assert all("ip" not in p for p in result["pods"])
        assert await app.state.sysctx.redis.hlen(plane.STATUS) == 2
        for pod in pods:
            receipt = dict(report(pod["pod_name"]), pod_uid=pod["pod_uid"])
            pulled = (await client.post("reconcile", headers=AUTH, json=receipt)).json()
            assert pulled == sent[pod["pod_uid"]]
        assert sent["replacement"]["desired_config"] == {
            "capacity": 3, "max_concurrent": 32, "llm": {"model": "replacement"}}
        assert sent["b-1"]["desired_config"] == desired["profiles"][0]["spec"]

        # A Pod refusing the vector space is reachable. Keep its last known
        # versions, but never present a previous success as this release's result.
        async def reject(client, url, **kwargs):
            return httpx.Response(422, request=httpx.Request("POST", url))

        monkeypatch.setattr(httpx.AsyncClient, "post", reject)
        result = (await post(client, "dispatch", json=snapshot(8))).json()
        assert {p["apply_state"] for p in result["pods"]} == {"apply_failed"}
        assert all(p["applied_release_revision"] == 1 for p in result["pods"])


class ApiError(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


class MemoryK8sClient(RealK8sPodClient):
    def __init__(self, apps):
        super().__init__(default_namespace="memory-ns")
        self.list_pods_api = AsyncMock(return_value=SimpleNamespace(items=[]))
        self.delete_pod_api = AsyncMock()
        self._core = SimpleNamespace(list_namespaced_pod=self.list_pods_api, delete_namespaced_pod=self.delete_pod_api)
        self._client = SimpleNamespace(AppsV1Api=lambda _: apps, exceptions=SimpleNamespace(ApiException=ApiError),
                                       V1DeleteOptions=SimpleNamespace, V1Preconditions=SimpleNamespace)


def memory_workload(app, kind):
    apps = AsyncMock()
    app.state.sysctx.k8s = MemoryK8sClient(apps)
    status = SimpleNamespace(observed_generation=3, updated_replicas=2, replicas=2)
    metadata = SimpleNamespace(generation=3, resource_version="rv-7")
    workload = SimpleNamespace(metadata=metadata, spec=SimpleNamespace(replicas=2), status=status)
    if kind == "Deployment":
        status.available_replicas, status.unavailable_replicas = 2, None
        apps.read_namespaced_stateful_set.side_effect = ApiError(404)
        apps.read_namespaced_deployment.return_value = workload
    else:
        status.ready_replicas = 2
        status.current_revision = status.update_revision = "v1"
        apps.read_namespaced_stateful_set.return_value = workload
    return apps, workload


@pytest.mark.parametrize("kind", ["StatefulSet", "Deployment"])
async def test_rollout_only_patches_restart_annotation_and_blocks_repeat(app, kind):
    apps, workload = memory_workload(app, kind)
    async with manager(app) as client:
        assert (await client.get("pods")).json()["rollout_in_progress"] is False
        result = (await client.post("rollout-restart")).raise_for_status().json()
        stamp = result["restarted_at"]
        assert datetime.fromisoformat(stamp).utcoffset() == timedelta(0)
        assert result == {"workload_kind": kind, "restarted_at": stamp, "restarting": True}
        workload.metadata.generation += 1
        assert (await client.get("pods?include_schema=true")).json()["rollout_in_progress"] is True
        conflict = await client.post("rollout-restart")
        assert conflict.status_code == 409 and conflict.json()["detail"] == "ROLLOUT_IN_PROGRESS"
    patch, other = apps.patch_namespaced_stateful_set, apps.patch_namespaced_deployment
    if kind == "Deployment":
        patch, other = other, patch
    other.assert_not_called()
    patch.assert_awaited_once_with(
        "jiuwenswarm-agent-memory", "memory-ns",
        body={"metadata": {"resourceVersion": "rv-7"},
              "spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": stamp}}}}},
        _content_type="application/merge-patch+json", _request_timeout=READ_TIMEOUT)


@pytest.mark.parametrize(("kind", "field", "value"), [
    ("Deployment", "updated_replicas", 1),
    ("Deployment", "available_replicas", 1),
    ("Deployment", "unavailable_replicas", 1),
    ("Deployment", "replicas", 3),
    ("StatefulSet", "updated_replicas", None),
    ("StatefulSet", "ready_replicas", 1),
    ("StatefulSet", "update_revision", "v2"),
])
async def test_unsettled_workload_rejects_rollout(app, kind, field, value):
    apps, workload = memory_workload(app, kind)
    setattr(workload.status, field, value)
    async with manager(app) as client:
        assert (await client.get("pods")).json()["rollout_in_progress"] is True
        response = await client.post("rollout-restart")
        assert response.status_code == 409 and response.json()["detail"] == "ROLLOUT_IN_PROGRESS"
    apps.patch_namespaced_stateful_set.assert_not_called()
    apps.patch_namespaced_deployment.assert_not_called()


async def test_omitted_replica_count_defaults_to_one(app):
    _, workload = memory_workload(app, "Deployment")
    workload.spec.replicas = None
    workload.status.replicas = workload.status.updated_replicas = workload.status.available_replicas = 1
    async with manager(app) as client:
        result = (await client.get("pods")).json()
        assert result["expected_replicas"] == 1 and result["rollout_in_progress"] is False
        workload.status.available_replicas = None
        assert (await client.post("rollout-restart")).status_code == 409
        workload.spec.replicas = workload.status.replicas = workload.status.updated_replicas = 0
        assert (await client.get("pods")).json()["expected_replicas"] == 0


@pytest.mark.parametrize("kind", ["StatefulSet", "Deployment"])
async def test_concurrent_rollout_uses_the_read_resource_version(app, kind):
    apps, _ = memory_workload(app, kind)
    patch = apps.patch_namespaced_deployment if kind == "Deployment" else apps.patch_namespaced_stateful_set
    both_read = asyncio.Barrier(2)
    version = "rv-7"

    async def apply(name, namespace, *, body, **kwargs):
        nonlocal version
        await asyncio.wait_for(both_read.wait(), timeout=5)
        if body.get("metadata", {}).get("resourceVersion", version) != version:
            raise ApiError(409)
        version = "rv-8"

    patch.side_effect = apply
    async with manager(app) as client:
        responses = await asyncio.gather(client.post("rollout-restart"), client.post("rollout-restart"))
    success, conflict = sorted(responses, key=lambda result: result.status_code)
    assert success.is_success
    assert conflict.status_code == 409 and conflict.json()["detail"] == "ROLLOUT_IN_PROGRESS"
    assert patch.await_count == 2


async def test_rollout_requires_resource_version(app):
    apps, workload = memory_workload(app, "Deployment")
    del workload.metadata.resource_version
    async with manager(app) as client:
        result = await client.post("rollout-restart")
    assert result.status_code == 503 and result.json()["detail"] == "WORKLOAD_UNAVAILABLE"
    apps.patch_namespaced_deployment.assert_not_called()


async def test_rollout_requires_existing_readable_workload(app):
    apps, _ = memory_workload(app, "Deployment")
    apps.read_namespaced_deployment.side_effect = ApiError(404)
    async with manager(app) as client:
        response = await client.post("rollout-restart")
        assert response.status_code == 404 and response.json()["detail"] == "WORKLOAD_NOT_FOUND"
        apps.read_namespaced_stateful_set.side_effect = ApiError(403)
        assert (await client.post("rollout-restart")).status_code == 503
    apps.read_namespaced_deployment.assert_awaited_once()
    apps.patch_namespaced_stateful_set.assert_not_called()
    apps.patch_namespaced_deployment.assert_not_called()


async def test_rolling_blocks_ready_restart_but_allows_idle_unready_pod(app, monkeypatch):
    k8s = app.state.sysctx.k8s
    pods, expected, _ = k8s.memory_pods.return_value
    k8s.memory_pods.return_value = pods, expected, True
    status = report("b")
    pods[1]["ready"] = False

    async def get(client, url, headers):
        return httpx.Response(200, request=httpx.Request("GET", url), json=status)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    async with manager(app) as client:
        response = await client.post("pods/a/restart")
        assert response.status_code == 409 and response.json()["detail"] == "ROLLOUT_IN_PROGRESS"
        assert (await client.post("pods/b/restart")).status_code == 503
        k8s.restart_memory_pod.assert_not_called()
        pods[1]["ip"] = "10.0.0.2"
        status["in_flight_requests"] = 1
        busy = await client.post("pods/b/restart")
        assert busy.status_code == 409 and busy.json()["detail"] == "POD_BUSY"
        k8s.restart_memory_pod.assert_not_called()
        status["in_flight_requests"] = 0
        assert (await client.post("pods/b/restart")).is_success
        k8s.restart_memory_pod.assert_awaited_once_with("b", "b-1")


async def test_restart_busy_or_replaced_never_deletes(app, monkeypatch):
    k8s = app.state.sysctx.k8s
    k8s.memory_pods.return_value[0][0]["ip"] = "10.0.0.1"
    status = report()

    async def get(client, url, headers):
        assert headers == AUTH and url.endswith(":8138/internal/v1/config/status")
        return httpx.Response(200, request=httpx.Request("GET", url), json=status)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    async with manager(app) as client:
        for counter in ("in_flight_requests", "active_background_tasks"):
            status[counter] = 1
            response = await client.post("pods/a/restart")
            assert response.status_code == 409 and response.json()["detail"] == "POD_BUSY"
            status[counter] = 0
        status["pod_uid"] = "replaced"
        assert (await client.post("pods/a/restart")).status_code == 503
        k8s.restart_memory_pod.assert_not_called()
        status.update(report())
        assert (await client.post("pods/a/restart")).is_success
        k8s.restart_memory_pod.assert_awaited_once_with("a", "a-1")


async def test_schema_checks_live_control_ports_and_rebuilds_cache(app, monkeypatch):
    ctx = app.state.sysctx
    pods, _, _ = ctx.k8s.memory_pods.return_value
    for pod, ip in zip(pods, ("127.0.0.1", "::1")):
        pod.update(ip=ip, ready=False)
    hashes = {"a": "v1", "b": "v1"}
    offline, legacy = set(), set()
    requests, statuses = [], []

    async def get(client, url, headers):
        assert headers == AUTH and ":8138/internal/v1/config/" in url
        name = "a" if "127.0.0.1" in url else "b"
        if name in offline:
            raise httpx.ConnectError("offline")
        request = httpx.Request("GET", url)
        if url.endswith("/schema"):
            requests.append(name)
            if name in legacy:
                return httpx.Response(404, request=request)
            data = {"properties": {"budget": {"type": "integer"}}, "schema_hash": hashes.get(name)}
        else:
            statuses.append(name)
            data = dict(report(name), apply_state="waiting", schema_hash=hashes.get(name),
                        pod_uid=next(p["pod_uid"] for p in pods if p["pod_name"] == name))
        return httpx.Response(200, request=request, json=data)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    async with manager(app) as client:
        async def read():
            return (await client.request("GET", "pods?include_schema=true")).raise_for_status().json()["schema_result"]

        first = await read()
        assert first["consistent"] and first["schema_hash"] == first["schema"]["schema_hash"] == "v1"
        assert await ctx.redis.exists(plane.SCHEMA)
        statuses.clear()
        ctx.k8s.memory_pods.reset_mock()
        combined = (await client.request("GET", "pods?include_schema=true")).raise_for_status().json()
        ctx.k8s.memory_pods.assert_awaited_once()
        assert sorted(statuses) == ["a", "b"] and len(requests) == 2
        assert combined["schema_result"] == first
        assert {p["pod_name"] for p in combined["pods"]} == {"a", "b"}
        await ctx.redis.delete(plane.SCHEMA)
        assert await read() == first and len(requests) == 4
        offline.add("a")
        assert await read() == {"consistent": False, "reason": "schema_unavailable"}
        offline.clear()
        hashes["b"] = "v2"
        assert await read() == {"consistent": False, "reason": "mixed_versions"}
        hashes["a"] = None
        assert (await read())["reason"] == "schema_unavailable"
        hashes["a"] = "v2"
        legacy.add("b")
        assert (await read())["reason"] == "schema_unavailable"
        legacy.clear()
        assert (await read())["schema_hash"] == "v2"
        pods.pop()
        assert await read() == {"consistent": False, "reason": "missing_replicas"}


@pytest.mark.parametrize("client_type", [FakeK8sPodClient, SubprocessPodClient])
async def test_missing_memory_inventory_on_non_k8s_clients(app, client_type):
    ctx = app.state.sysctx
    ctx.k8s = client_type()
    async with manager(app) as client:
        responses = [
            await client.get("pods"),
            await client.post("dispatch", json=snapshot(1)),
            await client.post("reconcile", headers=AUTH, json=report()),
            await client.post("pods/a/restart"),
            await client.post("rollout-restart"),
        ]
    for response in responses:
        assert response.status_code == 503 and response.json()["detail"] == "INVENTORY_UNAVAILABLE"
    assert not await ctx.redis.exists(plane.SNAPSHOT)


async def test_inventory_only_client_checks_busy_before_restart_capability(app, monkeypatch):
    ctx = app.state.sysctx
    ctx.k8s = SimpleNamespace(memory_pods=ctx.k8s.memory_pods)
    ctx.k8s.memory_pods.return_value[0][0]["ip"] = "10.0.0.1"
    status = report()

    async def get(client, url, headers):
        return httpx.Response(200, request=httpx.Request("GET", url), json=status)

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    async with manager(app) as client:
        assert (await client.request("GET", "pods")).status_code == 200
        status["in_flight_requests"] = 1
        busy = await client.post("pods/a/restart")
        assert busy.status_code == 409 and busy.json()["detail"] == "POD_BUSY"
        status["in_flight_requests"] = 0
        for path in ("pods/a/restart", "rollout-restart"):
            response = await client.post(path)
            assert response.status_code == 404 and response.json()["detail"] == "WORKLOAD_NOT_FOUND"


async def test_inventory_api_failure_and_closed_client(app):
    memory_workload(app, "StatefulSet")
    k8s = app.state.sysctx.k8s
    async with manager(app) as client:
        k8s.list_pods_api.side_effect = ApiError(403)
        result = await client.get("pods")
        assert result.status_code == 503 and result.json()["detail"] == "INVENTORY_UNAVAILABLE"
        await k8s.close()
        with pytest.raises(plane.DeployFailed):
            await k8s.restart_memory_pod("a", "a-1")


async def test_memory_pods_handles_missing_pod_status(app):
    memory_workload(app, "StatefulSet")
    k8s = app.state.sysctx.k8s
    k8s.list_pods_api.return_value = SimpleNamespace(items=[SimpleNamespace(
        metadata=SimpleNamespace(name="a", uid="a-1", deletion_timestamp=None),
        status=None,
    )])
    pods, expected, rolling = await k8s.memory_pods()
    assert (expected, rolling) == (2, False)
    assert pods == [{
        "pod_name": "a", "pod_uid": "a-1", "ip": None, "ephemeral": False,
        "phase": None, "restarts": 0, "started_at": None, "ready": False,
    }]


@pytest.mark.parametrize("failure,code,detail", [
    (ApiError(404), 404, "UNKNOWN_POD"), (ApiError(409), 409, "POD_CHANGED"),
    (ApiError(412), 409, "POD_CHANGED"), (ApiError(403), 503, "WORKLOAD_UNAVAILABLE"),
    (OSError(), 503, "WORKLOAD_UNAVAILABLE"),
])
async def test_restart_delete_race_and_api_failure(app, monkeypatch, failure, code, detail):
    memory_workload(app, "StatefulSet")
    k8s = app.state.sysctx.k8s
    k8s.delete_pod_api.side_effect = failure
    pod = {"pod_name": "a", "pod_uid": "a-1", "ready": True}
    monkeypatch.setattr(k8s, "memory_pods", AsyncMock(return_value=([pod], 1, False)))
    monkeypatch.setattr(plane.ConfigPlane, "contact", AsyncMock(return_value=plane.Report(**report())))
    async with manager(app) as client:
        result = await client.post("pods/a/restart")
    assert result.status_code == code and result.json()["detail"] == detail
    delete = k8s.delete_pod_api
    delete.assert_awaited_once()
    assert delete.call_args.kwargs["body"].preconditions.uid == "a-1"
