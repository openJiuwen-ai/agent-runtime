"""配置版本管理请求体。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class SaveTemplateDraftBody(BaseModel):
    ref_snapshot: dict[str, Any] | None = None
    data: dict[str, Any] | None = None


class PublishConfigVersionBody(BaseModel):
    version: str | None = Field(default=None, max_length=32)
    description: str | None = Field(default=None, max_length=512)


class SaveClusterDraftBody(BaseModel):
    basic_snapshot: dict[str, Any] | None = None
    admission_snapshot: dict[str, Any] | None = None
    agent_resource_snapshot: list[dict[str, Any]] | None = None
    runtime_resource_snapshot: list[dict[str, Any]] | None = None
    other_config_snapshot: dict[str, Any] | None = None
    data: dict[str, Any] | None = None
