# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Local two-replica acceptance. Run with both runtime apps and Memory on PYTHONPATH.

Uses loopback IPv4/IPv6 port 8138, temporary SQLite, fakeredis without Lua, the
real Manager HTTP client and EE HTTP handlers. Pass --long-request to check
restart protection during a real 121s HTTP request.
"""
import asyncio
import logging
import os
import runpy
import socket
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest import mock

import httpx
import jiuwen_memory
import uvicorn
from agent_runtime.config_plane import ConfigPlane, router
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI, HTTPException
from jiuwen_memory.config.host_schema import HOST_CONFIG_SCHEMA
from jiuwen_memory.config.host_snapshot import HostSnapshots
from jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider import (
    AgentMemoryMemoryProvider,
)
from manager_server.core.application_config.memory_native import parse_memory_config
from manager_server.core.application_config.memory_service import (
    MemoryConfigQuery,
    MemoryEdit,
    MemoryService,
)
from manager_server.core.instance.instance_service import apply_health_probe_result
from manager_server.infrastructure.config import settings
from manager_server.infrastructure.db import create_db_handler
from manager_server.infrastructure.utils import utc_now
from manager_server.models.table_init import init_all_tables

EE = Path(jiuwen_memory.__file__).resolve().parents[1] / "docker/jiuwenswarm-ee"
entry = runpy.run_path(str(EE / "serve.py"))
auth = {"Authorization": "Bearer data", "X-Org-Id": "test", "X-Principal-Type": "user",
        "X-Principal-Id": "sample", "X-Space-Id": "main"}


class LoopbackServer(ThreadingHTTPServer):
    # Each prefetch opens several concurrent connections for search and supporting documents.
    request_queue_size = 64


class LoopbackV6(LoopbackServer):
    address_family = socket.AF_INET6


@contextmanager
def listen(ip, port, handler):
    cls = LoopbackV6 if ":" in ip else LoopbackServer
    with cls((ip, port), handler) as server:
        worker = Thread(target=server.serve_forever, args=(0.05,))
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


def check(condition, message):
    if not condition:
        raise AssertionError(message)


async def exercise(directory, stack):
    hosts, pods = [], []
    for index, ip in enumerate(["127.0.0.1", "::1"]):
        root = directory / str(index)
        root.mkdir()
        path = root / "config.yml"
        path.write_text((EE / "config.example.yml").read_text().replace("/app/agent-memory/data", str(root)))
        name, uid = f"agent-memory-{index}", str(index)
        base_embedder, index_probe = entry["vector_baseline"](str(path))
        host = HostSnapshots(
            root / ".host", name, uid, lambda h, c, path=path: entry["build_server"](str(path), "data", h, c),
            base_embedder=base_embedder, index_probe=index_probe,
        )
        hosts.append(host)
        stack.enter_context(listen(ip, 8138, entry["control_handler"](host, "control")))
        pods.append({"ip": ip, "pod_name": name, "pod_uid": uid,
                     "ephemeral": False, "ready": False, "phase": "Running"})

    async def inventory():
        return pods, 2, False

    app = FastAPI()
    app.include_router(router)
    cache = FakeRedis()
    app.state.sysctx = SimpleNamespace(redis=cache, k8s=SimpleNamespace(memory_pods=inventory))
    plane = ConfigPlane(app.state.sysctx)
    sock = stack.enter_context(socket.socket())
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    runtime = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    task = asyncio.create_task(runtime.serve(sockets=[sock]))
    db = create_db_handler(settings.model_copy(update={"db_type": "sqlite", "sqlite_path": str(directory / "db")}))
    try:
        await db.connect()
        await init_all_tables(db)
        now = utc_now()
        await db.create("instance_info", {"cluster_id": "c", "cluster_name": "test",
            "gateway_host": "unused", "runtime_host": url, "runtime_status": "online",
            "created_by": "test", "created_at": now, "updated_at": now})
        await db.create("model_template", {"template_id": "m", "template_name": "test",
            "model_provider": "OpenAI", "model_id": "one", "api_base": "https://example.test",
            "api_key": "private-value", "model_type": ["chat"], "enabled": True, "created_at": now, "updated_at": now})
        service = MemoryService(db)
        first, other = hosts
        check(not first.server and not other.server, "Expected both replicas to wait for initial configuration")

        async def publish(level, key, version, patch, *, expected_mode=None):
            args = ("c", level, key, version, "test")
            preview = await service.edit(MemoryEdit(*args, patch=patch, dry_run=True))
            if expected_mode and preview["counts"][expected_mode] != len(pods):
                raise AssertionError(f"Expected {expected_mode} for both replicas, got {preview['counts']}")
            return await service.edit(MemoryEdit(
                *args, patch=patch, expected_release=preview["release_revision"],
                expected_schema_hash=preview["schema_hash"], expected_template_versions=preview["template_versions"],
                expected_impact_hash=preview["impact_hash"],
            ))

        state = await service.config("c", MemoryConfigQuery(include_fields=True))
        check(state["schema"] == HOST_CONFIG_SCHEMA and state["publish_allowed"],
              "Live schema is missing or does not allow publication")
        imported = await parse_memory_config(db, "c", (EE / "config.example.yml").read_text())
        check(imported["spec"]["recall_max"] == 100 and not imported["unmatched"],
              "Example import lost the retrieval limit or a binding")
        result = await publish("cluster", "c", 0, {"max_concurrent": 4})
        check(result["status"] == "succeeded", "Initial release failed")
        for pod in pods:
            pod["ready"] = True
        with mock.patch.object(first, "apply_host_snapshot", side_effect=ValueError("rejected")):
            pushed = await publish("pod", first.name, 0, {"llm_template_id": "m", "max_concurrent": 32})
        if first.status()["apply_state"] != "synced" or first.applied != 1:
            raise AssertionError("The rejected release should leave the first Pod on R1")
        for report in (pushed, await service.config("c", MemoryConfigQuery(limit=1)), await service.sync("c")):
            if report["status"] != "partial_failed" or report["pods"][0]["apply_state"] != "apply_failed":
                raise AssertionError("Refresh or heartbeat lost the rejection of R2")
        if (await service.sync("c", push=True))["status"] != "succeeded":
            raise AssertionError("Retry did not clear the rejection of R2")
        check(first.guard.max_concurrent == 32 and other.guard.max_concurrent == 4,
              "The Pod override did not stay local")
        if b"private-value" in await cache.get(plane.snapshot_key):
            raise AssertionError("Redis snapshot contains a plaintext credential")
        check("private-value" not in str(await service.config("c", MemoryConfigQuery(limit=10))),
              "Configuration exposed an unmasked template credential")
        first.server.start()

        base_handler = first.server.handler_cls()

        def _handle_post(self):
            # Provide the identity headers normally supplied by the AgentServer.
            for key, value in auth.items():
                if key.startswith("X-"):
                    self.headers[key] = value
            base_handler.do_POST(self)

        upstream_cls = type("Upstream", (base_handler,), {"do_POST": _handle_post})

        port = stack.enter_context(listen("127.0.0.1", 0, upstream_cls))
        base = f"http://127.0.0.1:{port}"
        provider = AgentMemoryMemoryProvider(base_url=base, api_key="data", space="main",
                                             identity_org="test", identity_user="sample")
        await provider.initialize(user_id="sample", scope_id="main", session_id="one")
        searches = []
        send = httpx.AsyncClient.send

        async def record_search(client, request, **kwargs):
            response = await send(client, request, **kwargs)
            if request.url.path == "/v1/search":
                searches.append(response.is_success and "items" in response.json())
            return response

        try:
            with mock.patch.object(httpx.AsyncClient, "send", record_search):
                await asyncio.gather(*(provider.prefetch("sample", project="default") for _ in range(5)))
            check(searches == [True] * 5, "Expected five successful search responses")
        finally:
            await provider.shutdown()
        async with httpx.AsyncClient(base_url=base, headers=auth, trust_env=False) as data:
            async def busy_restart():
                try:
                    await service.runtime("c", f"pods/{first.name}/restart")
                except HTTPException as exc:
                    check(exc.status_code == 409 and exc.detail == "POD_BUSY",
                          "Busy Pod restart was not rejected as POD_BUSY")
                else:
                    raise AssertionError("busy restart accepted")
            body = b'{"scope":{"org":"test","space":"main","user":"sample"}}'

            async def slow_body():
                # Keep the connection active within the server's 30s per-read timeout.
                for _ in range(6):
                    yield b" "
                    await asyncio.sleep(20.2 if "--long-request" in sys.argv else 0.05)
                await busy_restart()
                yield body

            response = await data.post("/v1/list", headers={"Content-Length": str(len(body) + 6),
                "Content-Type": "application/json"}, content=slow_body(), timeout=135)
            check(response.status_code == 200, "The in-flight request did not complete")
            with first.source.pin(background=True):
                await busy_restart()
            pods[0]["ip"] = None
            await service.mutate_template("llm_template_id", "m", {"enabled": False})
            check((await service.sync("c"))["status"] == "partial_failed",
                  "Offline replica was not reported as a partial failure")
            try:
                await publish("pod", other.name, 0, {"max_concurrent": 8})
            except HTTPException as exc:
                check(exc.status_code == 503 and exc.detail["reason"] == "schema_unavailable",
                      "Preview during an outage must reject the unavailable schema")
            else:
                raise AssertionError("manual publication accepted during outage")
            pods[0]["ip"] = "127.0.0.1"
            async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
                reply = await client.post("/api/v1/config-plane/reconcile",
                    headers={"Authorization": "Bearer control"}, json=first.status())
                first.apply_host_snapshot(**reply.raise_for_status().json())
            check((await service.sync("c"))["status"] == "succeeded", "Replica did not converge after reconcile")
            denied = await data.post("/v1/add", json={})
            check(denied.status_code == 403 and denied.json()["error"] == "MODEL_DISABLED",
                  "Disabled model still accepted a write")
        await publish("pod", other.name, 0, {"max_concurrent": 8})
        check(other.guard.max_concurrent == 8, "Second Pod lost its concurrency override")
        await cache.delete(plane.snapshot_key, plane.status_key, plane.schema_key)
        await apply_health_probe_result(db, cluster_id="c", service_type="runtime", alive=True)
        if not await cache.exists(plane.snapshot_key) or await cache.hlen(plane.status_key) != 2:
            raise AssertionError("Heartbeat did not rebuild the snapshot and both Pod reports")
        good = first.good
        result = await publish("cluster", "c", 1, {
            "rerank_enabled": False, "capacity": 1, "refill_per_sec": 0.001,
        })
        if not await cache.exists(plane.schema_key):
            raise AssertionError("Schema cache was not rebuilt")
        check(all(p["apply_state"] == "restart_required" for p in result["pods"]),
              "Mixed release must require a restart on both Pods")
        check(all(p["restart_required_fields"] == ["rerank_enabled"] for p in result["pods"]),
              "Unexpected pending restart fields")
        check(first.limiter.allow("mixed") and not first.limiter.allow("mixed"),
              "Hot rate limit did not take effect")
        check(first.good == good and first.applied < first.accepted,
              "Mixed release replaced the last applied snapshot")
        for change, mode, state in (
            ({"rerank_enabled": False, "capacity": 8}, "restart_required", "restart_required"),
            ({"capacity": 8}, "hot", "synced"),
            ({"rerank_enabled": False}, "restart_unknown", "restart_required"),
        ):
            result = await publish("cluster", "c", result["release_revision"], change, expected_mode=mode)
            if any(p["apply_state"] != state for p in result["pods"]):
                raise AssertionError(f"Memory did not reach {state} after previewing {mode}")
        first.server.close(wait=True)
        restarted = HostSnapshots(directory / "0" / ".host", first.name, "new-uid", first.build,
                                  base_embedder=first.base_embedder, index_probe=first.index_probe)
        hosts[0] = restarted
        restarted.apply_host_snapshot(**restarted.desired)
        check(restarted.status()["apply_state"] == "synced", "Restarted Pod did not converge")
        check(restarted.applied == first.accepted and restarted.good == restarted.desired,
              "Restarted Pod did not apply its accepted snapshot")
        check(restarted.boot["rerank_enabled"] is False, "Restarted Pod did not restore the disabled reranker")
        logging.getLogger(__name__).info(
            "PASS: two EE replicas, hot update, five concurrent prefetch calls, "
            "busy restart, disable, reconcile, Redis recovery, mixed release and restart",
        )
    finally:
        runtime.should_exit = True
        await task
        await db.disconnect()
        await cache.aclose()
        for host in hosts:
            if host.server:
                host.server.close(wait=True)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    os.environ["NO_PROXY"] = "127.0.0.1,::1"
    os.environ["AGENT_MEMORY_CONTROL_TOKEN"] = "control"
    os.environ["AGENT_MEMORY_MANAGER_TOKEN"] = "manager"
    with tempfile.TemporaryDirectory() as temporary, ExitStack() as resources:
        asyncio.run(exercise(Path(temporary), resources))
