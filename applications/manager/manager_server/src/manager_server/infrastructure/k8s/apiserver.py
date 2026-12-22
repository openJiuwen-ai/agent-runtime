# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""把宿主机 kubeconfig / API Server 地址改写成当前进程真正能连上的入口。

部署机会把 ``~/.kube/config`` 原样注入 manager-server。其中 ``server`` 常见写法：
- 节点主机名（只写在节点 ``/etc/hosts``，Pod 内 CoreDNS 解析不到）
- ``127.0.0.1`` / ``localhost``（Pod 内指向容器自身）

进程跑在集群内时，上述地址改写为 ``kubernetes.default.svc``；该名字解析失败再退回
``KUBERNETES_SERVICE_HOST:KUBERNETES_SERVICE_PORT``。集群外运行时保持原地址。

主机名解析走事件循环的 ``getaddrinfo``，带超时和短 TTL 缓存，避免同步 DNS
堵住 manager-server 的 HTTP / WebSocket。
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from manager_server.infrastructure.logger import get_logger

_log = get_logger(__name__)

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
_INCLUSTER_DNS = "kubernetes.default.svc"
_RESOLVE_TIMEOUT_S = 2.0
_RESOLVE_CACHE_TTL_S = 20.0
_resolve_cache: dict[str, tuple[float, bool]] = {}


def in_cluster() -> bool:
    """当前进程是否具备 in-cluster API 入口环境变量。"""
    return bool((os.getenv("KUBERNETES_SERVICE_HOST") or "").strip())


def _join_host_port(host: str, port: str) -> str:
    if ":" in host or "%" in host:
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def reset_resolve_cache() -> None:
    """清空解析缓存，供单测隔离。"""
    _resolve_cache.clear()


async def _lookup_host(name: str) -> bool:
    try:
        loop = asyncio.get_running_loop()
        await asyncio.wait_for(
            loop.getaddrinfo(name, None),
            timeout=_RESOLVE_TIMEOUT_S,
        )
    except OSError:
        return False
    return True


async def host_resolves(hostname: str) -> bool:
    name = str(hostname or "").strip()
    if not name:
        return False
    cache_key = name.lower().rstrip(".")
    now = time.monotonic()
    hit = _resolve_cache.get(cache_key)
    if hit is not None and hit[0] > now:
        return hit[1]
    ok = await _lookup_host(name)
    _resolve_cache[cache_key] = (now + _RESOLVE_CACHE_TTL_S, ok)
    return ok


def _hostname_of(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    return str(parsed.hostname or "").strip()


async def api_server_usable_here(url: str) -> bool:
    """当前网络命名空间能否解析该 API 地址，且集群内不会误用 loopback。"""
    hostname = _hostname_of(url)
    if not hostname:
        return False
    if in_cluster() and hostname.lower().rstrip(".") in _LOOPBACK_HOSTS:
        return False
    return await host_resolves(hostname)


async def in_cluster_api_url() -> str | None:
    """集群内标准入口：优先 DNS 名，便于沿用 kubeconfig CA 做主机名校验。"""
    if not in_cluster():
        return None
    port = (os.getenv("KUBERNETES_SERVICE_PORT") or "443").strip() or "443"
    if await host_resolves(_INCLUSTER_DNS):
        return f"https://{_INCLUSTER_DNS}:{port}"
    host = (os.getenv("KUBERNETES_SERVICE_HOST") or "").strip()
    if not host:
        return None
    return f"https://{_join_host_port(host, port)}"


async def rewrite_apiserver_url(url: str) -> str:
    """原地址当前可用则原样返回；否则在集群内改写为 in-cluster 入口。"""
    original = str(url or "").strip()
    if not original:
        return original
    if await api_server_usable_here(original):
        return original.rstrip("/")
    rewritten = await in_cluster_api_url()
    if not rewritten:
        return original.rstrip("/")
    if rewritten.rstrip("/") != original.rstrip("/"):
        _log.info(
            "k8s_apiserver_url_rewritten",
            original=original,
            rewritten=rewritten,
        )
    return rewritten.rstrip("/")


def _current_cluster(data: dict[str, Any]) -> dict[str, Any] | None:
    current = str(data.get("current-context") or "").strip()
    contexts = data.get("contexts") or []
    cluster_name = ""
    if current:
        for item in contexts:
            if not isinstance(item, dict):
                continue
            if str(item.get("name") or "") == current:
                cluster_name = str((item.get("context") or {}).get("cluster") or "")
                break
    clusters = data.get("clusters") or []
    if cluster_name:
        for item in clusters:
            if isinstance(item, dict) and str(item.get("name") or "") == cluster_name:
                cluster = item.get("cluster")
                return cluster if isinstance(cluster, dict) else None
    if len(clusters) == 1 and isinstance(clusters[0], dict):
        cluster = clusters[0].get("cluster")
        return cluster if isinstance(cluster, dict) else None
    return None


async def materialize_runtime_kubeconfig(src: str, dest_dir: str | Path) -> str:
    """复制 kubeconfig，必要时改写 current-context 的 server，供 kubectl 在 Pod 内使用。

    无需改写或解析失败时返回原路径；调用方继续用部署注入的只读文件。
    """
    source = str(src or "").strip()
    if not source or not os.path.isfile(source):
        return source
    try:
        payload = yaml.safe_load(Path(source).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        _log.warning("k8s_kubeconfig_parse_failed", path=source, error=str(exc))
        return source
    if not isinstance(payload, dict):
        return source
    cluster = _current_cluster(payload)
    if cluster is None:
        return source
    server = str(cluster.get("server") or "").strip()
    rewritten = await rewrite_apiserver_url(server)
    if not rewritten or rewritten == server.rstrip("/"):
        return source
    cluster["server"] = rewritten
    dest = Path(dest_dir) / "runtime-kubeconfig"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    os.chmod(dest, 0o600)
    return str(dest)


__all__ = (
    "api_server_usable_here",
    "host_resolves",
    "in_cluster",
    "in_cluster_api_url",
    "materialize_runtime_kubeconfig",
    "reset_resolve_cache",
    "rewrite_apiserver_url",
)
