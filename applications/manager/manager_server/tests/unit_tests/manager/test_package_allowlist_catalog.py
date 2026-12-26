# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""向 Hub 要专家和专家团清单，供专家包模板勾选。"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from manager_server.core.application_config.hub_package_catalog import (
    fetch_platform_package_catalog,
)
from manager_server.infrastructure.config import Settings

pytestmark = pytest.mark.unit

_CONNECTOR_EXPERT = "794db1bfe8884d6897d62d3584894a59"


class _HubResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.is_success = 200 <= status_code < 300

    def json(self) -> dict:
        return self._payload


class _HubClient:
    def __init__(self, *args, **kwargs) -> None:
        del args, kwargs

    async def __aenter__(self) -> "_HubClient":
        return self

    async def __aexit__(self, *args) -> bool:
        del args
        return False

    async def get(self, url: str, params: dict | None = None) -> _HubResponse:
        calls.append((url, dict(params or {})))
        plugin_type = (params or {}).get("plugin_type")
        page = int((params or {}).get("page") or 1)
        if plugin_type == "agent-template" and page == 1:
            return _HubResponse({
                "code": 200,
                "data": {
                    "items": [
                        {
                            "asset_id": "asset-1",
                            "plugin_type": "agent-template",
                            "display_name": "专家甲",
                            "public_latest_version": "1.2.0",
                            "short_desc": "销售",
                            "download_url": "https://example.invalid/pkg",
                        },
                        {
                            "asset_id": _CONNECTOR_EXPERT,
                            "plugin_type": "agent-template",
                            "display_name": "鸿蒙 App 开发专家",
                            "public_latest_version": "1.0.0",
                        },
                        {
                            "asset_id": "not-this-kind",
                            "plugin_type": "agent-group",
                            "display_name": "种类不符",
                        },
                    ],
                    "total": 1,
                    "page": 1,
                    "page_size": 100,
                },
            })
        return _HubResponse({
            "code": 200,
            "data": {"items": [], "total": 0, "page": page, "page_size": 100},
        })


calls: list[tuple[str, dict]] = []


@pytest.mark.asyncio
@pytest.mark.parametrize(("verify_env", "expected_verify"), [(None, True), ("false", False)])
async def test_catalog_reads_hub_platform_not_a_cluster(
    monkeypatch, verify_env: str | None, expected_verify: bool,
) -> None:
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://hub.example")
    if verify_env is None:
        monkeypatch.delenv("TEAM_SKILLS_HUB_VERIFY_SSL", raising=False)
    else:
        monkeypatch.setenv("TEAM_SKILLS_HUB_VERIFY_SSL", verify_env)
    calls.clear()
    with (
        patch(
            "manager_server.core.application_config.hub_package_catalog.settings",
            Settings(_env_file=None),
        ),
        patch(
            "manager_server.core.application_config.hub_package_catalog.httpx.AsyncClient",
            return_value=_HubClient(),
        ) as client_factory,
    ):
        payload = await fetch_platform_package_catalog()

    assert client_factory.call_args.kwargs["verify"] is expected_verify
    assert calls == [
        ("https://hub.example/api/v1/plugins", {
            "plugin_type": "agent-template",
            "page": 1,
            "page_size": 100,
        }),
        ("https://hub.example/api/v1/plugins", {
            "plugin_type": "agent-group",
            "page": 1,
            "page_size": 100,
        }),
    ]
    assert payload["error"] == ""
    assert payload["items"] == [
        {
            "kind": "agent_template",
            "id": _CONNECTOR_EXPERT,
            "display_name": "鸿蒙 App 开发专家",
            "version": "1.0.0",
            "description": "",
        },
        {
            "kind": "agent_template",
            "id": "asset-1",
            "display_name": "专家甲",
            "version": "1.2.0",
            "description": "销售",
        },
    ]
    assert all("download_url" not in item for item in payload["items"])


@pytest.mark.asyncio
async def test_catalog_failure_returns_empty_items_and_error() -> None:
    class _Broken(_HubClient):
        async def get(self, url: str, params: dict | None = None) -> _HubResponse:
            del url, params
            raise RuntimeError("hub down")

    with patch(
        "manager_server.core.application_config.hub_package_catalog.httpx.AsyncClient",
        _Broken,
    ):
        payload = await fetch_platform_package_catalog()

    assert payload["items"] == []
    assert payload["error"] == "catalog unavailable"
