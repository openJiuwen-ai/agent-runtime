# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved
"""Logging 配置业务逻辑：数据库操作 + Gateway 推送。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.manager_config_push import gateway_request

_LOGGING_CONFIG_TABLE = "logging_config"

_VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "NOTSET"})


def _format_ts(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def _validate_level(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    if normalized not in _VALID_LOG_LEVELS:
        raise ValueError(f"invalid {field_name}: {value!r} (valid: {sorted(_VALID_LOG_LEVELS)})")
    return normalized


def _row_to_dict(obj: Any) -> dict[str, Any]:
    return {
        "id": getattr(obj, "id"),
        "cluster_id": getattr(obj, "cluster_id"),
        "level": getattr(obj, "level", "INFO"),
        "console_level": getattr(obj, "console_level", None),
        "gateway": getattr(obj, "gateway", None),
        "channel": getattr(obj, "channel", None),
        "agent_server": getattr(obj, "agent_server", None),
        "full": getattr(obj, "full", None),
        "harness": getattr(obj, "harness", None),
        "created_at": _format_ts(getattr(obj, "created_at", None)),
        "updated_at": _format_ts(getattr(obj, "updated_at", None)),
    }


def _row_to_gateway_body(obj: Any) -> dict[str, Any]:
    return {
        "level": getattr(obj, "level", "INFO") or "INFO",
        "console_level": getattr(obj, "console_level", None),
        "gateway": getattr(obj, "gateway", None),
        "channel": getattr(obj, "channel", None),
        "agent_server": getattr(obj, "agent_server", None),
        "full": getattr(obj, "full", None),
        "harness": getattr(obj, "harness", None),
    }


async def push_logging_config_sync_to_gateway(
    handler: DBHandler,
    cluster_id: str,
) -> dict[str, Any]:
    """全量同步：将 Manager MDB 中该实例 logging 配置 PUT 到 Gateway。"""
    jid = str(cluster_id or "").strip()
    if not jid:
        raise ValueError("cluster_id is required")

    row = await handler.get(_LOGGING_CONFIG_TABLE, {"cluster_id": jid})
    if row is None:
        return {
            "success_flag": True,
            "result": {"synced": False},
            "transport": "http",
        }
    return await gateway_request(
        jid,
        "PUT",
        "/api/v1/logging",
        _row_to_gateway_body(row),
    )


class LoggingConfigService:
    """Logging 配置服务类：封装数据库操作和 Gateway 推送逻辑。"""

    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def get(self, cluster_id: str) -> dict[str, Any] | None:
        existing = await self._handler.get(
            _LOGGING_CONFIG_TABLE,
            {"cluster_id": cluster_id},
        )
        if existing is None:
            return None
        return _row_to_dict(existing)

    async def upsert(
        self,
        cluster_id: str,
        *,
        level: str = "INFO",
        console_level: str | None = None,
        gateway: str | None = None,
        channel: str | None = None,
        agent_server: str | None = None,
        full: str | None = None,
        harness: str | None = None,
    ) -> dict[str, Any]:
        from manager_server.infrastructure.utils import utc_now

        level = _validate_level(level, "level") or "INFO"
        console_level = _validate_level(console_level, "console_level")
        gateway = _validate_level(gateway, "gateway")
        channel = _validate_level(channel, "channel")
        agent_server = _validate_level(agent_server, "agent_server")
        full = _validate_level(full, "full")
        harness = _validate_level(harness, "harness")

        now = utc_now()
        existing = await self._handler.get(
            _LOGGING_CONFIG_TABLE,
            {"cluster_id": cluster_id},
        )

        if existing is not None:
            gateway_body = {
                "level": level,
                "console_level": (
                    console_level
                    if console_level is not None
                    else getattr(existing, "console_level", None)
                ),
                "gateway": gateway if gateway is not None else getattr(existing, "gateway", None),
                "channel": channel if channel is not None else getattr(existing, "channel", None),
                "agent_server": (
                    agent_server
                    if agent_server is not None
                    else getattr(existing, "agent_server", None)
                ),
                "full": full if full is not None else getattr(existing, "full", None),
                "harness": harness if harness is not None else getattr(existing, "harness", None),
            }
        else:
            gateway_body = {
                "level": level,
                "console_level": console_level,
                "gateway": gateway,
                "channel": channel,
                "agent_server": agent_server,
                "full": full,
                "harness": harness,
            }

        try:
            await gateway_request(
                cluster_id,
                "PUT",
                "/api/v1/logging",
                gateway_body,
            )
        except Exception as exc:
            raise ValueError(f"failed to sync to gateway: {exc}") from exc

        if existing is not None:
            update_data: dict[str, Any] = {
                "level": level,
                "updated_at": now,
            }
            if console_level is not None:
                update_data["console_level"] = console_level
            if gateway is not None:
                update_data["gateway"] = gateway
            if channel is not None:
                update_data["channel"] = channel
            if agent_server is not None:
                update_data["agent_server"] = agent_server
            if full is not None:
                update_data["full"] = full
            if harness is not None:
                update_data["harness"] = harness

            updated = await self._handler.update(
                _LOGGING_CONFIG_TABLE,
                {"cluster_id": cluster_id},
                update_data,
            )
            if updated is None:
                raise ValueError("failed to update logging config")
            return _row_to_dict(updated)

        row_data = {
            "cluster_id": cluster_id,
            "level": level,
            "console_level": console_level,
            "gateway": gateway,
            "channel": channel,
            "agent_server": agent_server,
            "full": full,
            "harness": harness,
            "created_at": now,
            "updated_at": now,
        }
        created = await self._handler.create(_LOGGING_CONFIG_TABLE, row_data)
        if created is None:
            raise ValueError("failed to create logging config")
        return _row_to_dict(created)

    async def delete(self, cluster_id: str) -> None:
        existing = await self._handler.get(
            _LOGGING_CONFIG_TABLE,
            {"cluster_id": cluster_id},
        )
        if existing is None:
            raise ValueError("logging config not found")

        try:
            await gateway_request(cluster_id, "DELETE", "/api/v1/logging", {})
        except Exception as exc:
            raise ValueError(f"failed to sync to gateway: {exc}") from exc

        deleted = await self._handler.delete(
            _LOGGING_CONFIG_TABLE,
            {"cluster_id": cluster_id},
        )
        if not deleted:
            raise ValueError("failed to delete logging config")
