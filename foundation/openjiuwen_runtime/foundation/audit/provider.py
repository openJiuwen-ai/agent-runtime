# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""按部署环境变量安装进程级 OTEL Logs LoggerProvider。

Gateway、AgentServer 前台和 Worker 各是独立解释器，启动时各调一次。
只装 Logs，不装 traces / metrics。失败或关闭时保持 Noop，不阻塞启动。
"""

from __future__ import annotations

import atexit
import logging
import os
from typing import Any

from .constants import SERVICE_NAME_PREFIX
from .emitter import _sdk_logger_provider, resolve_service_name

logger = logging.getLogger(__name__)

_HTTP_PROTOCOLS = frozenset({"http", "http/protobuf", "otlphttp"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_INSTALLED_PROVIDER: Any | None = None
_ATEXIT_REGISTERED = False


def install_log_provider_from_env(service: str) -> bool:
    """安装进程级 Logs Provider。成功返回 True；关闭或失败返回 False，不抛异常。"""
    try:
        return _install(service)
    except Exception as exc:  # noqa: BLE001
        logger.warning("audit log provider install failed: %s", exc)
        return False


def _shutdown_installed_provider() -> None:
    """进程退出前 flush BatchLogRecordProcessor，避免尾部审计丢失。"""
    global _INSTALLED_PROVIDER
    provider = _INSTALLED_PROVIDER
    if provider is None:
        return
    _INSTALLED_PROVIDER = None
    shutdown = getattr(provider, "shutdown", None)
    if not callable(shutdown):
        return
    try:
        shutdown()
    except Exception as exc:  # noqa: BLE001
        logger.warning("audit log provider shutdown failed: %s", exc)


def _install(service: str) -> bool:
    global _INSTALLED_PROVIDER, _ATEXIT_REGISTERED
    if os.getenv("OTEL_ENABLED", "").strip().lower() not in _TRUE_VALUES:
        return False
    if _sdk_logger_provider() is not None:
        return True
    if not _http_protocol():
        protocol = (
            os.getenv("OTEL_EXPORTER_OTLP_LOGS_PROTOCOL")
            or os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL")
            or ""
        )
        logger.warning(
            "audit log provider skipped: protocol %s is not OTLP/HTTP",
            protocol or "(empty)",
        )
        return False
    endpoint = _logs_endpoint()
    if not endpoint:
        logger.warning("audit log provider skipped: OTEL endpoint is empty")
        return False
    service_name = resolve_service_name(service)
    if not service_name or not service_name.startswith(SERVICE_NAME_PREFIX):
        logger.warning("audit log provider skipped: service name is empty")
        return False

    from opentelemetry import _logs as logs_api
    from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
    from opentelemetry.sdk._logs import LoggerProvider
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.resources import Resource

    exporter_kwargs: dict[str, object] = {"endpoint": endpoint}
    headers = _otlp_headers()
    if headers:
        exporter_kwargs["headers"] = headers
    provider = LoggerProvider(
        resource=Resource.create({"service.name": service_name})
    )
    provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(**exporter_kwargs))
    )
    logs_api.set_logger_provider(provider)
    _INSTALLED_PROVIDER = provider
    if not _ATEXIT_REGISTERED:
        atexit.register(_shutdown_installed_provider)
        _ATEXIT_REGISTERED = True
    logger.info(
        "audit log provider installed service=%s endpoint=%s",
        service_name,
        endpoint,
    )
    return True


def _http_protocol() -> bool:
    protocol = (
        os.getenv("OTEL_EXPORTER_OTLP_LOGS_PROTOCOL")
        or os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL")
        or "http/protobuf"
    ).strip().lower()
    return protocol in _HTTP_PROTOCOLS


def _logs_endpoint() -> str:
    """Logs 专用地址原样使用；只有通用 endpoint 时补上 /v1/logs。"""
    specific = os.getenv("OTEL_EXPORTER_OTLP_LOGS_ENDPOINT", "").strip().rstrip("/")
    if specific:
        return specific
    base = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/v1/logs"):
        return base
    return f"{base}/v1/logs"


def _otlp_headers() -> dict[str, str] | None:
    raw = (
        os.getenv("OTEL_EXPORTER_OTLP_LOGS_HEADERS")
        or os.getenv("OTEL_EXPORTER_OTLP_HEADERS")
        or ""
    ).strip()
    if not raw:
        return None
    parsed: dict[str, str] = {}
    for part in raw.split(","):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        if key:
            parsed[key] = value.strip()
    return parsed or None
