"""管理面按技能源搜索目录。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from conftest import ManagerApiHarness
from manager_server.core.skill_source_catalog.bootstrap import (
    ensure_skill_source,
    extension_search_dirs,
)
from manager_server.core.skill_source_catalog.loader import (
    load_skill_source_extensions,
    reset_skill_source_extensions,
)
from manager_server.core.template.builtin_skill_source import BUILTIN_SKILL_SOURCE_ID


@pytest.fixture(autouse=True)
def _reset_extensions():
    reset_skill_source_extensions()
    yield
    reset_skill_source_extensions()


@pytest.mark.asyncio
async def test_builtin_extension_registers_swarmskillhub():
    ensure_skill_source()
    loaded = await load_skill_source_extensions(force=True)
    assert "swarmskillhub" in loaded


def test_extension_search_dirs_append_builtin_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    root = ensure_skill_source()
    builtin = root / "extensions"
    monkeypatch.delenv("MANAGER_SKILL_SOURCE_EXTENSION_DIRS", raising=False)
    assert extension_search_dirs(root) == [builtin]
    monkeypatch.setenv("MANAGER_SKILL_SOURCE_EXTENSION_DIRS", f"{tmp_path};{builtin};")
    assert extension_search_dirs(root) == [tmp_path.resolve(), builtin]


def test_source_config_passes_env_refs_to_extension(monkeypatch: pytest.MonkeyPatch):
    from types import SimpleNamespace

    from manager_server.core.skill_source_catalog.catalog import _source_config_from_row

    monkeypatch.setenv("CORP_HUB_URL", "https://hub.example")
    monkeypatch.setenv("CORP_HUB_TOKEN", "secret")
    row = SimpleNamespace(
        enabled=True,
        source_entry={
            "source_id": "corp-hub",
            "provider_type": "corp-hub",
            "endpoint_ref": "env://CORP_HUB_URL",
            "auth_ref": "env://CORP_HUB_TOKEN",
        },
    )
    config = _source_config_from_row(row, "corp-hub")
    assert config.endpoint_ref == "env://CORP_HUB_URL"
    assert config.auth_ref == "env://CORP_HUB_TOKEN"


def test_builtin_empty_endpoint_left_for_extension(monkeypatch: pytest.MonkeyPatch):
    from types import SimpleNamespace

    from manager_server.core.skill_source_catalog.catalog import _source_config_from_row

    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://custom-hub.example")
    row = SimpleNamespace(
        enabled=True,
        source_entry={
            "source_id": BUILTIN_SKILL_SOURCE_ID,
            "provider_type": "swarmskillhub",
            "endpoint_ref": "",
        },
    )
    config = _source_config_from_row(row, BUILTIN_SKILL_SOURCE_ID)
    assert config.endpoint_ref is None


@pytest.mark.asyncio
async def test_catalog_maps_spi_search_fields(manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch):
    ensure_skill_source()
    await load_skill_source_extensions(force=True)
    from jiuwenswarm.extensions.sdk.skill_source import SkillCandidate, SkillSearchResult

    provider_mod = sys.modules["manager_skill_source_ext_swarm_skill_hub.provider"]

    async def _fake_search(self, request, context):
        del self, request, context
        return SkillSearchResult(
            items=(
                SkillCandidate(
                    source_id=BUILTIN_SKILL_SOURCE_ID,
                    skill_id="asset-1",
                    version_id="ver-9",
                    name="demo-skill",
                    display_name="Demo Skill",
                    short_description="demo",
                    version="1.2.0",
                    all_versions=("ver-9", "ver-8"),
                ),
            ),
            total=1,
            next_page=None,
        )

    monkeypatch.setattr(provider_mod.SwarmSkillHubProvider, "search", _fake_search)
    resp = await manager_api.http.get(
        "/api/v1/skill-source-catalog",
        params={"source_id": BUILTIN_SKILL_SOURCE_ID, "q": "demo"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["error"] == ""
    assert data["source_id"] == BUILTIN_SKILL_SOURCE_ID
    assert data["items"][0]["skill_id"] == "asset-1"
    assert data["items"][0]["version_id"] == "ver-9"
    assert data["items"][0]["display_name"] == "Demo Skill"
    assert data["items"][0]["all_versions"] == ["ver-9", "ver-8"]


@pytest.mark.asyncio
async def test_catalog_unknown_source_returns_error(manager_api: ManagerApiHarness):
    resp = await manager_api.http.get(
        "/api/v1/skill-source-catalog",
        params={"source_id": "missing-source"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["items"] == []
    assert "not found" in data["error"]


@pytest.mark.asyncio
async def test_save_prebuilt_does_not_search_catalog(manager_api: ManagerApiHarness, monkeypatch: pytest.MonkeyPatch):
    called = {"search": False}

    async def _boom(*_args, **_kwargs):
        called["search"] = True
        raise AssertionError("save must not search catalog")

    monkeypatch.setattr(
        "manager_server.core.skill_source_catalog.catalog.fetch_skill_source_catalog",
        _boom,
    )
    resp = await manager_api.http.post(
        "/api/v1/skill-prebuilt-templates",
        json={
            "template_name": "preset-demo",
            "skill_id": "asset-1",
            "source_id": BUILTIN_SKILL_SOURCE_ID,
            "version_id": "ver-9",
        },
    )
    assert resp.status_code == 200, resp.text
    assert called["search"] is False


_CUSTOM_EXTENSION = """
from agent_gateway.extensions.sdk.skill_source import (
    ArtifactDescriptor,
    SkillCandidate,
    SkillRef,
    SkillSearchResult,
    SkillSourceExtension,
    SkillSourceProvider,
)


class CompanyHubProvider(SkillSourceProvider):
    source_id = "company-hub"
    provider_type = "companyhub"
    display_name = "Company Hub"
    capabilities = frozenset({"search"})

    async def search(self, request, context):
        del request, context
        return SkillSearchResult(
            items=(
                SkillCandidate(
                    source_id=self.source_id,
                    skill_id="custom-skill",
                    version_id="custom-ver",
                    name="custom-skill",
                    display_name="Custom Skill",
                    short_description="from custom spi",
                    version="2.0.0",
                    all_versions=("custom-ver",),
                ),
            ),
            total=1,
        )

    async def get_artifact(self, skill_ref: SkillRef, version_id: str, context):
        del context
        return ArtifactDescriptor(
            source_id=skill_ref.source_id,
            skill_id=skill_ref.skill_id,
            version_id=version_id,
            download_url="https://example.invalid/skill.zip",
        )


class CompanyHubExtension(SkillSourceExtension):
    provider_type = "companyhub"

    async def initialize(self, config) -> None:
        del config

    async def shutdown(self) -> None:
        return None

    def create_provider(self, config):
        del config
        return CompanyHubProvider()


async def register_extensions(registry):
    extension = CompanyHubExtension()
    registry.register_skill_source_extension(extension)
    return [extension]
"""


@pytest.mark.asyncio
async def test_catalog_custom_spi_search_maps_fields(
    manager_api: ManagerApiHarness,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    ext_root = tmp_path / "company_hub"
    ext_root.mkdir()
    (ext_root / "extension.py").write_text(_CUSTOM_EXTENSION, encoding="utf-8")
    monkeypatch.setenv("MANAGER_SKILL_SOURCE_EXTENSION_DIRS", str(tmp_path))
    reset_skill_source_extensions()
    loaded = await load_skill_source_extensions(force=True)
    assert "companyhub" in loaded

    created = await manager_api.http.post(
        "/api/v1/source-config-templates",
        json={
            "template_name": "Company Hub",
            "kind": "skill",
            "source_entry": {
                "source_id": "company-hub",
                "provider_type": "companyhub",
                "enabled": True,
                "endpoint_ref": "https://hub.example",
                "capabilities": ["search"],
                "download_policy": {"allowed_hosts": ["hub.example"]},
                "options": {"display_name": "Company Hub"},
            },
        },
    )
    assert created.status_code == 200, created.text

    resp = await manager_api.http.get(
        "/api/v1/skill-source-catalog",
        params={"source_id": "company-hub", "q": "custom"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["error"] == ""
    assert data["items"][0]["skill_id"] == "custom-skill"
    assert data["items"][0]["version_id"] == "custom-ver"
    assert data["items"][0]["display_name"] == "Custom Skill"

    resp = await manager_api.http.get("/api/v1/skill-source-provider-types")
    assert resp.status_code == 200, resp.text
    types = [item["provider_type"] for item in resp.json()["data"]["items"]]
    assert types == ["companyhub", "swarmskillhub"]


@pytest.mark.asyncio
async def test_catalog_unregistered_provider_returns_error(manager_api: ManagerApiHarness):
    created = await manager_api.http.post(
        "/api/v1/source-config-templates",
        json={
            "template_name": "Missing Ext Hub",
            "kind": "skill",
            "source_entry": {
                "source_id": "missing-ext-hub",
                "provider_type": "not-registered",
                "enabled": True,
                "endpoint_ref": "https://hub.example",
                "capabilities": ["search"],
                "download_policy": {"allowed_hosts": ["hub.example"]},
                "options": {"display_name": "Missing Ext Hub"},
            },
        },
    )
    assert created.status_code == 200, created.text
    resp = await manager_api.http.get(
        "/api/v1/skill-source-catalog",
        params={"source_id": "missing-ext-hub"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["items"] == []
    assert "not registered" in data["error"]


@pytest.mark.asyncio
async def test_catalog_search_failure_hides_exception_detail(
    manager_api: ManagerApiHarness,
    monkeypatch: pytest.MonkeyPatch,
):
    ensure_skill_source()
    await load_skill_source_extensions(force=True)
    provider_mod = sys.modules["manager_skill_source_ext_swarm_skill_hub.provider"]
    secret = "internal-hub-secret-should-not-leak"

    async def _boom(self, request, context):
        del self, request, context
        raise RuntimeError(secret)

    monkeypatch.setattr(provider_mod.SwarmSkillHubProvider, "search", _boom)
    resp = await manager_api.http.get(
        "/api/v1/skill-source-catalog",
        params={"source_id": BUILTIN_SKILL_SOURCE_ID, "q": "demo"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["items"] == []
    assert data["error"] == "catalog unavailable"
    assert secret not in resp.text
