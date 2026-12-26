# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""install_log_provider_from_env：开关、endpoint 与资源名。"""

from __future__ import annotations

import pytest

from openjiuwen_runtime.foundation.audit.provider import install_log_provider_from_env

pytest.importorskip("opentelemetry.sdk._logs")
pytest.importorskip("opentelemetry.exporter.otlp.proto.http._log_exporter")


@pytest.fixture(autouse=True)
def _no_existing_provider(monkeypatch: pytest.MonkeyPatch):
    import openjiuwen_runtime.foundation.audit.provider as provider_mod

    monkeypatch.setattr(
        "openjiuwen_runtime.foundation.audit.provider._sdk_logger_provider",
        lambda: None,
    )
    monkeypatch.setattr(provider_mod, "_INSTALLED_PROVIDER", None)
    monkeypatch.setattr(provider_mod, "_ATEXIT_REGISTERED", False)


def _clear_otel(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "OTEL_ENABLED",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
        "OTEL_EXPORTER_OTLP_PROTOCOL",
        "OTEL_EXPORTER_OTLP_LOGS_PROTOCOL",
        "OTEL_EXPORTER_OTLP_HEADERS",
        "OTEL_EXPORTER_OTLP_LOGS_HEADERS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_disabled_when_flag_off(monkeypatch: pytest.MonkeyPatch):
    _clear_otel(monkeypatch)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    assert install_log_provider_from_env("gateway") is False


def test_skips_empty_endpoint(monkeypatch: pytest.MonkeyPatch):
    _clear_otel(monkeypatch)
    monkeypatch.setenv("OTEL_ENABLED", "true")
    assert install_log_provider_from_env("gateway") is False


def test_skips_grpc_protocol(monkeypatch: pytest.MonkeyPatch):
    _clear_otel(monkeypatch)
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
    assert install_log_provider_from_env("gateway") is False


def test_installs_http_provider(monkeypatch: pytest.MonkeyPatch):
    _clear_otel(monkeypatch)
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http")
    created: dict[str, object] = {}

    class FakeExporter:
        def __init__(self, **kwargs):
            created["endpoint"] = kwargs.get("endpoint")

    class FakeProvider:
        def __init__(self, resource=None):
            created["resource"] = resource

        @staticmethod
        def add_log_record_processor(processor):
            created["processor"] = processor

    monkeypatch.setattr(
        "opentelemetry.exporter.otlp.proto.http._log_exporter.OTLPLogExporter",
        FakeExporter,
    )
    monkeypatch.setattr("opentelemetry.sdk._logs.LoggerProvider", FakeProvider)
    monkeypatch.setattr(
        "opentelemetry.sdk._logs.export.BatchLogRecordProcessor",
        lambda exporter: exporter,
    )
    monkeypatch.setattr(
        "opentelemetry._logs.set_logger_provider",
        lambda provider: created.setdefault("provider", provider),
    )

    assert install_log_provider_from_env("gateway") is True
    assert created.get("endpoint") == "http://collector:4318/v1/logs"
    resource = created.get("resource")
    assert resource is not None
    assert resource.attributes.get("service.name") == "jiuwenclaw-gateway"


@pytest.mark.parametrize("endpoint", ["http://collector:4318/v1/logs", "http://collector:4318/custom/logs/"])
def test_logs_endpoint_is_used_as_is(monkeypatch: pytest.MonkeyPatch, endpoint: str):
    _clear_otel(monkeypatch)
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT",
        endpoint,
    )
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://ignored:4318")
    created: dict[str, object] = {}

    class FakeExporter:
        def __init__(self, **kwargs):
            created["endpoint"] = kwargs.get("endpoint")

    class FakeProvider:
        def __init__(self, resource=None):
            created["resource"] = resource

        @staticmethod
        def add_log_record_processor(processor):
            return None

    monkeypatch.setattr(
        "opentelemetry.exporter.otlp.proto.http._log_exporter.OTLPLogExporter",
        FakeExporter,
    )
    monkeypatch.setattr("opentelemetry.sdk._logs.LoggerProvider", FakeProvider)
    monkeypatch.setattr(
        "opentelemetry.sdk._logs.export.BatchLogRecordProcessor",
        lambda exporter: exporter,
    )
    monkeypatch.setattr(
        "opentelemetry._logs.set_logger_provider",
        lambda provider: None,
    )

    assert install_log_provider_from_env("agentserver") is True
    assert created.get("endpoint") == endpoint
    resource = created.get("resource")
    assert resource is not None
    assert resource.attributes.get("service.name") == "jiuwenclaw-agentserver"


def test_install_registers_atexit_shutdown(monkeypatch: pytest.MonkeyPatch):
    _clear_otel(monkeypatch)
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http")
    import openjiuwen_runtime.foundation.audit.provider as provider_mod

    installed: list[object] = []
    registered: list[object] = []
    monkeypatch.setattr(
        provider_mod.atexit, "register", lambda fn: registered.append(fn),
    )

    class FakeExporter:
        def __init__(self, **kwargs):
            return None

    class FakeProvider:
        def __init__(self, resource=None):
            self.shutdown_calls = 0

        @staticmethod
        def add_log_record_processor(processor):
            return None

        def shutdown(self):
            self.shutdown_calls += 1

    monkeypatch.setattr(
        "opentelemetry.exporter.otlp.proto.http._log_exporter.OTLPLogExporter",
        FakeExporter,
    )
    monkeypatch.setattr("opentelemetry.sdk._logs.LoggerProvider", FakeProvider)
    monkeypatch.setattr(
        "opentelemetry.sdk._logs.export.BatchLogRecordProcessor",
        lambda exporter: exporter,
    )
    monkeypatch.setattr(
        "opentelemetry._logs.set_logger_provider",
        lambda provider: installed.append(provider),
    )

    assert install_log_provider_from_env("gateway") is True
    assert len(registered) == 1
    assert len(installed) == 1
    provider = installed[0]
    assert isinstance(provider, FakeProvider)
    shutdown_hook = registered[0]
    assert callable(shutdown_hook)
    shutdown_hook()
    assert provider.shutdown_calls == 1
    # 已清空内部引用后再次调用应为 noop
    shutdown_hook()
    assert provider.shutdown_calls == 1

