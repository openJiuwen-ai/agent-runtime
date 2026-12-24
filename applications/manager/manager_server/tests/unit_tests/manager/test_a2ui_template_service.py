# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""A2UI 模板：新建不下发；改开关先推 Gateway；非法 data 不改库。"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from manager_server.core.template import a2ui_template as a2ui_mod
from manager_server.core.template.a2ui_template import (
    A2uiTemplateService,
    _escape_like,
    row_to_out,
)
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
    A2uiTemplateListQuery,
    A2uiTemplateUpdateBody,
)
from manager_server.schemas.template_slot_schemas import A2UI_SLOT


class _MemoryHandler:
    def __init__(
        self,
        row: SimpleNamespace | None = None,
        rows: list[SimpleNamespace] | None = None,
    ) -> None:
        self.row = row
        self.rows = list(rows or ([] if row is None else [row]))
        self.created: list[tuple[str, dict]] = []
        self.updated: list[tuple[str, dict, dict]] = []

    async def create(self, table: str, payload: dict) -> SimpleNamespace:
        self.created.append((table, payload))
        data = dict(payload)
        data.setdefault("id", len(self.rows) + 1)
        self.row = SimpleNamespace(**data)
        self.rows.append(self.row)
        return self.row

    async def get(self, table: str, filters: dict) -> SimpleNamespace | None:
        template_id = filters.get("template_id")
        for row in self.rows:
            if str(row.template_id) == str(template_id):
                return row
        return self.row if template_id is None else None

    async def update(self, table: str, filters: dict, payload: dict) -> SimpleNamespace | None:
        self.updated.append((table, filters, payload))
        base = vars(self.row).copy() if self.row is not None else {}
        base.update(payload)
        self.row = SimpleNamespace(**base)
        return self.row

    async def list_records(
        self,
        table: str,
        filters: dict | None = None,
        limit: int = 100,
        offset: int = 0,
        order_by=None,
    ) -> list[SimpleNamespace]:
        filters = filters or {}
        rows = self.rows
        if "enabled" in filters:
            rows = [row for row in rows if bool(row.enabled) is bool(filters["enabled"])]
        return rows[offset:offset + limit]

    async def count_records(self, table: str, filters: dict | None = None) -> int:
        return len(await self.list_records(table, filters, limit=10_000, offset=0))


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
async def test_create_pins_internal_switches_even_if_overridden(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler()
    service = A2uiTemplateService(handler)
    out = await service.create(
        A2uiTemplateCreateBody(
            template_name="覆盖内部开关",
            stream_validation_enabled=False,
            dev_smoke_tools_enabled=True,
        )
    )
    assert gateway_calls == []
    payload = handler.created[0][1]
    assert payload["stream_validation_enabled"] is True
    assert payload["dev_smoke_tools_enabled"] is False
    assert out.stream_validation_enabled is True
    assert out.dev_smoke_tools_enabled is False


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
    assert stored["stream_validation_enabled"] is True
    assert stored["dev_smoke_tools_enabled"] is False
    assert out is not None
    assert out.a2ui_enabled is True


@pytest.mark.asyncio
async def test_patch_pins_internal_switches_even_if_overridden(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(
        _a2ui_row(stream_validation_enabled=False, dev_smoke_tools_enabled=True)
    )
    service = A2uiTemplateService(handler)
    out = await service.update(
        "a2ui-1",
        A2uiTemplateUpdateBody(
            a2ui_enabled=True,
            stream_validation_enabled=False,
            dev_smoke_tools_enabled=True,
        ),
    )
    assert gateway_calls == ["update"]
    stored = handler.updated[0][2]
    assert stored["stream_validation_enabled"] is True
    assert stored["dev_smoke_tools_enabled"] is False
    assert out is not None
    assert out.stream_validation_enabled is True
    assert out.dev_smoke_tools_enabled is False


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


@pytest.mark.asyncio
async def test_explicit_null_on_required_fields_is_ignored(
    gateway_calls: list[str],
) -> None:
    """显式 null 不能清空 NOT NULL 列；当作未传，保留原值。"""
    handler = _MemoryHandler(_a2ui_row(template_name="保留原名", enabled=True))
    service = A2uiTemplateService(handler)
    out = await service.update(
        "a2ui-1",
        A2uiTemplateUpdateBody.model_construct(
            template_name=None,
            enabled=None,
            a2ui_enabled=True,
        ),
    )
    assert gateway_calls == ["update"]
    assert len(handler.updated) == 1
    stored = handler.updated[0][2]
    assert "template_name" not in stored
    assert "enabled" not in stored
    assert stored["a2ui_enabled"] is True
    assert out is not None
    assert out.template_name == "保留原名"
    assert out.enabled is True
    assert out.a2ui_enabled is True


def test_escape_like_keeps_user_wildcards_literal() -> None:
    assert _escape_like("a%b_c\\d") == "a\\%b\\_c\\\\d"


@pytest.mark.asyncio
async def test_list_search_paginates_without_loading_cap(
    gateway_calls: list[str],
) -> None:
    rows = [
        _a2ui_row(id=1, template_id="keep-1", template_name="Alpha UI"),
        _a2ui_row(id=2, template_id="skip-1", template_name="Other"),
        _a2ui_row(id=3, template_id="keep-2", template_name="alpha board"),
        _a2ui_row(id=4, template_id="keep-3", template_name="ALPHA tip"),
    ]
    handler = _MemoryHandler(rows=rows)
    service = A2uiTemplateService(handler)
    page1 = await service.list_templates(
        A2uiTemplateListQuery(search="alpha", page=1, page_size=2)
    )
    assert page1["total"] == 3
    assert [item["template_id"] for item in page1["items"]] == ["keep-1", "keep-2"]
    page2 = await service.list_templates(
        A2uiTemplateListQuery(search="alpha", page=2, page_size=2)
    )
    assert [item["template_id"] for item in page2["items"]] == ["keep-3"]


@pytest.mark.asyncio
async def test_list_search_uses_sql_like_and_paginates(manager_api) -> None:
    """真实 SQLite 路径：搜索下推到 LIKE，total 不被 1 万条上限截断。"""
    from datetime import timedelta

    from manager_server.infrastructure.utils import utc_now

    handler = manager_api.handler
    base = utc_now()
    for index, name in enumerate(("Alpha UI", "Other", "alpha board", "ALPHA tip"), start=1):
        stamp = base + timedelta(seconds=index)
        await handler.create(
            "a2ui_template",
            {
                "created_at": stamp,
                "updated_at": stamp,
                "template_id": f"sql-a2ui-{index}",
                "template_name": name,
                "enabled": True,
                "a2ui_enabled": False,
                "protocol_version": "0.8",
                "stream_validation_enabled": True,
                "dev_smoke_tools_enabled": False,
            },
        )
    service = A2uiTemplateService(handler)
    page1 = await service.list_templates(
        A2uiTemplateListQuery(
            search="alpha", page=1, page_size=2, sort_by="updated_at", sort_order="asc"
        )
    )
    assert page1["total"] == 3
    assert [item["template_id"] for item in page1["items"]] == [
        "sql-a2ui-1",
        "sql-a2ui-3",
    ]
    page2 = await service.list_templates(
        A2uiTemplateListQuery(
            search="alpha", page=2, page_size=2, sort_by="updated_at", sort_order="asc"
        )
    )
    assert [item["template_id"] for item in page2["items"]] == ["sql-a2ui-4"]
