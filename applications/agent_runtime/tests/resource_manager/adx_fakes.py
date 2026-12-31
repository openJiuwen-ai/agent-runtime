"""Shared ADX transport and projection fixtures for provider and restart tests."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx

from agent_runtime.resource_manager.adx_client import (
    AdxPodClient,
)

API_BASE = "https://api.adx.test"
INGRESS_BASE = "https://ingress.adx.test"
API_KEY = "api-secret-key"
INGRESS_KEY = "ingress-secret-key"


# ---------------------------------------------------------------- 假 ADX 服务端


def b64_json(value) -> str:
    return base64.b64encode(json.dumps(value).encode("utf-8")).decode("ascii")


def envelope(data=None, *, code: int = 200, message: str = "ok") -> dict:
    return {
        "code": code,
        "message": message,
        "data": None if data is None else b64_json(data),
    }


def adx_error(
    status: int,
    code: str,
    retry: str,
    outcome: str,
    *,
    message: str = "failed",
    **extra,
) -> dict:
    return {
        "code": status,
        "message": message,
        "data": None,
        "error": {
            "code": code,
            "retry": retry,
            "outcome": outcome,
            "requestId": "req-x",
            **extra,
        },
    }


class FakeAdx:
    """最小 ADX 管理面 + 原生 Ingress 假实现（线程内同步 handler，供 MockTransport）。"""

    def __init__(self) -> None:
        self.api_requests: list[httpx.Request] = []
        self.ingress_requests: list[httpx.Request] = []
        self.create_bodies: list[dict] = []
        self.volume_bodies: list[dict] = []
        self.delete_paths: list[str] = []
        self.environments: dict[str, dict] = {}
        self.volumes: dict[str, dict] = {}
        self.create_handler = None
        self.delete_handler = None
        self.instances_handler = None
        self.volume_handler = None
        self.ingress_handler = None
        self.ingress_status = 200
        self.ingress_statuses: list[int] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # -- 请求分发 --------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(API_BASE):
            self.api_requests.append(request)
            if request.headers.get("x-auth") != API_KEY:
                return httpx.Response(
                    401, json=adx_error(401, "UNAUTHENTICATED", "never", "not_started")
                )
            path = request.url.path
            if request.method == "POST" and path == "/api/environment/v1/environments":
                body = json.loads(request.content)
                self.create_bodies.append(body)
                if self.create_handler is not None:
                    return self.create_handler(request, body)
                return self.default_create(request, body)
            if request.method == "POST" and path == "/api/environment/v1/volumes":
                body = json.loads(request.content)
                self.volume_bodies.append(body)
                if self.volume_handler is not None:
                    return self.volume_handler(request, body)
                existing = self.volumes.get(body["id"])
                if existing is None:
                    existing = {
                        "uid": f"uid-{body['id']}",
                        "spec": dict(body),
                        "revision": 1,
                    }
                    self.volumes[body["id"]] = existing
                return httpx.Response(200, json=envelope(existing))
            if (
                request.method == "DELETE"
                and path.startswith("/api/environment/v1/environments/")
            ):
                env_id = path.rsplit("/", 1)[-1]
                self.delete_paths.append(env_id)
                if self.delete_handler is not None:
                    return self.delete_handler(request, env_id)
                self.environments.pop(env_id, None)
                return httpx.Response(200, json=envelope(None))
            if request.method == "GET" and path == "/api/instances":
                instance_id = request.url.params.get("instance_id")
                if self.instances_handler is not None:
                    return self.instances_handler(request, instance_id)
                view = self.environments.get(instance_id)
                if view is None:
                    return httpx.Response(
                        404,
                        json=adx_error(
                            404,
                            "NOT_FOUND",
                            "never",
                            "terminal",
                            message="environment or node not found",
                            environmentId=instance_id,
                        ),
                    )
                return httpx.Response(200, json=[view])
            return httpx.Response(
                404, json=adx_error(404, "NOT_FOUND", "never", "terminal")
            )
        if url.startswith(INGRESS_BASE):
            self.ingress_requests.append(request)
            if request.headers.get("x-auth") != INGRESS_KEY:
                return httpx.Response(401, text="unauthorized")
            if self.ingress_handler is not None:
                return self.ingress_handler(request)
            status = (
                self.ingress_statuses.pop(0)
                if self.ingress_statuses
                else self.ingress_status
            )
            if status == 200:
                return httpx.Response(200, json={"ok": True})
            return httpx.Response(status, text=f"status {status}")
        raise AssertionError(f"unexpected request: {request.method} {url}")

    def default_create(
        self, request: httpx.Request, body: dict
    ) -> httpx.Response:
        namespace = body.get("namespace") or "default"
        env_id = f"{namespace}-{body['name']}"
        request_id = request.headers["x-request-id"]
        self.environments[env_id] = {
            "id": env_id,
            "status": "running",
            "failure": None,
        }
        return httpx.Response(
            200,
            json=envelope(
                {
                    "environmentId": env_id,
                    "status": "running",
                    "requestId": request_id,
                    "newlyCreated": True,
                }
            ),
        )


# ---------------------------------------------------------------- 测试夹具


def make_client(fake: FakeAdx | None = None, **overrides) -> tuple[AdxPodClient, FakeAdx]:
    fake = fake or FakeAdx()
    kwargs = {
        "api_url": API_BASE,
        "ingress_url": INGRESS_BASE,
        "api_key": API_KEY,
        "ingress_key": INGRESS_KEY,
        "namespace": "default",
        "name_prefix": "agentserver",
        "request_timeout": 5.0,
        "health_probe_timeout": 1.0,
        "transport": fake.transport(),
    }
    kwargs.update(overrides)
    return AdxPodClient(**kwargs), fake


def write_env_source(root: Path, kind: str, name: str, files: dict[str, str]) -> Path:
    base = root / kind / name
    base.mkdir(parents=True, exist_ok=True)
    for key, value in files.items():
        (base / key).write_text(value, encoding="utf-8")
    return base


RPC_DIGEST_VALUE = "a" * 64


def write_verifier_projection(tmp_path) -> None:
    write_env_source(
        tmp_path,
        "secret",
        "jiuwenswarm-agent-rpc-verifier",
        {"JIUWENSWARM_AGENT_RPC_TOKEN_SHA256": RPC_DIGEST_VALUE},
    )
