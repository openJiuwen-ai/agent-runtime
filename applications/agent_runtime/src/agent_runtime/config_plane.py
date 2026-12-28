# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Memory configuration relay. Only the encrypted declaration survives a Runtime restart."""
import asyncio
import base64
import hashlib
import hmac
import json
import os
from typing import Literal

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from openjiuwen_runtime.foundation.config_contract.pod_config import (
    merge_pod_desired_config,
)
from pydantic import BaseModel, Field
from redis.exceptions import RedisError, WatchError

from .config import user_key_prefix
from .errors import DeployFailed
from .resource_manager.k8s import (
    MemoryPodChanged,
    MemoryPodNotFound,
    MemoryWorkloadNotFound,
    RolloutInProgress,
)

SNAPSHOT = "{config_plane}:snapshot:agentmemory"
STATUS = "{config_plane}:status:agentmemory"
SCHEMA = "{config_plane}:schema:agentmemory"


async def _redis_errors():
    try:
        yield
    except RedisError:
        raise HTTPException(503, "CONFIG_PLANE_UNAVAILABLE") from None


async def _require_manager(request: Request):
    token = os.getenv("AGENT_MEMORY_MANAGER_TOKEN")
    if not token or token == os.getenv("AGENT_MEMORY_CONTROL_TOKEN"):
        raise HTTPException(503, "CONFIG_PLANE_UNAVAILABLE")
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {token}".encode()):
        raise HTTPException(403, "MANAGER_TOKEN_REQUIRED")


router = APIRouter(prefix="/api/v1/config-plane", dependencies=[Depends(_redis_errors)])
management = APIRouter(dependencies=[Depends(_require_manager)])


class EmbedderIdentity(BaseModel):
    provider: str
    model: str
    dimension: int = Field(gt=0)


class Report(BaseModel):
    pod_name: str
    pod_uid: str
    schema_hash: str | None = None
    accepted_release_revision: int = 0
    applied_release_revision: int = 0
    apply_state: Literal["waiting", "synced", "restart_required", "apply_failed", "stopping"]
    restart_required_fields: list[str] = Field(default_factory=list)
    embedder: EmbedderIdentity | None = None
    has_existing_vector_index: bool | None = None
    uses_deployment_embedder: bool = False
    in_flight_requests: int = Field(ge=0)
    active_background_tasks: int = Field(ge=0)


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _versions(state):
    return state.get("accepted_release_revision", 0), state.get("applied_release_revision", 0)


def _obsolete_fields(items, fields):
    live = {p["pod_uid"] for p in items}
    return [field for field in fields
            if (field.decode() if isinstance(field, bytes) else field).removeprefix("rejected:") not in live]


class ConfigPlane:
    def __init__(self, ctx):
        self.redis, self.k8s = ctx.redis, ctx.k8s
        prefix = user_key_prefix()
        self.snapshot_key = prefix + SNAPSHOT
        self.status_key = prefix + STATUS
        self.schema_key = prefix + SCHEMA
        self.token = os.getenv("AGENT_MEMORY_CONTROL_TOKEN", "")
        if not self.token:
            raise HTTPException(503, "CONFIG_PLANE_UNAVAILABLE")
        # Reject unsupported runtimes before dispatch can store a snapshot.
        self.memory_pods = getattr(self.k8s, "memory_pods", None)
        if self.memory_pods is None:
            raise HTTPException(503, "INVENTORY_UNAVAILABLE")
        key = hashlib.sha256(b"config-plane-v1\0" + self.token.encode()).digest()
        self.cipher = Fernet(base64.urlsafe_b64encode(key))

    def decode(self, raw):
        try:
            return json.loads(self.cipher.decrypt(raw)) if raw else None
        except InvalidToken:
            # Secret rotation: let Manager repopulate the cache.
            return None

    async def publish(self, snapshot):
        value = self.cipher.encrypt(_encode(snapshot))
        async with self.redis.pipeline(transaction=True) as pipe:
            while True:
                try:
                    await pipe.watch(self.snapshot_key)
                    current = self.decode(await pipe.get(self.snapshot_key))
                    if current and current["release_revision"] >= snapshot["release_revision"]:
                        if current == snapshot:
                            return
                        raise HTTPException(409, "STALE_REVISION")
                    pipe.multi()
                    pipe.set(self.snapshot_key, value)
                    await pipe.execute()
                    return
                except WatchError:
                    continue

    async def inventory(self, *, with_status=False):
        try:
            items, expected, rolling = await self.memory_pods()
        except (OSError, DeployFailed, MemoryWorkloadNotFound):
            raise HTTPException(503, "INVENTORY_UNAVAILABLE") from None
        if with_status:
            # A dispatch may hold an old Pod list. Defer pruning until its version is checked.
            return items, expected, rolling, await self.redis.hgetall(self.status_key)
        stale = _obsolete_fields(items, await self.redis.hkeys(self.status_key))
        if stale:
            await self.redis.hdel(self.status_key, *stale)
        return items, expected, rolling, None

    async def require_current(self, redis, push):
        current = self.decode(await redis.get(self.snapshot_key))
        if current != push:
            raise HTTPException(409, "STALE_REVISION")

    async def remember(self, *reports, push=None, rejected=(), stale=()):
        # Commit a fan-out together so sibling Pods never invalidate each other's WATCH.
        states = {report.pod_uid: report.model_dump() for report in reports}
        uids = [*states, *rejected]
        if not uids and not stale:
            return
        fields = uids + [f"rejected:{uid}" for uid in states]
        async with self.redis.pipeline(transaction=True) as pipe:
            while True:
                try:
                    await pipe.watch(self.status_key, self.snapshot_key)
                    if push:
                        await self.require_current(pipe, push)
                    values = await pipe.hmget(self.status_key, fields) if fields else []
                    cached = dict(zip(fields, values))
                    pipe.multi()
                    if stale:
                        pipe.hdel(self.status_key, *stale)
                    for uid in uids:
                        previous = json.loads(cached[uid]) if cached[uid] else {}
                        marker = f"rejected:{uid}"
                        if uid not in states:
                            if previous.get("accepted_release_revision", 0) < push["release_revision"]:
                                pipe.hset(self.status_key, marker, push["release_revision"])
                            continue
                        state = states[uid]
                        if _versions(previous) > _versions(state):
                            continue
                        pipe.hset(self.status_key, uid, _encode(state))
                        if cached[marker] and state["accepted_release_revision"] >= int(cached[marker]):
                            pipe.hdel(self.status_key, marker)
                    await pipe.execute()
                    return
                except WatchError:
                    continue

    async def contact(self, client, pod, snapshot=None, *, schema=False):
        ip = pod.get("ip")
        if not ip:
            raise HTTPException(503, "POD_UNAVAILABLE")
        host = f"[{ip}]" if ":" in ip else ip
        base = f"http://{host}:8138/internal/v1/config/"
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            if schema:
                response = await client.get(base + "schema", headers=headers)
                response.raise_for_status()
                return response.json()
            if snapshot:
                response = await client.post(base + "apply", headers=headers,
                                             json=merge_pod_desired_config(snapshot, pod))
            else:
                response = await client.get(base + "status", headers=headers)
            if snapshot and response.status_code in (400, 422):
                raise HTTPException(400, "CONFIG_APPLY_FAILED")
            response.raise_for_status()
            report = Report.model_validate(response.json())
            if report.pod_uid == pod["pod_uid"] and report.pod_name == pod["pod_name"]:
                return report
        except (httpx.HTTPError, ValueError):
            pass
        raise HTTPException(503, "POD_UNAVAILABLE")

    async def schema(self, client, items, expected, reports):
        if not items or len(items) < expected:
            return {"consistent": False, "reason": "missing_replicas"}
        unavailable = {"consistent": False, "reason": "schema_unavailable"}
        # A cached hash on an unreachable Pod cannot prove live :8138 availability.
        if any(r["apply_state"] == "unreachable" or not r.get("schema_hash") for r in reports):
            return unavailable
        hashes = {r["schema_hash"] for r in reports}
        if len(hashes) != 1:
            return {"consistent": False, "reason": "mixed_versions"}
        digest = hashes.pop()
        uids = sorted(p["pod_uid"] for p in items)
        raw = await self.redis.get(self.schema_key)
        cached = json.loads(raw) if raw else {}
        if cached.get("schema_hash") == digest and cached.get("pod_uids") == uids:
            document = cached["schema"]
        else:
            documents = await asyncio.gather(*(self.contact(client, p, schema=True) for p in items),
                                             return_exceptions=True)
            for doc in documents:
                if not isinstance(doc, dict) or not doc.get("schema_hash"):
                    return unavailable
                if doc["schema_hash"] != digest:
                    return {"consistent": False, "reason": "mixed_versions"}
                if not isinstance(doc.get("properties"), dict) or not doc["properties"]:
                    return unavailable
            document = documents[0]
            payload = _encode({"schema": document, "schema_hash": digest, "pod_uids": uids})
            await self.redis.set(self.schema_key, payload)
        return {"consistent": True, "schema_hash": digest, "schema": document}

    async def collect(self, push=None, *, include_schema=False):
        items, expected, rolling, cached = await self.inventory(with_status=True)
        current = push or self.decode(await self.redis.get(self.snapshot_key))
        revision = current and current["release_revision"]
        reports, failures = [], []

        async def read(pod):
            if push:
                await self.require_current(self.redis, push)
            uid = pod["pod_uid"]
            # A status report for the old version must not overwrite a rejected push.
            rejection = f"rejected:{uid}"
            rejected = int(cached.get(rejection.encode()) or cached.get(rejection) or 0)
            try:
                receipt = await self.contact(client, pod, push)
            except HTTPException as exc:
                last = cached.get(uid.encode()) or cached.get(uid)
                state = json.loads(last) if last else {}
                state["apply_state"] = "apply_failed" if exc.status_code == 400 else "unreachable"
                if exc.status_code == 400:
                    failures.append(uid)
            else:
                reports.append(receipt)
                state = receipt.model_dump()
                if rejected == revision and receipt.accepted_release_revision < rejected:
                    state["apply_state"] = "apply_failed"
            return {**{k: v for k, v in pod.items() if k != "ip"}, **state}

        report = {"service_kind": "agentmemory", "expected_replicas": expected,
                  "rollout_in_progress": rolling, "current_release_revision": revision}
        async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
            results = await asyncio.gather(*(read(p) for p in items))
            await self.remember(*reports, push=push, rejected=failures, stale=_obsolete_fields(items, cached))
            if include_schema:
                report["schema_result"] = await self.schema(client, items, expected, results)
        report["pods"] = results
        report["max_existing_revision"] = max(
            [revision or 0] + [p.get("accepted_release_revision", 0) for p in results])
        if push:
            await self.require_current(self.redis, push)
        return report


@management.post("/dispatch")
async def dispatch(request: Request):
    plane = ConfigPlane(request.app.state.sysctx)
    try:
        snapshot = await request.json()
        if not isinstance(snapshot, dict) or snapshot.pop("service_kind", "agentmemory") != "agentmemory":
            raise ValueError
        revision, profiles = snapshot.get("release_revision"), snapshot.get("profiles")
        if not isinstance(revision, int) or isinstance(revision, bool) or revision <= 0:
            raise ValueError
        if not isinstance(profiles, list) or not profiles:
            raise ValueError
        for profile in profiles:
            if not isinstance(profile, dict) or profile.get("target_type") not in ("cluster", "pod"):
                raise ValueError
            if not isinstance(profile.get("target_key"), str) or not isinstance(profile.get("spec"), dict):
                raise TypeError
    except (TypeError, ValueError):
        raise HTTPException(400, "INVALID_SNAPSHOT") from None
    await plane.publish(snapshot)
    return await plane.collect(snapshot)


@management.get("/pods")
async def pods(request: Request, include_schema: bool = False):
    return await ConfigPlane(request.app.state.sysctx).collect(include_schema=include_schema)


@router.post("/reconcile")
async def reconcile(request: Request, report: Report):
    plane = ConfigPlane(request.app.state.sysctx)
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(),
                               f"Bearer {plane.token}".encode()):
        raise HTTPException(403, "CONTROL_TOKEN_REQUIRED")
    items, _, _, _ = await plane.inventory()
    identity = report.pod_name, report.pod_uid
    pod = next((p for p in items if (p["pod_name"], p["pod_uid"]) == identity), None)
    if not pod:
        raise HTTPException(403, "UNKNOWN_POD")
    await plane.remember(report)
    snapshot = plane.decode(await plane.redis.get(plane.snapshot_key))
    if not snapshot or snapshot["release_revision"] < report.accepted_release_revision:
        # A re-registered cluster may have a newer Desired on PVC than in Redis.
        raise HTTPException(503, "CONFIG_PLANE_SYNCING")
    if (report.accepted_release_revision == snapshot["release_revision"]
            and report.apply_state in ("synced", "restart_required")):
        return {}
    return merge_pod_desired_config(snapshot, pod)


@management.post("/rollout-restart")
async def rollout_restart(request: Request):
    plane = ConfigPlane(request.app.state.sysctx)
    rollout = getattr(plane.k8s, "rollout_restart_memory", None)
    if rollout is None:
        raise HTTPException(404, "WORKLOAD_NOT_FOUND")
    try:
        return await rollout()
    except RolloutInProgress:
        raise HTTPException(409, "ROLLOUT_IN_PROGRESS") from None
    except MemoryWorkloadNotFound:
        raise HTTPException(404, "WORKLOAD_NOT_FOUND") from None
    except (OSError, DeployFailed):
        raise HTTPException(503, "WORKLOAD_UNAVAILABLE") from None


@management.post("/pods/{name}/restart")
async def restart(request: Request, name: str):
    plane = ConfigPlane(request.app.state.sysctx)
    items, _, rolling, _ = await plane.inventory()
    pod = next((p for p in items if p["pod_name"] == name), None)
    if not pod:
        raise HTTPException(404, "UNKNOWN_POD")
    if rolling and pod["ready"]:
        raise HTTPException(409, "ROLLOUT_IN_PROGRESS")
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        status = await plane.contact(client, pod)
    await plane.remember(status)
    if status.in_flight_requests or status.active_background_tasks:
        raise HTTPException(409, "POD_BUSY")
    restart_pod = getattr(plane.k8s, "restart_memory_pod", None)
    if restart_pod is None:
        raise HTTPException(404, "WORKLOAD_NOT_FOUND")
    try:
        await restart_pod(name, pod["pod_uid"])
    except MemoryPodNotFound:
        raise HTTPException(404, "UNKNOWN_POD") from None
    except MemoryPodChanged:
        raise HTTPException(409, "POD_CHANGED") from None
    except (OSError, DeployFailed):
        raise HTTPException(503, "WORKLOAD_UNAVAILABLE") from None
    return {"pod_name": name, "restarting": True}


router.include_router(management)
