"""模板禁用守卫：被引用时禁用应与删除一样被拒绝。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from manager_server.core.template.errors import TemplateInUseError
from manager_server.core.template.push_template_to_gateway import (
    assert_template_not_referenced,
)
from manager_server.core.template.source_config_template import (
    SourceConfigTemplateService,
)
from manager_server.schemas.template_schemas import SourceConfigTemplateUpdateBody


@pytest.mark.asyncio
async def test_assert_template_not_referenced_raises_for_disable(monkeypatch):
    async def _count(_handler, _template_id, _kind):
        return 2

    monkeypatch.setattr(
        "manager_server.core.template.push_template_to_gateway."
        "count_config_effective_policy_references_for_template",
        _count,
    )

    async def _agent_counts(_handler, slot_keys=None):
        _ = slot_keys
        return {"tpl-1": 2}

    monkeypatch.setattr(
        "manager_server.core.template.push_template_to_gateway."
        "count_agent_template_reference_counts",
        _agent_counts,
    )

    with pytest.raises(TemplateInUseError) as exc:
        await assert_template_not_referenced(
            handler=None,  # type: ignore[arg-type]
            template_id="tpl-1",
            kind="model_templates",
            action="disable",
        )

    assert exc.value.code == "agent_templates_referenced"
    assert exc.value.count == 2
    assert "cannot disable template" in str(exc.value)


@pytest.mark.asyncio
async def test_assert_template_not_referenced_allows_when_unused(monkeypatch):
    async def _count(_handler, _template_id, _kind):
        return 0

    monkeypatch.setattr(
        "manager_server.core.template.push_template_to_gateway."
        "count_config_effective_policy_references_for_template",
        _count,
    )

    async def _agent_counts(_handler, slot_keys=None):
        _ = slot_keys
        return {}

    monkeypatch.setattr(
        "manager_server.core.template.push_template_to_gateway."
        "count_agent_template_reference_counts",
        _agent_counts,
    )

    await assert_template_not_referenced(
        handler=None,  # type: ignore[arg-type]
        template_id="tpl-1",
        kind="model_templates",
        action="disable",
    )


@pytest.mark.asyncio
async def test_source_config_update_disable_blocked_when_referenced(monkeypatch):
    handler = AsyncMock()
    handler.get = AsyncMock(
        return_value=SimpleNamespace(template_id="src-tpl-1", enabled=True)
    )
    handler.update = AsyncMock()
    service = SourceConfigTemplateService(handler)
    push = AsyncMock()

    async def _raise_in_use(*_args, **_kwargs):
        raise TemplateInUseError(
            "agent_templates_referenced",
            1,
            "cannot disable template: 1 template reference(s) exist, "
            "remove references from agent templates first",
        )

    monkeypatch.setattr(
        "manager_server.core.template.source_config_template.assert_template_not_referenced",
        _raise_in_use,
    )
    monkeypatch.setattr(
        "manager_server.core.template.source_config_template."
        "update_template_on_referencing_gateways",
        push,
    )

    with pytest.raises(TemplateInUseError) as exc:
        await service.update(
            "src-tpl-1",
            SourceConfigTemplateUpdateBody(enabled=False),
        )

    assert exc.value.count == 1
    assert "cannot disable template" in str(exc.value)
    push.assert_not_awaited()
    handler.update.assert_not_awaited()
