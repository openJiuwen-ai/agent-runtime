"""模型模板 model_template 业务逻辑。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler
from sqlalchemy.exc import IntegrityError

from manager_server.core.template.errors import TemplateInUseError
from manager_server.core.template.model_template_connectivity import (
    probe_model_template_connection,
)
from manager_server.core.template.push_template_to_gateway import (
    assert_template_deletable,
    assert_template_not_referenced,
    count_agent_template_reference_counts,
    delete_template_on_referencing_gateways,
    update_template_on_referencing_gateways,
)
from manager_server.core.template.recommendation_template import (
    count_recommendation_model_reference_counts,
    count_recommendation_model_references,
)
from manager_server.schemas.template_schemas import (
    ModelTemplateConnectionTestBody,
    ModelTemplateConnectionTestOut,
    ModelTemplateCreateBody,
    ModelTemplateListQuery,
    ModelTemplateOut,
    ModelTemplateUpdateBody,
)
from manager_server.schemas.template_slot_schemas import MODEL_TEMPLATE_SLOTS
from manager_server.infrastructure.common import resolve_order_by
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, utc_now
from manager_server.core.application_config.memory_service import MemoryService, template_references
from manager_server.models.template_models import MODEL_TEMPLATE_TABLE_DEF

_MODEL_TEMPLATE_TABLE = MODEL_TEMPLATE_TABLE_DEF.table_name
# 列仍保留以满足非空约束。请求不再写入；重试次数改由执行护栏模板的 transient_max_retries 持有。
MODEL_TEMPLATE_STORED_RETRY_COUNT = 3
_ALLOWED_SORT_FIELDS = frozenset({
    "template_name",
    "description",
    "model_provider",
    "model_id",
    "model_type",
    "api_base",
    "updated_at",
})


class ModelTemplateNameDuplicated(Exception):
    """模型模板名称与其他行重名（大小写不敏感）。"""


def _matches_search(row: Any, query: str) -> bool:
    needle = query.strip().lower()
    if not needle:
        return True
    fields = [
        str(getattr(row, "template_id", "") or ""),
        str(getattr(row, "template_name", "") or ""),
        str(getattr(row, "description", "") or ""),
        str(getattr(row, "model_provider", "") or ""),
        str(getattr(row, "model_id", "") or ""),
        str(getattr(row, "api_base", "") or ""),
        *(getattr(row, "model_type", None) or []),
    ]
    return any(needle in field.lower() for field in fields)


def row_to_out(row: Any, *, reference_count: int = 0, memory_refs=()) -> ModelTemplateOut:
    return ModelTemplateOut(
        id=row.id,
        template_id=str(row.template_id),
        template_name=row.template_name,
        description=row.description,
        model_type=row.model_type,
        api_base=row.api_base,
        api_key=row.api_key,
        model_id=row.model_id,
        model_provider=row.model_provider,
        parameters=row.parameters,
        timeout=row.timeout,
        retry_count=row.retry_count,
        verify_ssl=row.verify_ssl,
        enabled=row.enabled,
        reference_count=reference_count + len(memory_refs),
        memory_references=list(memory_refs),
        data=row.data,
        created_at=iso_datetime(row.created_at),
        updated_at=iso_datetime(row.updated_at),
    )


class ModelTemplateService:
    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def _reference_counts(self) -> dict[str, dict[str, Any]]:
        """Combine agent template and recommendation counts with Memory references."""
        counts = await count_agent_template_reference_counts(
            self._handler, slot_keys=MODEL_TEMPLATE_SLOTS
        )
        for model_id, num in (
            await count_recommendation_model_reference_counts(self._handler)
        ).items():
            counts[model_id] = counts.get(model_id, 0) + num
        return await template_references(self._handler, "llm_template_id", counts)

    async def _assert_extra_model_refs(self, template_id: str, *, action: str) -> None:
        """推荐配置引用不走 Agent 模板槽位，需单独拦截。

        react 压缩器残留的 model_template_id 不参与拦截（同上，#9059）。
        """
        rec_refs = await count_recommendation_model_references(self._handler, template_id)
        if rec_refs > 0:
            raise TemplateInUseError(
                "model_referenced",
                rec_refs,
                f"cannot {action} model template: referenced by {rec_refs} "
                "recommendation config(s)",
            )

    @staticmethod
    def _build_row_for_create(
        body: ModelTemplateCreateBody, *, template_id: str
    ) -> dict[str, Any]:
        return {
            "template_id": template_id,
            "template_name": body.template_name,
            "description": body.description,
            "model_type": body.model_type,
            "api_base": body.api_base,
            "api_key": body.api_key,
            "model_id": body.model_id,
            "model_provider": body.model_provider,
            "parameters": body.parameters,
            "timeout": body.timeout,
            "retry_count": MODEL_TEMPLATE_STORED_RETRY_COUNT,
            "verify_ssl": body.verify_ssl,
            "enabled": body.enabled,
            "data": body.data,
        }

    async def create(
        self,
        body: ModelTemplateCreateBody,
    ) -> ModelTemplateOut:
        template_uuid = new_uuid4()
        row = self._build_row_for_create(body, template_id=template_uuid)
        now = utc_now()
        payload = dict(row)
        payload.setdefault("created_at", now)
        payload.setdefault("updated_at", now)
        try:
            created = await self._handler.create(_MODEL_TEMPLATE_TABLE, payload)
        except IntegrityError as exc:
            # 库级唯一索引（MariaDB *_ci / PG LOWER）撞名 → 409。
            raise ModelTemplateNameDuplicated(body.template_name) from exc
        return row_to_out(created)

    async def get(self, template_id: str) -> ModelTemplateOut | None:
        row = await self._handler.get(_MODEL_TEMPLATE_TABLE, {"template_id": template_id})
        if row is None:
            return None
        counts = await self._reference_counts()
        return row_to_out(row, **counts.get(str(row.template_id), {}))

    async def list_templates(self, query: ModelTemplateListQuery) -> dict[str, Any]:
        page = max(query.page, 1)
        page_size = min(max(query.page_size, 1), 200)
        filters: dict[str, Any] = {}
        if query.enabled is not None:
            filters["enabled"] = query.enabled
        provider_query = (query.model_provider or "").strip()
        if provider_query:
            filters["model_provider"] = provider_query
        model_type = query.model_type

        reference_counts = await self._reference_counts()
        order_by = resolve_order_by(
            query.sort_by, query.sort_order, allowed_sort_fields=_ALLOWED_SORT_FIELDS
        )
        search_query = (query.search or "").strip()
        if search_query or model_type:
            rows = await self._handler.list_records(
                _MODEL_TEMPLATE_TABLE,
                filters,
                limit=10_000,
                offset=0,
                order_by=order_by,
            )
            items = []
            for row in rows:
                if model_type and model_type not in (getattr(row, "model_type", None) or []):
                    continue
                if search_query and not _matches_search(row, search_query):
                    continue
                items.append(
                    row_to_out(
                        row, **reference_counts.get(str(row.template_id), {})
                    ).model_dump(mode="json")
                )
            total = len(items)
            offset = (page - 1) * page_size
            page_items = items[offset:offset + page_size]
            return {
                "items": page_items,
                "total": total,
                "page": page,
                "page_size": page_size,
            }

        offset = (page - 1) * page_size
        rows = await self._handler.list_records(
            _MODEL_TEMPLATE_TABLE,
            filters,
            limit=page_size,
            offset=offset,
            order_by=order_by,
        )
        total = await self._handler.count_records(_MODEL_TEMPLATE_TABLE, filters)
        return {
            "items": [
                row_to_out(
                    row, **reference_counts.get(str(row.template_id), {})
                ).model_dump(mode="json")
                for row in rows
            ],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def update(
        self,
        template_id: str,
        body: ModelTemplateUpdateBody,
    ) -> ModelTemplateOut | None:
        updates = body.model_dump(exclude_unset=True)

        if not updates:
            row = await self._handler.get(
                _MODEL_TEMPLATE_TABLE, {"template_id": template_id}
            )
            if row is None:
                return None
            counts = await self._reference_counts()
            return row_to_out(row, **counts.get(str(row.template_id), {}))

        existing = await self._handler.get(
            _MODEL_TEMPLATE_TABLE, {"template_id": template_id}
        )
        if existing is None:
            return None

        if updates.get("enabled") is False and bool(getattr(existing, "enabled", True)):
            await self._assert_extra_model_refs(template_id, action="disable")
            await assert_template_not_referenced(
                self._handler, template_id, "model_templates", action="disable"
            )

        memory = MemoryService(self._handler)
        await memory.preflight("llm_template_id", template_id, updates)
        await update_template_on_referencing_gateways(
            self._handler,
            "model_templates",
            template_id,
            updates,
        )
        try:
            row = await memory.mutate_template("llm_template_id", template_id, updates)
        except IntegrityError as exc:
            raise ModelTemplateNameDuplicated(
                str(updates.get("template_name") or "")
            ) from exc
        if row is None:
            return None
        # 压缩器模型已下线不可配（#9059）：模型模板更新不再触发引用它的
        # react 模板重推（历史上用于刷新推送时内联的 model/model_client）。
        counts = await self._reference_counts()
        return row_to_out(row, **counts.get(str(row.template_id), {}))

    async def delete(self, template_id: str) -> bool:
        row = await self._handler.get(
            _MODEL_TEMPLATE_TABLE, {"template_id": template_id}
        )
        if row is None:
            return False
        await self._assert_extra_model_refs(template_id, action="delete")
        await assert_template_deletable(
            self._handler, template_id, "model_templates"
        )
        memory = MemoryService(self._handler)
        await memory.preflight("llm_template_id", template_id)
        await delete_template_on_referencing_gateways(
            self._handler,
            "model_templates",
            template_id,
        )
        return await memory.mutate_template("llm_template_id", template_id, None)

    async def test_connection_draft(
        self, body: ModelTemplateConnectionTestBody
    ) -> ModelTemplateConnectionTestOut:
        result = await probe_model_template_connection(
            api_base=body.api_base,
            api_key=body.api_key,
            model_id=body.model_id,
            model_provider=body.model_provider,
            timeout=body.timeout,
            verify_ssl=body.verify_ssl,
            data=body.data,
        )
        return ModelTemplateConnectionTestOut.model_validate(result)

    async def test_connection(
        self, template_id: str
    ) -> ModelTemplateConnectionTestOut | None:
        row = await self._handler.get(
            _MODEL_TEMPLATE_TABLE, {"template_id": template_id}
        )
        if row is None:
            return None
        result = await probe_model_template_connection(
            api_base=str(row.api_base or ""),
            api_key=str(row.api_key or ""),
            model_id=str(row.model_id or ""),
            model_provider=str(row.model_provider or ""),
            timeout=getattr(row, "timeout", None),
            verify_ssl=bool(getattr(row, "verify_ssl", False)),
            data=getattr(row, "data", None) if isinstance(getattr(row, "data", None), dict) else None,
        )
        return ModelTemplateConnectionTestOut.model_validate(result)
