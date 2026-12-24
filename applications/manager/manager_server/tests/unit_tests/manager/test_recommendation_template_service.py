# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""Recommendation 模板：新建不下发；改开关先推 Gateway；非法 data 不改库。"""

from __future__ import annotations

import importlib
from types import SimpleNamespace

import pytest

from manager_server.core.template import recommendation_template as recommendation_mod
from manager_server.core.template.recommendation_template import (
    RecommendationTemplateService,
    _escape_like,
    _matches_search,
    row_to_out,
)
from manager_server.core.template.push_template_to_gateway import (
    AGENT_TEMPLATES_KIND,
    TEMPLATE_KIND_ORDER,
    TEMPLATE_KIND_SPECS,
    _ROW_TO_OUT_MODULES,
    _TEMPLATE_HTTP_PATHS,
)
from manager_server.schemas.recommendation_fields import DEFAULT_RECOMMENDATION_SWITCHES
from manager_server.schemas.template_schemas import (
    RecommendationTemplateCreateBody,
    RecommendationTemplateListQuery,
    RecommendationTemplateUpdateBody,
)
from manager_server.schemas.template_slot_schemas import RECOMMENDATION_SLOT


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
        del table
        filters = filters or {}
        rows = list(self.rows)
        if "enabled" in filters:
            rows = [
                row for row in rows if bool(row.enabled) is bool(filters["enabled"])
            ]
        # 与服务侧 / SQLite LIKE 对齐：可按下推的 search 或精确字段过滤。
        search = filters.get("search")
        if isinstance(search, str) and search.strip():
            rows = [row for row in rows if _matches_search(row, search)]
        for key in ("template_id", "template_name", "description"):
            if key not in filters:
                continue
            expected = filters[key]
            rows = [
                row
                for row in rows
                if str(getattr(row, key, "") or "") == str(expected or "")
            ]
        if order_by:
            for field, is_desc in reversed(list(order_by)):
                rows.sort(
                    key=lambda row, f=field: (
                        getattr(row, f, None) is None,
                        getattr(row, f, None),
                    ),
                    reverse=bool(is_desc),
                )
        return rows[offset:offset + limit]

    async def count_records(self, table: str, filters: dict | None = None) -> int:
        return len(await self.list_records(table, filters, limit=10_000, offset=0))


def _recommendation_row(**overrides: object) -> SimpleNamespace:
    base = {
        "id": 1,
        "template_id": "rec-1",
        "template_name": "推荐",
        "description": None,
        "enabled": True,
        "topic_enabled": False,
        "prompt_enabled": True,
        "model": "",
        "data": None,
        "created_at": None,
        "updated_at": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _model_row(template_id: str = "topic-model") -> SimpleNamespace:
    return SimpleNamespace(
        id=99,
        template_id=template_id,
        template_name="话题模型",
        enabled=True,
    )


@pytest.fixture
def gateway_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def _update(*_args, **_kwargs) -> None:
        calls.append("update")

    async def _counts(*_args, **_kwargs) -> dict[str, int]:
        return {}

    monkeypatch.setattr(recommendation_mod, "update_template_on_referencing_gateways", _update)
    monkeypatch.setattr(recommendation_mod, "count_agent_template_reference_counts", _counts)
    return calls


def test_kind_is_registered_before_agent_templates() -> None:
    assert "recommendation_templates" in TEMPLATE_KIND_ORDER
    assert TEMPLATE_KIND_ORDER.index("recommendation_templates") < TEMPLATE_KIND_ORDER.index(
        AGENT_TEMPLATES_KIND
    )
    spec = TEMPLATE_KIND_SPECS["recommendation_templates"]
    assert RECOMMENDATION_SLOT in spec.slot_keys
    assert _TEMPLATE_HTTP_PATHS["recommendation_templates"] == "/api/v1/recommendation-templates"


def test_row_to_out_is_loadable_via_push_module_map() -> None:
    module_name = _ROW_TO_OUT_MODULES["recommendation_templates"]
    assert module_name == "manager_server.core.template.recommendation_template"
    module = importlib.import_module(module_name)
    loaded = getattr(module, "row_to_out")
    assert loaded is row_to_out
    out = loaded(_recommendation_row())
    assert out.template_id == "rec-1"
    assert out.prompt_enabled is True


@pytest.mark.asyncio
async def test_create_uses_switch_defaults_and_skips_gateway(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(rows=[_model_row()])
    service = RecommendationTemplateService(handler)
    out = await service.create(
        RecommendationTemplateCreateBody(template_name="默认推荐", model="topic-model")
    )
    assert gateway_calls == []
    assert len(handler.created) == 1
    payload = handler.created[0][1]
    assert payload["enabled"] is True
    assert payload["model"] == "topic-model"
    for key, expected in DEFAULT_RECOMMENDATION_SWITCHES.items():
        assert payload[key] is expected
        assert getattr(out, key) is expected
    assert payload["data"] is None


@pytest.mark.asyncio
async def test_create_requires_existing_model(gateway_calls: list[str]) -> None:
    handler = _MemoryHandler()
    service = RecommendationTemplateService(handler)
    with pytest.raises(ValueError, match="model is required"):
        await service.create(RecommendationTemplateCreateBody(template_name="默认推荐"))
    handler = _MemoryHandler(rows=[_model_row()])
    service = RecommendationTemplateService(handler)
    with pytest.raises(ValueError, match="not found"):
        await service.create(
            RecommendationTemplateCreateBody(template_name="默认推荐", model="missing-model")
        )
    assert gateway_calls == []
    assert handler.created == []


@pytest.mark.asyncio
async def test_patch_normalizes_switch_and_pushes_before_db(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(_recommendation_row())
    service = RecommendationTemplateService(handler)
    out = await service.update(
        "rec-1",
        RecommendationTemplateUpdateBody(topic_enabled=True),
    )
    assert gateway_calls == ["update"]
    assert len(handler.updated) == 1
    stored = handler.updated[0][2]
    assert stored["topic_enabled"] is True
    assert "prompt_enabled" not in stored
    assert out is not None
    assert out.topic_enabled is True


@pytest.mark.asyncio
async def test_invalid_data_is_rejected_before_gateway(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(_recommendation_row())
    service = RecommendationTemplateService(handler)
    with pytest.raises(ValueError, match="JSON object or null"):
        await service.update(
            "rec-1",
            RecommendationTemplateUpdateBody.model_construct(data="bad"),  # type: ignore[arg-type]
        )
    assert gateway_calls == []
    assert handler.updated == []


@pytest.mark.asyncio
async def test_invalid_model_is_rejected_before_gateway(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(_recommendation_row())
    service = RecommendationTemplateService(handler)
    with pytest.raises(ValueError, match="not credentials"):
        await service.update("rec-1", RecommendationTemplateUpdateBody(model="secret api_key=1"))
    with pytest.raises(ValueError, match="model is required"):
        await service.update("rec-1", RecommendationTemplateUpdateBody(model=""))
    assert gateway_calls == []
    assert handler.updated == []


@pytest.mark.asyncio
async def test_explicit_null_on_required_fields_is_ignored(
    gateway_calls: list[str],
) -> None:
    handler = _MemoryHandler(_recommendation_row(template_name="保留原名", enabled=True))
    service = RecommendationTemplateService(handler)
    out = await service.update(
        "rec-1",
        RecommendationTemplateUpdateBody.model_construct(
            template_name=None,
            enabled=None,
            topic_enabled=True,
        ),
    )
    assert gateway_calls == ["update"]
    assert len(handler.updated) == 1
    stored = handler.updated[0][2]
    assert "template_name" not in stored
    assert "enabled" not in stored
    assert stored["topic_enabled"] is True
    assert out is not None
    assert out.template_name == "保留原名"
    assert out.enabled is True
    assert out.topic_enabled is True


def test_escape_like_keeps_user_wildcards_literal() -> None:
    assert _escape_like("a%b_c\\d") == "a\\%b\\_c\\\\d"


@pytest.mark.asyncio
async def test_list_search_paginates_without_loading_cap(
    gateway_calls: list[str],
) -> None:
    rows = [
        _recommendation_row(id=1, template_id="keep-1", template_name="Alpha Rec"),
        _recommendation_row(id=2, template_id="skip-1", template_name="Other"),
        _recommendation_row(id=3, template_id="keep-2", template_name="alpha hint"),
        _recommendation_row(id=4, template_id="keep-3", template_name="ALPHA tip"),
    ]
    handler = _MemoryHandler(rows=rows)
    service = RecommendationTemplateService(handler)
    page1 = await service.list_templates(
        RecommendationTemplateListQuery(search="alpha", page=1, page_size=2)
    )
    assert page1["total"] == 3
    assert [item["template_id"] for item in page1["items"]] == ["keep-1", "keep-2"]
    page2 = await service.list_templates(
        RecommendationTemplateListQuery(search="alpha", page=2, page_size=2)
    )
    assert [item["template_id"] for item in page2["items"]] == ["keep-3"]


@pytest.mark.asyncio
async def test_list_search_uses_sql_like_and_paginates(manager_api) -> None:
    """真实 SQLite 路径：搜索下推到 LIKE，total 不被 1 万条上限截断。"""
    from datetime import timedelta

    from manager_server.infrastructure.utils import utc_now

    handler = manager_api.handler
    base = utc_now()
    for index, name in enumerate(("Alpha Rec", "Other", "alpha hint", "ALPHA tip"), start=1):
        stamp = base + timedelta(seconds=index)
        await handler.create(
            "recommendation_template",
            {
                "created_at": stamp,
                "updated_at": stamp,
                "template_id": f"sql-rec-{index}",
                "template_name": name,
                "enabled": True,
                "topic_enabled": False,
                "prompt_enabled": True,
                "model": "",
            },
        )
    service = RecommendationTemplateService(handler)
    page1 = await service.list_templates(
        RecommendationTemplateListQuery(
            search="alpha", page=1, page_size=2, sort_by="updated_at", sort_order="asc"
        )
    )
    assert page1["total"] == 3
    assert [item["template_id"] for item in page1["items"]] == [
        "sql-rec-1",
        "sql-rec-3",
    ]
    page2 = await service.list_templates(
        RecommendationTemplateListQuery(
            search="alpha", page=2, page_size=2, sort_by="updated_at", sort_order="asc"
        )
    )
    assert [item["template_id"] for item in page2["items"]] == ["sql-rec-4"]