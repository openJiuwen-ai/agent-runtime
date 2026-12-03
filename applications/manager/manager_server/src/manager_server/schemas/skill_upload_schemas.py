"""企业版 Skill 按包上传审批 API 请求模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class SkillUploadSubmitBody(BaseModel):
    """用户面提交：描述符必须原样转发 AgentServer 的产物。"""

    model_config = ConfigDict(populate_by_name=True)

    cluster_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        validation_alias=AliasChoices("cluster_id", "jiuwenclaw_id"),
    )
    group_id: str = Field(default="", max_length=64)
    bot_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=1024)
    approver_id: str = Field(..., min_length=1, max_length=64)
    replace: bool = False
    package_info: dict[str, Any]


class SkillUploadInstallResultBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    cluster_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        validation_alias=AliasChoices("cluster_id", "jiuwenclaw_id"),
    )
    upload_id: str = Field(..., min_length=32, max_length=32)
    digest: str = Field(..., min_length=1, max_length=80)
    status: Literal["installed", "failed"]
    detail: str | None = Field(default=None, max_length=1024)
