# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved

"""模型被引用数计入推荐配置，删除/禁用在仍被推荐配置引用时拒绝。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from manager_server.core.template import model_template as model_mod
from manager_server.core.template.errors import TemplateInUseError
from manager_server.core.template.model_template import ModelTemplateService
from manager_server.core.template.recommendation_template import (
    count_recommendation_model_reference_counts,
    count_recommendation_model_references,
)
from manager_server.schemas.template_schemas import ModelTemplateUpdateBody


class _TableHandler:
    def __init__(self) -> None:
        self.tables: dict[str, list[SimpleNamespace]] = {
            "model_template": [],
            "recommendation_template": [],
            "react_template": [],
            "agent_template": [],
        }
        self.deleted: list[tuple[str, dict]] = []
        self.updated: list[tuple[str, dict, dict]] = []

    async def get(self, table: str, filters: dict) -> SimpleNamespace | None:
        template_id = filters.get("template_id")
        for row in self.tables.get(table, []):
            if str(getattr(row, "template_id", "") or "") == str(template_id):
                return row
        return None

    async def list_records(
        self,
        table: str,
        filters: dict | None = None,
        limit: int = 100,
        offset: int = 0,
        order_by=None,
    ) -> list[SimpleNamespace]:
        del filters, order_by
        rows = list(self.tables.get(table, []))
        return rows[offset:offset + limit]

    async def count_records(self, table: str, filters: dict) -> int:
        return len(await self.list_records(table, filters))

    async def update(self, table: str, filters: dict, payload: dict) -> SimpleNamespace | None:
        self.updated.append((table, filters, payload))
        row = await self.get(table, filters)
        if row is None:
            return None
        for key, value in payload.items():
            setattr(row, key, value)
        return row

    async def delete(self, table: str, filters: dict) -> bool:
        self.deleted.append((table, filters))
        return True


def _model_row() -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        template_id="model-1",
        template_name="模型",
        description=None,
        model_type=[],
        api_base="https://models.example.com/v1",
        api_key="secret",
        model_id="test-model",
        model_provider="OpenAI",
        parameters=None,
        timeout=360,
        retry_count=3,
        verify_ssl=False,
        enabled=True,
        data=None,
        created_at=None,
        updated_at=None,
    )


def _recommendation_row(*, template_id: str, model: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=1,
        template_id=template_id,
        template_name="推荐",
        model=model,
        enabled=True,
    )


@pytest.mark.asyncio
async def test_recommendation_refs_are_counted() -> None:
    handler = _TableHandler()
    handler.tables["recommendation_template"] = [
        _recommendation_row(template_id="rec-1", model="model-1"),
        _recommendation_row(template_id="rec-2", model="model-1"),
        _recommendation_row(template_id="rec-3", model="other"),
        _recommendation_row(template_id="rec-4", model=""),
    ]
    assert await count_recommendation_model_references(handler, "model-1") == 2
    assert await count_recommendation_model_reference_counts(handler) == {
        "model-1": 2,
        "other": 1,
    }


@pytest.mark.asyncio
async def test_model_reference_count_includes_recommendation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _counts(*_args, **_kwargs) -> dict[str, int]:
        return {}

    async def _with_memory(_handler, key, counts):
        assert key == "llm_template_id"
        assert counts == {"model-1": 1}
        return {"model-1": {"reference_count": counts["model-1"], "memory_refs": [{"cluster_id": "c"}]}}

    monkeypatch.setattr(model_mod, "count_agent_template_reference_counts", _counts)
    monkeypatch.setattr(model_mod, "template_references", _with_memory)
    handler = _TableHandler()
    handler.tables["model_template"] = [_model_row()]
    handler.tables["recommendation_template"] = [
        _recommendation_row(template_id="rec-1", model="model-1"),
    ]
    out = await ModelTemplateService(handler).get("model-1")
    assert out is not None
    assert out.reference_count == 2
    assert out.memory_references == [{"cluster_id": "c"}]


@pytest.mark.asyncio
async def test_model_delete_blocked_by_recommendation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(model_mod, "delete_template_on_referencing_gateways", _noop)
    handler = _TableHandler()
    handler.tables["model_template"] = [_model_row()]
    handler.tables["recommendation_template"] = [
        _recommendation_row(template_id="rec-1", model="model-1"),
    ]
    with pytest.raises(TemplateInUseError) as exc:
        await ModelTemplateService(handler).delete("model-1")
    assert exc.value.code == "model_referenced"
    assert exc.value.count == 1
    assert handler.deleted == []


@pytest.mark.asyncio
async def test_model_disable_blocked_by_recommendation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(model_mod, "update_template_on_referencing_gateways", _noop)
    handler = _TableHandler()
    handler.tables["model_template"] = [_model_row()]
    handler.tables["recommendation_template"] = [
        _recommendation_row(template_id="rec-1", model="model-1"),
    ]
    with pytest.raises(TemplateInUseError) as exc:
        await ModelTemplateService(handler).update(
            "model-1",
            ModelTemplateUpdateBody.model_validate({"enabled": False}),
        )
    assert exc.value.code == "model_referenced"
    assert handler.updated == []


def _legacy_react_row(*, template_id: str, model_template_id: str) -> SimpleNamespace:
    """升级前配置过压缩器模型的 react 模板行（残留已下线的 model_template_id）。"""
    return SimpleNamespace(
        id=1,
        template_id=template_id,
        template_name="历史 react 模板",
        description=None,
        enabled=True,
        data={
            "context_engine_config": {
                "dialogue_compressor_config": {
                    "trigger_context_ratio": 0.85,
                    "model_template_id": model_template_id,
                },
                "round_level_compressor_config": {
                    "model_template_id": model_template_id,
                    "model": {"model": "MiniMax-M4"},
                    "model_client": {"api_key": "sk-legacy"},
                },
            }
        },
        created_at=None,
        updated_at=None,
    )


@pytest.mark.asyncio
async def test_model_delete_not_blocked_by_legacy_react_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """存量 react 模板残留的压缩器 model_template_id 不阻塞模型模板删除（#9059 检视意见）。

    字段已下线且界面上不可见/不可编辑，参与拦截会形成无显式出口的阻塞；
    残留内容在 react 模板推送时被剥离。
    """
    async def _noop(*_args, **_kwargs) -> None:
        return None

    class _FakeMemoryService:
        def __init__(self, db) -> None:
            self._db = db

        @staticmethod
        async def preflight(key: str, template_id: str) -> None:
            assert key == "llm_template_id" and template_id == "model-1"

        async def mutate_template(self, key: str, template_id: str, updates) -> bool:
            assert key == "llm_template_id" and updates is None
            return await self._db.delete("model_template", {"template_id": template_id})

    monkeypatch.setattr(model_mod, "delete_template_on_referencing_gateways", _noop)
    monkeypatch.setattr(model_mod, "MemoryService", _FakeMemoryService)
    handler = _TableHandler()
    handler.tables["model_template"] = [_model_row()]
    handler.tables["react_template"] = [
        _legacy_react_row(template_id="rt-1", model_template_id="model-1"),
    ]
    # 历史 react 残留引用存在，但删除不抛 TemplateInUseError
    assert await ModelTemplateService(handler).delete("model-1") is True
    assert handler.deleted == [("model_template", {"template_id": "model-1"})]


@pytest.mark.asyncio
async def test_model_reference_count_excludes_legacy_react_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _counts(*_args, **_kwargs) -> dict[str, int]:
        return {}

    async def _no_memory(_handler, key: str, counts: dict[str, int]) -> dict[str, dict]:
        assert key == "llm_template_id"
        return {tid: {"reference_count": num, "memory_refs": ()} for tid, num in counts.items()}

    monkeypatch.setattr(model_mod, "count_agent_template_reference_counts", _counts)
    monkeypatch.setattr(model_mod, "template_references", _no_memory)
    handler = _TableHandler()
    handler.tables["model_template"] = [_model_row()]
    handler.tables["react_template"] = [
        _legacy_react_row(template_id="rt-1", model_template_id="model-1"),
    ]
    out = await ModelTemplateService(handler).get("model-1")
    assert out is not None
    # 残留引用不计入被引用数
    assert out.reference_count == 0
