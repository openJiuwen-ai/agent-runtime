# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""A2UI 模板：新建不下发；改开关先推 Gateway；非法 data 不改库。"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from manager_server.core.template import a2ui_template as a2ui_mod
from manager_server.core.template.a2ui_template import A2uiTemplateService, row_to_out
from manager_server.core.template.push_template_to_gateway import (
    AGENT_TEMPLATES_KIND,
    TEMPLATE_KIND_ORDER,
    TEMPLATE_KIND_SPECS,
    _ROW_TO_OUT_MODULES,
    _TEMPLATE_HTTP_PATHS,
)
from manager_server.schemas.a2ui_fields import DEFAULT_A2UI_SWITCHES
from manager_server.schemas.template_schemas import (
    A2uiTemplateCreateBody,
    A2uiTemplateUpdateBody,
)
from manager_server.schemas.template_slot_schemas import A2UI_SLOT


class _MemoryHandler:
    def __init__(self, row: SimpleNamespace | None = None) -> None:
        self.row = row
        self.created: list[tuple[str, dict]] = []
        self.updated: list[tuple[str, dict, dict]] = []

    async def create(self, table: str, payload: dict) -> SimpleNamespace:
        self.created.append((table, payload))
        data = dict(payload)
        data.setdefault("id", 1)
        self.row = SimpleNamespace(**data)
        return self.row

    async def get(self, table: str, filters: dict) -> SimpleNamespace | None:
        return self.row

    async def update(self, table: str, filters: dict, payload: dict) -> SimpleNamespace | None:
        self.updated.append((table, filters, payload))
        base = vars(self.row).copy() if self.row is not None else {}
        base.update(payload)
        self.row = SimpleNamespace(**base)
        return self.row


def _a2ui_row(**overrides: object) -> SimpleNamespace:
    base = {
        "id": 1,
        "template_id": "a2ui-1",
        "template_name": "A2UI",
        "description": None,
        "enabled": True,
        "a2ui_enabled": False,
        "protocol_version": "0.8",
        "stream_validation_enabled": True,
        "dev_smoke_tools_enabled": False,
        "data": None,
        "created_at": None,
        "updated_at": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


@pytest.fixture
def gateway_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def _update(*_args, **_kwargs) -> None:
        calls.append("update")

    async def _counts(*_args, **_kwargs) -> dict[str, int]:
        return {}

    monkeypatch.setattr(a2ui_mod, "update_template_on_referencing_gateways", _update)
    monkeypatch.setattr(a2ui_mod, "count_agent_template_reference_counts", _counts)
    return calls


def test_kind_is_registered_before_agent_templates() -> None:
    assert "a2ui_templates" in TEMPLATE_KIND_ORDER
    assert TEMPLATE_KIND_ORDER.index("a2ui_templates") < TEMPLATE_KIND_ORDER.index(
        AGENT_TEMPLATES_KIND
    )
    spec = TEMPLATE_KIND_SPECS["a2ui_templates"]
    assert A2UI_SLOT in spec.slot_keys
    assert _TEMPLATE_HTTP_PATHS["a2ui_templates"] == "/api/v1/a2ui-templates"


def test_row_to_out_is_loadable_via_push_module_map() -> None:
    module_name = _ROW_TO_OUT_MODULES["a2ui_templates"]
    assert module_name == "manager_server.core.template.a2ui_template"
    module = importlib.import_module(module_name)
    loaded = getattr(module, "row_to_out")
    assert loaded is row_to_out
    out = loaded(_a2ui_row())
    assert out.template_id == "a2ui-1"
    assert out.a2ui_enabled is False
    assert out.protocol_version == "0.8"


@pytest.mark.asyncio
async def test_create_uses_switch_defaults_and_skips_gateway(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler()
    service = A2uiTemplateService(handler)
    out = await service.create(A2uiTemplateCreateBody(template_name="默认 A2UI"))
    assert gateway_calls == []
    assert len(handler.created) == 1
    payload = handler.created[0][1]
    assert payload["enabled"] is True
    assert payload["protocol_version"] == "0.8"
    for key, expected in DEFAULT_A2UI_SWITCHES.items():
        assert payload[key] is expected
        assert getattr(out, key) is expected
    assert payload["data"] is None


@pytest.mark.asyncio
async def test_patch_normalizes_switch_and_pushes_before_db(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(_a2ui_row())
    service = A2uiTemplateService(handler)
    out = await service.update(
        "a2ui-1",
        A2uiTemplateUpdateBody(a2ui_enabled=True),
    )
    assert gateway_calls == ["update"]
    assert len(handler.updated) == 1
    stored = handler.updated[0][2]
    assert stored["a2ui_enabled"] is True
    assert "stream_validation_enabled" not in stored
    assert out is not None
    assert out.a2ui_enabled is True


@pytest.mark.asyncio
async def test_invalid_data_is_rejected_before_gateway(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(_a2ui_row())
    service = A2uiTemplateService(handler)
    with pytest.raises(ValueError, match="JSON object or null"):
        await service.update(
            "a2ui-1",
            A2uiTemplateUpdateBody.model_construct(data="bad"),  # type: ignore[arg-type]
        )
    assert gateway_calls == []
    assert handler.updated == []


@pytest.mark.asyncio
async def test_invalid_protocol_is_rejected_before_gateway(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(_a2ui_row())
    service = A2uiTemplateService(handler)
    with pytest.raises(ValueError, match="protocol_version"):
        await service.update("a2ui-1", A2uiTemplateUpdateBody(protocol_version="0.9"))
    assert gateway_calls == []
    assert handler.updated == []
