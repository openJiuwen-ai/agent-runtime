"""配额 API 请求/响应 Schema。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from manager_server.schemas.common_schemas import INT32_MAX, QUOTA_MAX_BYTES
from manager_server.schemas.template_schemas import SwarmflowConfig


class WorkspaceQuotaEffectiveQuery(BaseModel):
    """查询用户在指定 group/bot 下的生效配额。"""

    user_id: str = Field(..., min_length=1)
    group_id: str = Field(..., min_length=1)
    bot_id: str = Field(..., min_length=1)
    agent_id: str = Field(default="", description="Agent 标识；为空表示不带 agent_id 维度匹配")


class WorkspaceQuotaPolicyListQuery(BaseModel):
    policy_id: str | None = None
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        max_length=256,
        description="搜索策略 ID、名称、描述、匹配范围、来源、来源单号、优先级、配额与阈值",
    )
    sort_by: str | None = Field(
        default=None,
        description=(
            "排序字段：policy_name、policy_desc、priority、match_expr、limit_bytes、"
            "soft_percent、hard_percent、source、source_order_num、updated_at。缺省按 priority 升序"
        ),
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)


class WorkspaceQuotaPolicyCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_name: str = Field(..., min_length=1, max_length=128)
    policy_desc: str | None = Field(default=None, max_length=512)
    match_expr: Any = None
    # 管理员策略须 ≥ 0；负数域留给审批等系统写入（不经本 Create body）。
    priority: int = Field(default=0, ge=0, le=INT32_MAX)
    # TODO(error-code): 长期由后端错误码协议返回稳定校验码；当前超限仍走 FastAPI 422，
    # 前端按 Pydantic type 本地化。上限与前端 QUOTA_MAX_BYTES 保持一致。
    limit_bytes: int = Field(ge=-1, le=QUOTA_MAX_BYTES)
    soft_percent: int = Field(ge=0, le=100, default=80)
    hard_percent: int = Field(ge=0, le=100, default=100)
    source_order_num: str | None = Field(default=None, max_length=64)


class WorkspaceQuotaPolicyPatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_name: str | None = Field(default=None, min_length=1, max_length=128)
    policy_desc: str | None = Field(default=None, max_length=512)
    # TODO(error-code): 同上；PATCH 也须与 Create/前端保持同一上限。
    limit_bytes: int | None = Field(default=None, ge=-1, le=QUOTA_MAX_BYTES)
    match_expr: Any = None
    priority: int | None = Field(default=None, ge=0, le=INT32_MAX)
    soft_percent: int | None = Field(default=None, ge=0, le=100)
    hard_percent: int | None = Field(default=None, ge=0, le=100)
    enabled: bool | None = None


class WorkspaceQuotaUsageListQuery(BaseModel):
    """管理面用量查询。先同步 Gateway 缓存，再查 Manager 表。"""

    user_id: str | None = Field(default=None, max_length=64)
    group_id: str | None = Field(default=None, max_length=64)
    bot_id: str | None = Field(default=None, max_length=64)
    search: str | None = Field(
        default=None,
        max_length=256,
        description="模糊搜索 user_id / group_id / bot_id",
    )
    status: str | None = Field(
        default=None,
        description="过滤状态：ok / warn / block",
    )
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class TeamQuotaPolicyUpsertBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_id: str | None = Field(default=None, max_length=64)
    policy_name: str = Field(default="team-quota", max_length=128)
    policy_desc: str | None = Field(default=None, max_length=512)
    match_expr: Any = None
    priority: int = Field(default=0, ge=0, le=INT32_MAX)
    max_teams_per_user: int = Field(default=5, ge=1, le=1000)
    max_teammates_per_team: int = Field(default=5, ge=1, le=1000)
    max_teams_per_org: int = Field(default=0, ge=0, le=1000)
    enabled: bool = True


class TeamSwarmflowPolicyUpsertBody(BaseModel):
    """团队 swarmflow 策略：swarmflow 载荷复用专家包模板的键白名单校验。"""

    model_config = ConfigDict(extra="forbid")

    policy_id: str | None = Field(default=None, max_length=64)
    policy_name: str = Field(default="team-swarmflow", max_length=128)
    policy_desc: str | None = Field(default=None, max_length=512)
    match_expr: Any = None
    priority: int = Field(default=0, ge=0, le=INT32_MAX)
    swarmflow: SwarmflowConfig | None = None
    enabled: bool = True
