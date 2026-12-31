"""应用配置 API：日志、记忆、审计、定时任务。"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from openjiuwen_runtime.foundation.db.handler import DBHandler
from pydantic import BaseModel, ConfigDict, Field

from manager_server.core.application_config.audit_log_config import AuditLogConfigService
from manager_server.core.application_config.content_masking_config import (
    ContentMaskingConfigService,
)
from manager_server.core.application_config.cron_policy import CronPolicyService
from manager_server.core.application_config.hub_package_catalog import (
    fetch_platform_package_catalog,
)
from manager_server.core.application_config.log_masking_rule import (
    LogMaskingRuleService,
)
from manager_server.core.application_config.logging_config import LoggingConfigService
from manager_server.core.application_config.memory_config import MemoryConfigService
from manager_server.core.application_config.memory_native import parse_memory_config
from manager_server.core.application_config.memory_service import (
    MemoryConfigQuery,
    MemoryEdit,
    MemoryService,
)
from manager_server.core.application_config.model_response_language_default import (
    ModelResponseLanguageDefaultService,
)
from manager_server.core.application_config.task_memory_config import (
    TaskMemoryConfigService,
    TaskMemoryUpsertParams,
)
from manager_server.core.application_config.user_preference_default import (
    UserPreferenceDefaultService,
)
from manager_server.core.config_version.cluster_draft_ops import draft_ops
from manager_server.core.config_version.draft_scope import require_user_id, wants_config_draft
from manager_server.core.skill_source_catalog import (
    fetch_skill_source_catalog,
    list_skill_source_provider_types,
)
from manager_server.infrastructure.cluster_id import validate_cluster_id
from manager_server.infrastructure.db import get_db_handler
from manager_server.routers.auth_guards import CurrentUser
from manager_server.schemas.application_config_schemas import (
    LogMaskingRuleCreateBody,
    LogMaskingRuleListQuery,
    LogMaskingRuleUpdateBody,
)
from manager_server.schemas.common_schemas import INT32_MAX, ResponseModel


async def _draft_jid(handler: DBHandler, cluster_id: str) -> str:
    try:
        return await validate_cluster_id(handler, cluster_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _ops(handler: DBHandler, cluster_id: str, user: Any):
    return draft_ops(handler, cluster_id, require_user_id(user))

application_config_router = APIRouter()
package_catalog_router = APIRouter()


def _task_memory_config_svc(handler: DBHandler) -> TaskMemoryConfigService:
    return TaskMemoryConfigService(handler)


def _log_masking_rule_svc(handler: DBHandler) -> LogMaskingRuleService:
    return LogMaskingRuleService(handler)


def _logging_config_svc(handler: DBHandler) -> LoggingConfigService:
    return LoggingConfigService(handler)


def _content_masking_svc(handler: DBHandler) -> ContentMaskingConfigService:
    return ContentMaskingConfigService(handler)


def _cron_policy_svc(handler: DBHandler) -> CronPolicyService:
    return CronPolicyService(handler)


def _user_preference_default_svc(handler: DBHandler) -> UserPreferenceDefaultService:
    return UserPreferenceDefaultService(handler)


def _model_response_language_default_svc(
    handler: DBHandler,
) -> ModelResponseLanguageDefaultService:
    return ModelResponseLanguageDefaultService(handler)


def _memory_config_svc(handler: DBHandler) -> MemoryConfigService:
    return MemoryConfigService(handler)


def _audit_log_config_svc(handler: DBHandler) -> AuditLogConfigService:
    return AuditLogConfigService(handler)


@application_config_router.get(
    "/{cluster_id}/log-masking-rules",
    response_model=ResponseModel,
)
async def list_log_masking_rules(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[LogMaskingRuleListQuery, Query()],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).list_log_masking(
            enabled=query.enabled, search=query.search
        )
        return ResponseModel(code=200, message="success", data=data)
    svc = _log_masking_rule_svc(handler)
    try:
        data = await svc.list(cluster_id, query)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/log-masking-rules/{rule_id}",
    response_model=ResponseModel,
)
async def get_log_masking_rule(
    cluster_id: str,
    rule_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        row = await _ops(handler, jid, user).get_log_masking(rule_id)
        if row is None:
            raise HTTPException(status_code=404, detail="log masking rule not found")
        return ResponseModel(code=200, message="success", data=row)
    svc = _log_masking_rule_svc(handler)
    try:
        row = await svc.get(cluster_id, rule_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="log masking rule not found")
    return ResponseModel(code=200, message="success", data=row.model_dump(mode="json"))


@application_config_router.post(
    "/{cluster_id}/log-masking-rules",
    response_model=ResponseModel,
)
async def create_log_masking_rule(
    cluster_id: str,
    body: LogMaskingRuleCreateBody,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        payload = body.model_dump()
        payload["source"] = "custom"
        try:
            row = await _ops(handler, jid, user).upsert_log_masking(payload, create=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ResponseModel(code=200, message="success", data=row)
    svc = _log_masking_rule_svc(handler)
    try:
        row = await svc.create(cluster_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=row.model_dump(mode="json"))


@application_config_router.patch(
    "/{cluster_id}/log-masking-rules/{rule_id}",
    response_model=ResponseModel,
)
async def patch_log_masking_rule(
    cluster_id: str,
    rule_id: str,
    body: LogMaskingRuleUpdateBody,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        payload = body.model_dump(exclude_unset=True)
        payload["rule_id"] = rule_id
        try:
            row = await _ops(handler, jid, user).upsert_log_masking(payload, create=False)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return ResponseModel(code=200, message="success", data=row)
    svc = _log_masking_rule_svc(handler)
    try:
        row = await svc.update(cluster_id, rule_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="log masking rule not found")
    return ResponseModel(code=200, message="success", data=row.model_dump(mode="json"))


@application_config_router.delete(
    "/{cluster_id}/log-masking-rules/{rule_id}",
    response_model=ResponseModel,
)
async def delete_log_masking_rule(
    cluster_id: str,
    rule_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        await _ops(handler, jid, user).delete_log_masking(rule_id)
        return ResponseModel(code=200, message="success")
    svc = _log_masking_rule_svc(handler)
    try:
        await svc.delete(cluster_id, rule_id)
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success")


class LoggingConfigUpsertRequest(BaseModel):
    level: str = Field(default="INFO", max_length=16)
    console_level: str | None = Field(default=None, max_length=16)
    gateway: str | None = Field(default=None, max_length=16)
    channel: str | None = Field(default=None, max_length=16)
    agent_server: str | None = Field(default=None, max_length=16)
    full: str | None = Field(default=None, max_length=16)
    harness: str | None = Field(default=None, max_length=16)


@application_config_router.put(
    "/{cluster_id}/logging", response_model=ResponseModel
)
async def upsert_logging_config(
    cluster_id: str,
    body: LoggingConfigUpsertRequest,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).set_other_key("logging", body.model_dump())
        return ResponseModel(code=200, message="success", data=data)
    svc = _logging_config_svc(handler)
    try:
        data = await svc.upsert(
            cluster_id=cluster_id,
            level=body.level,
            console_level=body.console_level,
            gateway=body.gateway,
            channel=body.channel,
            agent_server=body.agent_server,
            full=body.full,
            harness=body.harness,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/logging", response_model=ResponseModel
)
async def get_logging_config(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = (await _ops(handler, jid, user).other()).get("logging")
        if data is None:
            raise HTTPException(status_code=404, detail="logging config not found")
        return ResponseModel(code=200, message="success", data=data)
    svc = _logging_config_svc(handler)
    data = await svc.get(cluster_id=cluster_id)
    if data is None:
        raise HTTPException(status_code=404, detail="logging config not found")
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.delete(
    "/{cluster_id}/logging", response_model=ResponseModel
)
async def delete_logging_config(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        await _ops(handler, jid, user).set_other_key("logging", None)
        return ResponseModel(code=200, message="success")
    svc = _logging_config_svc(handler)
    try:
        await svc.delete(cluster_id=cluster_id)
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success")


class ContentMaskingRuleRequest(BaseModel):
    """网页出站脱敏规则：与 Gateway ``content_masking_config.rules`` 同构。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(..., min_length=1, max_length=64)
    pattern: str = Field(..., min_length=1, max_length=256)


class ContentMaskingUpsertRequest(BaseModel):
    """整段内容脱敏配置（单文档）；PUT 全量替换，DELETE 回退 config.yaml。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    enabled: bool = False
    rules: list[ContentMaskingRuleRequest] = Field(default_factory=list, max_length=32)


@application_config_router.put(
    "/{cluster_id}/content-masking", response_model=ResponseModel
)
async def upsert_content_masking(
    cluster_id: str,
    body: ContentMaskingUpsertRequest,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).set_other_key(
            "content_masking",
            {"enabled": body.enabled, "rules": [rule.model_dump() for rule in body.rules]},
        )
        return ResponseModel(code=200, message="success", data=data)
    svc = _content_masking_svc(handler)
    try:
        data = await svc.upsert(
            cluster_id=cluster_id,
            enabled=body.enabled,
            rules=[rule.model_dump() for rule in body.rules],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/content-masking", response_model=ResponseModel
)
async def get_content_masking(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = (await _ops(handler, jid, user).other()).get("content_masking")
        if data is None:
            raise HTTPException(status_code=404, detail="content masking config not found")
        return ResponseModel(code=200, message="success", data=data)
    svc = _content_masking_svc(handler)
    data = await svc.get(cluster_id=cluster_id)
    if data is None:
        raise HTTPException(status_code=404, detail="content masking config not found")
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.delete(
    "/{cluster_id}/content-masking", response_model=ResponseModel
)
async def delete_content_masking(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        await _ops(handler, jid, user).set_other_key("content_masking", None)
        return ResponseModel(code=200, message="success")
    svc = _content_masking_svc(handler)
    try:
        await svc.delete(cluster_id=cluster_id)
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success")


@package_catalog_router.get("/package-catalog", response_model=ResponseModel)
async def get_package_catalog():
    """Hub 平台上的专家和专家团清单。不带集群。"""
    data = await fetch_platform_package_catalog()
    return ResponseModel(code=200, message="success", data=data)


@package_catalog_router.get("/skill-source-catalog", response_model=ResponseModel)
async def get_skill_source_catalog(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    source_id: str = Query(..., min_length=1, max_length=64),
    q: str = Query(default="", max_length=256),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    """按已配置技能源搜索技能目录。不带集群，不安装技能。"""
    data = await fetch_skill_source_catalog(
        handler,
        source_id=source_id,
        q=q,
        page=page,
        page_size=page_size,
    )
    return ResponseModel(code=200, message="success", data=data)


@package_catalog_router.get("/skill-source-provider-types", response_model=ResponseModel)
async def get_skill_source_provider_types():
    """列出管理面已加载的技能源扩展类型。"""
    data = await list_skill_source_provider_types()
    return ResponseModel(code=200, message="success", data=data)


class CronPolicyUpsertRequest(BaseModel):
    max_jobs_per_user: int = Field(..., ge=0, le=INT32_MAX)


@application_config_router.put(
    "/{cluster_id}/cron-policy", response_model=ResponseModel
)
async def upsert_cron_policy(
    cluster_id: str,
    body: CronPolicyUpsertRequest,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).set_other_key("cron_policy", body.model_dump())
        return ResponseModel(code=200, message="success", data=data)
    svc = _cron_policy_svc(handler)
    try:
        data = await svc.upsert(
            cluster_id=cluster_id,
            max_jobs_per_user=body.max_jobs_per_user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/cron-policy", response_model=ResponseModel
)
async def get_cron_policy(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = (await _ops(handler, jid, user).other()).get("cron_policy")
        if data is None:
            raise HTTPException(status_code=404, detail="cron policy not found")
        return ResponseModel(code=200, message="success", data=data)
    svc = _cron_policy_svc(handler)
    data = await svc.get(cluster_id=cluster_id)
    if data is None:
        raise HTTPException(status_code=404, detail="cron policy not found")
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.delete(
    "/{cluster_id}/cron-policy", response_model=ResponseModel
)
async def delete_cron_policy(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        await _ops(handler, jid, user).set_other_key("cron_policy", None)
        return ResponseModel(code=200, message="success")
    svc = _cron_policy_svc(handler)
    try:
        await svc.delete(cluster_id=cluster_id)
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success")


class UserPreferenceDefaultUpsertRequest(BaseModel):
    preferred_language: str = Field(..., min_length=2, max_length=8)
    # 未传=不覆盖；显式 null=清空；对象=覆盖。
    extras: dict[str, Any] | None = Field(default=None)


@application_config_router.put(
    "/{cluster_id}/user-preference-default", response_model=ResponseModel
)
async def upsert_user_preference_default(
    cluster_id: str,
    body: UserPreferenceDefaultUpsertRequest,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    """写集群默认语言：先推 Gateway ``__default__``，成功后再写 MDB 镜像。无 DELETE。"""
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).set_other_key(
            "user_preference_default", body.model_dump(exclude_unset=True)
        )
        return ResponseModel(code=200, message="success", data=data)
    svc = _user_preference_default_svc(handler)
    fields = body.model_dump(exclude_unset=True)
    preferred_language = fields.pop("preferred_language")
    try:
        data = await svc.upsert(
            cluster_id=cluster_id,
            preferred_language=preferred_language,
            **fields,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/user-preference-default", response_model=ResponseModel
)
async def get_user_preference_default(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = (await _ops(handler, jid, user).other()).get("user_preference_default")
        if data is None:
            raise HTTPException(status_code=404, detail="user preference default not found")
        return ResponseModel(code=200, message="success", data=data)
    svc = _user_preference_default_svc(handler)
    data = await svc.get(cluster_id=cluster_id)
    if data is None:
        raise HTTPException(status_code=404, detail="user preference default not found")
    return ResponseModel(code=200, message="success", data=data)


class ModelResponseLanguageDefaultUpsertRequest(BaseModel):
    model_response_language: str = Field(..., min_length=2, max_length=8)


@application_config_router.put(
    "/{cluster_id}/model-response-language-default", response_model=ResponseModel
)
async def upsert_model_response_language_default(
    cluster_id: str,
    body: ModelResponseLanguageDefaultUpsertRequest,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    """写集群默认模型回复语言：先推 Gateway，成功后再写镜像。无 DELETE。"""
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).set_other_key(
            "model_response_language_default", body.model_dump()
        )
        return ResponseModel(code=200, message="success", data=data)
    svc = _model_response_language_default_svc(handler)
    try:
        data = await svc.upsert(
            cluster_id=cluster_id,
            model_response_language=body.model_response_language,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/model-response-language-default", response_model=ResponseModel
)
async def get_model_response_language_default(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = (await _ops(handler, jid, user).other()).get("model_response_language_default")
        if data is None:
            raise HTTPException(
                status_code=404, detail="model response language default not found"
            )
        return ResponseModel(code=200, message="success", data=data)
    svc = _model_response_language_default_svc(handler)
    data = await svc.get(cluster_id=cluster_id)
    if data is None:
        raise HTTPException(
            status_code=404, detail="model response language default not found"
        )
    return ResponseModel(code=200, message="success", data=data)


class TaskMemoryUpsertRequest(BaseModel):
    enabled: bool = Field(default=False)
    llm_model: str = Field(default="", max_length=256)
    embedding_model: str = Field(default="", max_length=256)
    api_key: str = Field(default="", max_length=512)
    api_base: str = Field(default="", max_length=1024)
    retrieval_algo: str | None = Field(default=None, max_length=64)
    summary_algo: str | None = Field(default=None, max_length=64)


@application_config_router.put(
    "/{cluster_id}/task-memory", response_model=ResponseModel
)
async def upsert_task_memory(
    cluster_id: str,
    body: TaskMemoryUpsertRequest,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).set_other_key("task_memory", body.model_dump())
        return ResponseModel(code=200, message="success", data=data)
    svc = _task_memory_config_svc(handler)
    try:
        data = await svc.upsert(
            cluster_id=cluster_id,
            params=TaskMemoryUpsertParams(
                enabled=body.enabled,
                llm_model=body.llm_model,
                embedding_model=body.embedding_model,
                api_key=body.api_key,
                api_base=body.api_base,
                retrieval_algo=body.retrieval_algo,
                summary_algo=body.summary_algo,
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/task-memory", response_model=ResponseModel
)
async def get_task_memory(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = (await _ops(handler, jid, user).other()).get("task_memory")
        if data is None:
            raise HTTPException(status_code=404, detail="task memory config not found")
        return ResponseModel(code=200, message="success", data=data)
    svc = _task_memory_config_svc(handler)
    try:
        data = await svc.get(cluster_id=cluster_id)
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.delete(
    "/{cluster_id}/task-memory", response_model=ResponseModel
)
async def delete_task_memory(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        await _ops(handler, jid, user).set_other_key("task_memory", None)
        return ResponseModel(code=200, message="success")
    svc = _task_memory_config_svc(handler)
    try:
        await svc.delete(cluster_id=cluster_id)
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success")


class MemoryConfigUpsertRequest(BaseModel):
    body: dict = Field(
        ...,
        description=(
            "memory 段配置，结构与 config.yaml::memory 一致（mode/engine/"
            "forbidden_memory_definition/external）"
        ),
    )


@application_config_router.put(
    "/{cluster_id}/memory", response_model=ResponseModel
)
async def upsert_memory_config(
    cluster_id: str,
    body: MemoryConfigUpsertRequest,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).set_other_key("memory", {"body": body.body})
        return ResponseModel(code=200, message="success", data=data)
    svc = _memory_config_svc(handler)
    try:
        data = await svc.upsert(cluster_id=cluster_id, body=body.body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/memory", response_model=ResponseModel
)
async def get_memory_config(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = (await _ops(handler, jid, user).other()).get("memory")
        if data is None:
            raise HTTPException(status_code=404, detail="memory config not found")
        return ResponseModel(code=200, message="success", data=data)
    svc = _memory_config_svc(handler)
    data = await svc.get(cluster_id=cluster_id)
    if data is None:
        raise HTTPException(status_code=404, detail="memory config not found")
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.delete(
    "/{cluster_id}/memory", response_model=ResponseModel
)
async def delete_memory_config(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        await _ops(handler, jid, user).set_other_key("memory", None)
        return ResponseModel(code=200, message="success")
    svc = _memory_config_svc(handler)
    try:
        await svc.delete(cluster_id=cluster_id)
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success")


class AuditLogUpsertRequest(BaseModel):
    """§5.2 payload 作请求根对象；service 不接收（进程本地项）。"""

    model_config = ConfigDict(extra="forbid")

    format: dict[str, Any] = Field(..., description="字段清单 format")
    otel: dict[str, Any] | None = Field(default=None)
    ntp: dict[str, Any] | None = Field(default=None)
    data_center: str | None = Field(default=None, max_length=32)
    system_code: str | None = Field(default=None, max_length=64)
    node: str | None = Field(default=None, max_length=128)


@application_config_router.put(
    "/{cluster_id}/audit-log", response_model=ResponseModel
)
async def upsert_audit_log_config(
    cluster_id: str,
    body: AuditLogUpsertRequest,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = await _ops(handler, jid, user).set_other_key(
            "audit_log", body.model_dump(exclude_unset=True)
        )
        return ResponseModel(code=200, message="success", data=data)
    svc = _audit_log_config_svc(handler)
    payload = body.model_dump(exclude_unset=True)
    try:
        data = await svc.upsert(cluster_id=cluster_id, payload=payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.get(
    "/{cluster_id}/audit-log", response_model=ResponseModel
)
async def get_audit_log_config(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        data = (await _ops(handler, jid, user).other()).get("audit_log")
        if data is None:
            raise HTTPException(status_code=404, detail="audit log config not found")
        return ResponseModel(code=200, message="success", data=data)
    svc = _audit_log_config_svc(handler)
    data = await svc.get(cluster_id=cluster_id)
    if data is None:
        raise HTTPException(status_code=404, detail="audit log config not found")
    return ResponseModel(code=200, message="success", data=data)


@application_config_router.delete(
    "/{cluster_id}/audit-log", response_model=ResponseModel
)
async def delete_audit_log_config(
    cluster_id: str,
    request: Request,
    user: CurrentUser,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    if wants_config_draft(request):
        jid = await _draft_jid(handler, cluster_id)
        await _ops(handler, jid, user).set_other_key("audit_log", None)
        return ResponseModel(code=200, message="success")
    svc = _audit_log_config_svc(handler)
    try:
        await svc.delete(cluster_id=cluster_id)
    except ValueError as exc:
        if "not found" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success")



memory_service_router = APIRouter()
_MEMORY = "/{cluster_id}/memory-service"
_Handler = Annotated[DBHandler, Depends(get_db_handler)]


class PreviewVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_release_revision: int | None = Field(None, ge=0)
    expected_schema_hash: str | None = None
    expected_template_versions: dict[str, str | None] | None = None
    expected_impact_hash: str | None = None
    dry_run: bool = False

    def versions(self):
        return {"dry_run": self.dry_run, "expected_release": self.expected_release_revision,
                "expected_schema_hash": self.expected_schema_hash,
                "expected_template_versions": self.expected_template_versions,
                "expected_impact_hash": self.expected_impact_hash}


class ProfileEdit(PreviewVersion):
    expected_revision: int = Field(ge=0)
    spec: dict[str, Any]
    advanced: Any = None
    pod_uid: str | None = None


class ServiceRollback(PreviewVersion):
    release_id: str


class NativeConfig(BaseModel):
    content: str


@memory_service_router.post(f"/clusters{_MEMORY}/config/parse")
async def parse_memory_service_config(cluster_id: str, body: NativeConfig, handler: _Handler):
    data = await parse_memory_config(handler, cluster_id, body.content)
    return ResponseModel(code=200, data=data)


class ProfilePath(BaseModel):
    cluster_id: str
    target_type: str
    key: str


class ProfileDelete(BaseModel):
    expected_revision: int = Field(ge=0)
    dry_run: bool = False
    expected_release_revision: int | None = Field(None, ge=0)
    expected_schema_hash: str | None = None
    expected_template_versions: str | None = None
    expected_impact_hash: str | None = None


async def _memory_workspace(handler: DBHandler, cluster_id: str, user: Any):
    ops = _ops(handler, cluster_id, user)

    async def save(profiles):
        await ops.save_memory_service_profiles(profiles)

    return {"profiles": await ops.memory_service_profiles(), "save": save}


async def _memory_config_view(handler: DBHandler, cluster_id: str, query: MemoryConfigQuery,
                              request: Request, user: Any):
    data = await MemoryService(handler).config(cluster_id, query)
    if wants_config_draft(request) and query.release_id is None:
        data["profiles"] = await _ops(handler, cluster_id, user).memory_service_profiles()
    return data


async def _edit_memory(handler: DBHandler, request: Request, user: Any, change: MemoryEdit):
    service = MemoryService(handler)
    if not wants_config_draft(request):
        return await service.edit(change)
    workspace = await _memory_workspace(handler, change.cid, user)
    result = await service.edit(change, workspace=workspace)
    if change.dry_run:
        return result
    return await _memory_config_view(
        handler, change.cid, MemoryConfigQuery(), request, user
    )


@memory_service_router.get(f"{_MEMORY}/config")
async def memory_service_config(
    cluster_id: str,
    request: Request,
    handler: _Handler,
    user: CurrentUser,
    query: Annotated[MemoryConfigQuery, Query()],
):
    return ResponseModel(code=200, data=await _memory_config_view(
        handler, cluster_id, query, request, user
    ))


@memory_service_router.put(f"{_MEMORY}/profiles/{{target_type}}/{{key}}")
async def edit_memory_profile(path: Annotated[ProfilePath, Depends()], body: ProfileEdit,
                              request: Request, handler: _Handler, user: CurrentUser):
    change = MemoryEdit(path.cluster_id, path.target_type, path.key, body.expected_revision, user.user_id,
                        patch=body.spec, uid=body.pod_uid, advanced=body.advanced, **body.versions())
    return ResponseModel(code=200, data=await _edit_memory(handler, request, user, change))


@memory_service_router.delete(f"{_MEMORY}/profiles/{{target_type}}/{{key}}")
async def delete_memory_profile(path: Annotated[ProfilePath, Depends()], query: Annotated[ProfileDelete, Query()],
                                request: Request, handler: _Handler, user: CurrentUser):
    raw = query.expected_template_versions
    try:
        versions = json.loads(raw) if raw else None
    except ValueError:
        raise HTTPException(409, "REVISION_CONFLICT") from None
    change = MemoryEdit(path.cluster_id, path.target_type, path.key, query.expected_revision, user.user_id,
                        expected_release=query.expected_release_revision, dry_run=query.dry_run,
                        expected_schema_hash=query.expected_schema_hash, expected_template_versions=versions,
                        expected_impact_hash=query.expected_impact_hash)
    return ResponseModel(code=200, data=await _edit_memory(handler, request, user, change))


@memory_service_router.post(f"{_MEMORY}/rollback", summary="整服务回滚，影响集群默认和全部单 Pod 配置层")
async def rollback_memory_service(cluster_id: str, body: ServiceRollback, request: Request,
                                  handler: _Handler, user: CurrentUser):
    change = MemoryEdit(cluster_id, "cluster", cluster_id, None, user.user_id,
                        rollback=body.release_id, **body.versions())
    return ResponseModel(code=200, data=await _edit_memory(handler, request, user, change))


@memory_service_router.post(f"{_MEMORY}/pods/{{pod_name:path}}/restart")
async def restart_memory_pod(cluster_id: str, pod_name: str, handler: _Handler):
    if len(pod_name) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", label)
                                      for label in pod_name.split(".")):
        raise HTTPException(400, "INVALID_POD_NAME")
    data = await MemoryService(handler).restart(cluster_id, pod_name)
    return ResponseModel(code=200, data=data)


@memory_service_router.post(f"{_MEMORY}/rollout-restart")
async def rollout_restart_memory(cluster_id: str, handler: _Handler):
    data = await MemoryService(handler).restart(cluster_id)
    return ResponseModel(code=200, data=data)
