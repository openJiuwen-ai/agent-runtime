"""Plaza display_name uniqueness for source_config_template."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from manager_server.core.template.source_config_template import (
    _assert_explicit_display_name,
    _assert_plaza_display_name_unique,
    effective_plaza_display_name,
)


def _entry(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {
        "source_id": "openjiuwen-hub",
        "provider_type": "openjiuwen-hub",
        "download_policy": {"allowed_hosts": ["example.com"]},
        "options": {},
    }
    entry.update(overrides)
    return entry


def test_effective_display_name_uses_options() -> None:
    assert (
        effective_plaza_display_name(
            _entry(options={"display_name": " 连接器源1 "}),
            kind="connector",
        )
        == "连接器源1"
    )


def test_effective_display_name_falls_back_to_provider_default() -> None:
    assert (
        effective_plaza_display_name(_entry(options={}), kind="connector")
        == "OpenJiuwen Hub"
    )
    assert (
        effective_plaza_display_name(
            _entry(
                source_id="swarmskillhub",
                provider_type="swarmskillhub",
                options={},
            ),
            kind="skill",
        )
        == "SwarmSkillHub"
    )


def test_effective_display_name_falls_back_to_source_id() -> None:
    assert (
        effective_plaza_display_name(
            _entry(source_id="custom-src", provider_type="custom-provider", options={}),
            kind="plugin",
        )
        == "custom-src"
    )


def test_explicit_display_name_required() -> None:
    with pytest.raises(ValueError, match="options.display_name is required"):
        _assert_explicit_display_name(_entry(options={}))
    _assert_explicit_display_name(_entry(options={"display_name": "连接器源1"}))


class _FakeHandler:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    async def list_records(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return list(self._rows)


@pytest.mark.asyncio
async def test_assert_rejects_duplicate_effective_display_name() -> None:
    existing = SimpleNamespace(
        template_id="t-existing",
        template_name="连接器源",
        kind="connector",
        enabled=True,
        source_entry=_entry(source_id="openjiuwen-hub", options={}),
    )
    with pytest.raises(ValueError, match="plaza display name conflicts"):
        await _assert_plaza_display_name_unique(
            _FakeHandler([existing]),  # type: ignore[arg-type]
            kind="connector",
            source_entry=_entry(source_id="openjiuwen-hub1", options={}),
            enabled=True,
            exclude_template_id="t-new",
        )


@pytest.mark.asyncio
async def test_assert_allows_distinct_display_names() -> None:
    existing = SimpleNamespace(
        template_id="t-existing",
        template_name="连接器源",
        kind="connector",
        enabled=True,
        source_entry=_entry(source_id="openjiuwen-hub", options={}),
    )
    await _assert_plaza_display_name_unique(
        _FakeHandler([existing]),  # type: ignore[arg-type]
        kind="connector",
        source_entry=_entry(
            source_id="openjiuwen-hub1",
            options={"display_name": "连接器源1"},
        ),
        enabled=True,
        exclude_template_id="t-new",
    )


@pytest.mark.asyncio
async def test_assert_skips_when_disabled() -> None:
    existing = SimpleNamespace(
        template_id="t-existing",
        template_name="连接器源",
        kind="connector",
        enabled=True,
        source_entry=_entry(options={}),
    )
    await _assert_plaza_display_name_unique(
        _FakeHandler([existing]),  # type: ignore[arg-type]
        kind="connector",
        source_entry=_entry(source_id="openjiuwen-hub1", options={}),
        enabled=False,
    )


@pytest.mark.asyncio
async def test_assert_excludes_self_on_update() -> None:
    existing = SimpleNamespace(
        template_id="t-self",
        template_name="连接器源",
        kind="connector",
        enabled=True,
        source_entry=_entry(options={}),
    )
    await _assert_plaza_display_name_unique(
        _FakeHandler([existing]),  # type: ignore[arg-type]
        kind="connector",
        source_entry=_entry(options={}),
        enabled=True,
        exclude_template_id="t-self",
    )
