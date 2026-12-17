# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""集群默认模型回复语言：先推 Gateway ``__default__``，成功后再写 Manager 镜像。无 DELETE。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.manager_config_push import gateway_request

_TABLE = "model_response_language_default"
_GATEWAY_PATH = "/api/v1/model-response-language-default"
_ALLOWED = frozenset({"auto", "zh", "en"})
ModelResponseLanguage = Literal["auto", "zh", "en"]


def _format_ts(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def _require_language(raw: Any) -> ModelResponseLanguage:
    if not isinstance(raw, str):
        raise ValueError("model_response_language must be auto, zh or en")
    token = raw.strip().lower()
    if token not in _ALLOWED:
        raise ValueError("model_response_language must be auto, zh or en")
    return token  # type: ignore[return-value]


def _row_to_dict(obj: Any) -> dict[str, Any]:
    return {
        "id": getattr(obj, "id"),
        "cluster_id": getattr(obj, "cluster_id"),
        "model_response_language": _require_language(
            getattr(obj, "model_response_language", None)
        ),
        "created_at": _format_ts(getattr(obj, "created_at", None)),
        "updated_at": _format_ts(getattr(obj, "updated_at", None)),
    }


def _row_to_gateway_body(obj: Any) -> dict[str, Any]:
    return {
        "model_response_language": _require_language(
            getattr(obj, "model_response_language", None)
        )
    }


async def push_model_response_language_default_sync_to_gateway(
    handler: DBHandler,
    cluster_id: str,
) -> dict[str, Any]:
    """全量同步：有镜像才 PUT Gateway；无镜像不自动建 ``__default__``。"""
    jid = str(cluster_id or "").strip()
    if not jid:
        raise ValueError("cluster_id is required")
    row = await handler.get(_TABLE, {"cluster_id": jid})
    if row is None:
        return {
            "success_flag": True,
            "result": {"synced": False},
            "transport": "http",
        }
    return await gateway_request(
        jid,
        "PUT",
        _GATEWAY_PATH,
        _row_to_gateway_body(row),
    )


class ModelResponseLanguageDefaultService:

    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def get(self, cluster_id: str) -> dict[str, Any] | None:
        existing = await self._handler.get(_TABLE, {"cluster_id": cluster_id})
        if existing is None:
            return None
        return _row_to_dict(existing)

    async def upsert(self, cluster_id: str, *, model_response_language: str) -> dict[str, Any]:
        from manager_server.infrastructure.utils import utc_now

        token = _require_language(model_response_language)
        now = utc_now()
        try:
            await gateway_request(
                cluster_id,
                "PUT",
                _GATEWAY_PATH,
                {"model_response_language": token},
            )
        except Exception as exc:
            raise ValueError(f"failed to sync to gateway: {exc}") from exc

        existing = await self._handler.get(_TABLE, {"cluster_id": cluster_id})
        if existing is not None:
            updated = await self._handler.update(
                _TABLE,
                {"cluster_id": cluster_id},
                {"model_response_language": token, "updated_at": now},
            )
            if updated is None:
                raise ValueError("failed to update model response language default")
            return _row_to_dict(updated)

        created = await self._handler.create(
            _TABLE,
            {
                "cluster_id": cluster_id,
                "model_response_language": token,
                "created_at": now,
                "updated_at": now,
            },
        )
        if created is None:
            raise ValueError("failed to create model response language default")
        return _row_to_dict(created)
