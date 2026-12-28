"""实例资源模块请求体：instance_agent_resource / instance_service_resource。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, Field

from manager_server.infrastructure.match_expr import (
    validate_agent_resource_match_expr,
    validate_match_expr,
)
from manager_server.infrastructure.resource_id import normalize_optional_resource_id
from manager_server.schemas.common_schemas import INT32_MAX, INT32_MIN

MatchExprField = Annotated[Any, BeforeValidator(validate_match_expr)]
AgentMatchExprField = Annotated[Any, BeforeValidator(validate_agent_resource_match_expr)]

# 可选：留空由服务端生成；非空须匹配 [A-Za-z0-9_-]{1,100}（与前端一致）
OptionalResourceId = Annotated[str | None, BeforeValidator(normalize_optional_resource_id)]


class CreateInstanceAgentResourceBody(BaseModel):
    """在实例上新增 Agent 资源；resource_id 可自定，缺省则自动生成。"""

    ref_template_id: str = Field(..., min_length=1, max_length=100)
    match_exprs: list[AgentMatchExprField] = Field(..., min_length=1)
    resource_name: str = Field(..., min_length=1, max_length=128)
    resource_desc: str | None = Field(default=None, max_length=512)
    resource_id: OptionalResourceId = None
    enabled: bool = True
    expires_at: datetime | None = None
    data: dict[str, Any] | None = None
    ref_version: str | None = Field(default=None, max_length=32)


class UpdateInstanceAgentResourceBody(BaseModel):
    """按 resource_id 整份覆盖 Agent 资源（可改绑模板，保留 resource_id）。"""

    # 可选：不传则沿用原绑定；传值则可改绑且保留 resource_id
    ref_template_id: str | None = Field(default=None, min_length=1, max_length=100)
    match_exprs: list[AgentMatchExprField] = Field(..., min_length=1)
    resource_name: str = Field(..., min_length=1, max_length=128)
    resource_desc: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    expires_at: datetime | None = None
    data: dict[str, Any] | None = None
    ref_version: str | None = Field(default=None, max_length=32)


class ListInstanceAgentResourcesQuery(BaseModel):
    """实例 Agent 资源列表查询参数（后端排序/筛选）。"""

    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    search: str | None = Field(default=None, max_length=256)
    enabled: bool | None = None
    sort_by: str | None = Field(
        default=None,
        description="排序字段：resource_id、resource_name、template_name、granted_by、expires_at、enabled、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class CreateInstanceServiceResourceBody(BaseModel):
    """在实例上新增服务资源；resource_id 可自定，缺省则自动生成。"""

    ref_template_id: str = Field(..., min_length=1, max_length=100)
    match_exprs: list[MatchExprField] = Field(..., min_length=1)
    resource_name: str = Field(..., min_length=1, max_length=128)
    resource_desc: str | None = Field(default=None, max_length=512)
    resource_id: OptionalResourceId = None
    # 与 Runtime scope.index / match_index 同义：越小越优先；须落在 INT32。
    priority: int = Field(default=0, ge=INT32_MIN, le=INT32_MAX)
    enabled: bool = True
    expires_at: datetime | None = None
    data: dict[str, Any] | None = None
    ref_version: str | None = Field(default=None, max_length=32)


class UpdateInstanceServiceResourceBody(BaseModel):
    """按 resource_id 整份覆盖服务资源（可改绑模板，保留 resource_id）。"""

    # 可选：不传则沿用原绑定；传值则可改绑且保留 resource_id
    ref_template_id: str | None = Field(default=None, min_length=1, max_length=100)
    match_exprs: list[MatchExprField] = Field(..., min_length=1)
    resource_name: str = Field(..., min_length=1, max_length=128)
    resource_desc: str | None = Field(default=None, max_length=512)
    priority: int = Field(default=0, ge=INT32_MIN, le=INT32_MAX)
    enabled: bool = True
    expires_at: datetime | None = None
    data: dict[str, Any] | None = None
    ref_version: str | None = Field(default=None, max_length=32)


class ListInstanceServiceResourcesQuery(BaseModel):
    """实例服务资源列表查询参数。"""

    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    search: str | None = Field(default=None, max_length=256)
    enabled: bool | None = None
    sort_by: str | None = Field(
        default=None,
        description="排序字段：resource_id、resource_name、template_name、priority、granted_by、expires_at、enabled、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")
