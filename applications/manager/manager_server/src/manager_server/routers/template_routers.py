"""模板 CRUD API：model_template、extension_config_template、skill_prebuilt_template、
permissions_template、execution_guard_template、mcp_template、
service_config_template（全局；服务配置同步 Runtime，其余可下发 Gateway）、
agent_template、service_config_container（容器模板，供运行时模板绑定）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.agent_template import (
    AgentTemplateService,
    TemplateMutationBusy,
    TemplateMutationTimeout,
)
from manager_server.core.template.a2a_access_policy_template import (
    A2AAccessPolicyTemplateService,
)
from manager_server.core.template.a2a_outbound_template import A2AOutboundTemplateService
from manager_server.core.template.a2a_discovery import A2ADiscoveryError, create_candidate
from manager_server.core.template.a2a_discovery_settings import A2ADiscoverySettingsService
from manager_server.core.template.errors import TemplateInUseError, TemplateValidationError
from manager_server.core.template.runtime_validation import (
    maybe_classify_value_error,
    validation_http_detail,
)
from manager_server.core.template.embedding_template import (
    EmbeddingTemplateService,
)
from manager_server.core.template.expert_package_template import (
    ExpertPackageTemplateConflict,
    ExpertPackageTemplateService,
)
from manager_server.core.template.extension_config_template import (
    ExtensionConfigTemplateService,
)
from manager_server.core.template.model_template import (
    ModelTemplateNameDuplicated,
    ModelTemplateService,
)
from manager_server.core.template.mcp_template import McpTemplateService
from manager_server.core.template.source_config_template import (
    SourceConfigTemplateService,
)
from manager_server.core.template.permissions_template import (
    PermissionsTemplateService,
)
from manager_server.core.template.execution_guard_template import (
    ExecutionGuardTemplateService,
)
from manager_server.core.template.advanced_config_template import (
    AdvancedConfigTemplateService,
)
from manager_server.core.template.a2ui_template import A2uiTemplateService
from manager_server.core.template.recommendation_template import RecommendationTemplateService
from manager_server.core.template.react_template import ReactTemplateService
from manager_server.core.template.service_config_container import (
    ServiceConfigContainerService,
)
from manager_server.core.template.service_config_template import (
    ServiceConfigTemplateService,
)
from manager_server.core.template.skill_prebuilt_template import (
    SkillPrebuiltTemplateService,
)
from manager_server.core.config_version.draft_scope import require_user_id
from manager_server.core.config_version.template_draft_edit import (
    overlay_current_user_draft,
    overlay_list_items,
    save_template_patch_as_draft,
)
from manager_server.infrastructure.db import get_db_handler
from manager_server.infrastructure.errors import AppError, ErrorCodes
from manager_server.models.config_version_models import (
    TEMPLATE_TYPE_AGENT,
    TEMPLATE_TYPE_SERVICE,
)
from manager_server.routers.auth_guards import CurrentUser, require_admin
from manager_server.schemas.common_schemas import ResponseModel
from manager_server.schemas.template_schemas import (
    A2AAccessPolicyTemplateCreateBody,
    A2AAccessPolicyTemplateListQuery,
    A2AAccessPolicyTemplateUpdateBody,
    A2AOutboundTemplateCreateBody,
    A2AOutboundDiscoveryBody,
    A2AConfirmRevisionBody,
    A2ADiscoverySettingsBody,
    A2AOutboundTemplateListQuery,
    A2AOutboundTemplateUpdateBody,
    AgentTemplateCreateBody,
    AgentTemplateListQuery,
    AgentTemplateUpdateBody,
    EmbeddingTemplateCreateBody,
    EmbeddingTemplateListQuery,
    EmbeddingTemplateUpdateBody,
    ExpertPackageTemplateCreateBody,
    ExpertPackageTemplateListQuery,
    ExpertPackageTemplateUpdateBody,
    ExtensionConfigTemplateCreateBody,
    ExtensionConfigTemplateListQuery,
    ExtensionConfigTemplateUpdateBody,
    ModelTemplateConnectionTestBody,
    ModelTemplateCreateBody,
    ModelTemplateListQuery,
    ModelTemplateUpdateBody,
    McpTemplateCreateBody,
    McpTemplateListQuery,
    McpTemplateUpdateBody,
    SourceConfigTemplateCreateBody,
    SourceConfigTemplateListQuery,
    SourceConfigTemplateUpdateBody,
    PermissionsTemplateCreateBody,
    PermissionsTemplateListQuery,
    PermissionsTemplateUpdateBody,
    ExecutionGuardTemplateCreateBody,
    ExecutionGuardTemplateListQuery,
    ExecutionGuardTemplateUpdateBody,
    AdvancedConfigTemplateCreateBody,
    AdvancedConfigTemplateListQuery,
    AdvancedConfigTemplateUpdateBody,
    A2uiTemplateCreateBody,
    A2uiTemplateListQuery,
    A2uiTemplateUpdateBody,
    RecommendationTemplateCreateBody,
    RecommendationTemplateListQuery,
    RecommendationTemplateUpdateBody,
    ReactTemplateCreateBody,
    ReactTemplateListQuery,
    ReactTemplateUpdateBody,
    ServiceConfigContainerCreateBody,
    ServiceConfigContainerListQuery,
    ServiceConfigContainerUpdateBody,
    ServiceConfigTemplateCreateBody,
    ServiceConfigTemplateImportBody,
    ServiceConfigTemplateListQuery,
    ServiceConfigTemplateUpdateBody,
    SkillPrebuiltTemplateCreateBody,
    SkillPrebuiltTemplateListQuery,
    SkillPrebuiltTemplateUpdateBody,
    TemplateIdPath,
)

templates_router = APIRouter()
a2a_templates_router = APIRouter(dependencies=[Depends(require_admin)])


def _a2a_outbound_template_svc(handler: DBHandler) -> A2AOutboundTemplateService:
    return A2AOutboundTemplateService(handler)


def _a2a_access_policy_template_svc(handler: DBHandler) -> A2AAccessPolicyTemplateService:
    return A2AAccessPolicyTemplateService(handler)


def _model_template_svc(handler: DBHandler) -> ModelTemplateService:
    return ModelTemplateService(handler)


def _embedding_template_svc(handler: DBHandler) -> EmbeddingTemplateService:
    return EmbeddingTemplateService(handler)


def _extension_config_template_svc(handler: DBHandler) -> ExtensionConfigTemplateService:
    return ExtensionConfigTemplateService(handler)


def _skill_prebuilt_template_svc(handler: DBHandler) -> SkillPrebuiltTemplateService:
    return SkillPrebuiltTemplateService(handler)


def _expert_package_template_svc(handler: DBHandler) -> ExpertPackageTemplateService:
    return ExpertPackageTemplateService(handler)


def _permissions_template_svc(handler: DBHandler) -> PermissionsTemplateService:
    return PermissionsTemplateService(handler)


def _execution_guard_template_svc(handler: DBHandler) -> ExecutionGuardTemplateService:
    return ExecutionGuardTemplateService(handler)


def _advanced_config_template_svc(handler: DBHandler) -> AdvancedConfigTemplateService:
    return AdvancedConfigTemplateService(handler)


def _a2ui_template_svc(handler: DBHandler) -> A2uiTemplateService:
    return A2uiTemplateService(handler)


def _recommendation_template_svc(handler: DBHandler) -> RecommendationTemplateService:
    return RecommendationTemplateService(handler)


def _react_template_svc(handler: DBHandler) -> ReactTemplateService:
    return ReactTemplateService(handler)


def _mcp_template_svc(handler: DBHandler) -> McpTemplateService:
    return McpTemplateService(handler)


def _source_config_template_svc(handler: DBHandler) -> SourceConfigTemplateService:
    return SourceConfigTemplateService(handler)


def _service_config_template_svc(handler: DBHandler) -> ServiceConfigTemplateService:
    return ServiceConfigTemplateService(handler)


def _service_config_container_svc(handler: DBHandler) -> ServiceConfigContainerService:
    return ServiceConfigContainerService(handler)


def _agent_template_svc(handler: DBHandler) -> AgentTemplateService:
    return AgentTemplateService(handler)


def _http_from_value_error(exc: ValueError) -> HTTPException:
    """ValueError → 400；可本地化错误保留 code 供前端映射。"""
    if isinstance(exc, TemplateInUseError):
        return HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc), "count": exc.count},
        )
    classified = maybe_classify_value_error(exc)
    if isinstance(classified, TemplateValidationError):
        return HTTPException(
            status_code=400,
            detail=validation_http_detail(classified),
        )
    return HTTPException(status_code=400, detail=str(exc))


# --- a2a_outbound_template ---


@a2a_templates_router.get("/a2a-discovery-settings", response_model=ResponseModel)
async def get_a2a_discovery_settings(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    data = await A2ADiscoverySettingsService(handler).get()
    return ResponseModel(code=200, message="success", data=data.model_dump())


@a2a_templates_router.put("/a2a-discovery-settings", response_model=ResponseModel)
async def update_a2a_discovery_settings(
    body: A2ADiscoverySettingsBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    service = A2ADiscoverySettingsService(handler)
    data = await service.update(body)
    try:
        await _a2a_outbound_template_svc(handler).disable_disallowed(data)
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Network settings saved, but disabling disallowed templates failed.",
        ) from exc
    return ResponseModel(code=200, message="success", data=data.model_dump())


@a2a_templates_router.post(
    "/a2a-outbound-templates",
    response_model=ResponseModel,
)
async def create_a2a_outbound_template(
    body: A2AOutboundTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    """Register a server-discovered A2A Agent candidate."""
    try:
        data = await _a2a_outbound_template_svc(handler).create(body)
    except (A2ADiscoveryError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ResponseModel(code=200, message="success", data=data.model_dump())


@a2a_templates_router.post("/a2a-outbound-discoveries", response_model=ResponseModel)
async def discover_a2a_outbound_template(
    body: A2AOutboundDiscoveryBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        data = await create_candidate(handler, body.url, body.card_path)
    except A2ADiscoveryError as exc:
        raise HTTPException(
            status_code=400, detail={"code": exc.code, "message": exc.summary}
        ) from exc
    return ResponseModel(code=200, message="success", data=data)


@a2a_templates_router.get("/a2a-outbound-templates", response_model=ResponseModel)
async def list_a2a_outbound_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[A2AOutboundTemplateListQuery, Query()],
):
    data = await _a2a_outbound_template_svc(handler).list_templates(query)
    return ResponseModel(code=200, message="success", data=data)


@a2a_templates_router.get(
    "/a2a-outbound-templates/{template_id}/edit", response_model=ResponseModel
)
async def edit_a2a_outbound_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    row = await _a2a_outbound_template_svc(handler).get_for_edit(template_id)
    if row is None:
        raise HTTPException(status_code=404, detail="a2a outbound template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@a2a_templates_router.get("/a2a-outbound-templates/{template_id}", response_model=ResponseModel)
async def get_a2a_outbound_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    row = await _a2a_outbound_template_svc(handler).get(template_id)
    if row is None:
        raise HTTPException(status_code=404, detail="a2a outbound template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@a2a_templates_router.patch("/a2a-outbound-templates/{template_id}", response_model=ResponseModel)
async def update_a2a_outbound_template(
    template_id: TemplateIdPath,
    body: A2AOutboundTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    row = await _a2a_outbound_template_svc(handler).update(template_id, body)
    if row is None:
        raise HTTPException(status_code=404, detail="a2a outbound template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@a2a_templates_router.delete("/a2a-outbound-templates/{template_id}", response_model=ResponseModel)
async def delete_a2a_outbound_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        deleted = await _a2a_outbound_template_svc(handler).delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not deleted:
        raise HTTPException(status_code=404, detail="a2a outbound template not found")
    return ResponseModel(code=200, message="success", data={"deleted": True})


@a2a_templates_router.post(
    "/a2a-outbound-templates/{template_id}:refresh", response_model=ResponseModel
)
async def refresh_a2a_outbound_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        row = await _a2a_outbound_template_svc(handler).refresh(template_id)
    except A2ADiscoveryError as exc:
        raise HTTPException(
            status_code=400, detail={"code": exc.code, "message": exc.summary}
        ) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="a2a outbound template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@a2a_templates_router.post(
    "/a2a-outbound-templates/{template_id}:confirm-revision",
    response_model=ResponseModel,
)
async def confirm_a2a_outbound_template_revision(
    template_id: TemplateIdPath,
    body: A2AConfirmRevisionBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        row = await _a2a_outbound_template_svc(handler).confirm_revision(
            template_id, accept=body.accept
        )
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="a2a outbound template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


# --- a2a_access_policy_template ---


@a2a_templates_router.post("/a2a-access-policies", response_model=ResponseModel)
async def create_a2a_access_policy(
    body: A2AAccessPolicyTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        data = await _a2a_access_policy_template_svc(handler).create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@a2a_templates_router.get("/a2a-access-policies", response_model=ResponseModel)
async def list_a2a_access_policies(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[A2AAccessPolicyTemplateListQuery, Query()],
):
    data = await _a2a_access_policy_template_svc(handler).list_templates(query)
    return ResponseModel(code=200, message="success", data=data)


@a2a_templates_router.get("/a2a-access-policies/{policy_id}", response_model=ResponseModel)
async def get_a2a_access_policy(
    policy_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    row = await _a2a_access_policy_template_svc(handler).get(policy_id)
    if row is None:
        raise HTTPException(status_code=404, detail="a2a access policy not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@a2a_templates_router.patch("/a2a-access-policies/{policy_id}", response_model=ResponseModel)
async def update_a2a_access_policy(
    policy_id: TemplateIdPath,
    body: A2AAccessPolicyTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        row = await _a2a_access_policy_template_svc(handler).update(policy_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="a2a access policy not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@a2a_templates_router.delete("/a2a-access-policies/{policy_id}", response_model=ResponseModel)
async def delete_a2a_access_policy(
    policy_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        deleted = await _a2a_access_policy_template_svc(handler).delete(policy_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not deleted:
        raise HTTPException(status_code=404, detail="a2a access policy not found")
    return ResponseModel(code=200, message="success", data={"deleted": True})


# --- agent_template ---


templates_router.include_router(a2a_templates_router)


@templates_router.get("/agent-templates/", response_model=ResponseModel)
async def list_agent_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[AgentTemplateListQuery, Query()],
    user: CurrentUser,
):
    data = await _agent_template_svc(handler).list(query)
    data["items"] = await overlay_list_items(
        handler, TEMPLATE_TYPE_AGENT, require_user_id(user), data.get("items") or []
    )
    return ResponseModel(code=200, message="success", data=data)


@templates_router.post("/agent-templates/", response_model=ResponseModel)
async def create_agent_template(
    body: AgentTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        return ResponseModel(
            code=200, message="success", data=await _agent_template_svc(handler).create(body)
        )
    except ValueError as exc:
        raise _http_from_value_error(exc) from None


@templates_router.get(
    "/agent-templates/{template_id}",
    response_model=ResponseModel,
)
async def get_agent_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    user: CurrentUser,
):
    row = await _agent_template_svc(handler).get(template_id)
    if row is None:
        raise HTTPException(status_code=404, detail="agent_template not found")
    return ResponseModel(
        code=200,
        message="success",
        data=await overlay_current_user_draft(
            handler, TEMPLATE_TYPE_AGENT, template_id, require_user_id(user), row
        ),
    )


@templates_router.patch(
    "/agent-templates/{template_id}",
    response_model=ResponseModel,
)
async def update_agent_template(
    template_id: TemplateIdPath,
    body: AgentTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    user: CurrentUser,
):
    try:
        if await _agent_template_svc(handler).get(template_id) is None:
            raise HTTPException(status_code=404, detail="agent_template not found")
        row = await save_template_patch_as_draft(
            handler,
            TEMPLATE_TYPE_AGENT,
            template_id,
            require_user_id(user),
            body.model_dump(exclude_unset=True),
        )
    except TemplateMutationBusy as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)}) from None
    except TemplateMutationTimeout as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except TemplateInUseError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc), "count": exc.count},
        ) from None
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=row)


@templates_router.delete(
    "/agent-templates/{template_id}",
    response_model=ResponseModel,
)
async def delete_agent_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        ok = await _agent_template_svc(handler).delete(template_id)
    except TemplateMutationBusy as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)}) from None
    except TemplateMutationTimeout as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    except TemplateInUseError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc), "count": exc.count},
        ) from None
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="agent_template not found")
    return ResponseModel(code=200, message="success", data={"deleted": True})


# --- model_template ---


@templates_router.post("/model-templates", response_model=ResponseModel)
async def create_model_template(
    body: ModelTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _model_template_svc(handler)
    try:
        data = await svc.create(body)
    except ModelTemplateNameDuplicated as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "model_template_name_duplicated", "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.post("/model-templates/test-connection", response_model=ResponseModel)
async def test_model_template_connection_draft(
    body: ModelTemplateConnectionTestBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    """用当前表单草稿探测 API Base / Key（不必先保存）。"""
    svc = _model_template_svc(handler)
    data = await svc.test_connection_draft(body)
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/model-templates", response_model=ResponseModel)
async def list_model_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[ModelTemplateListQuery, Query()],
):
    svc = _model_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/model-templates/{template_id}", response_model=ResponseModel)
async def get_model_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _model_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="model template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/model-templates/{template_id}", response_model=ResponseModel)
async def update_model_template(
    template_id: TemplateIdPath,
    body: ModelTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _model_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ModelTemplateNameDuplicated as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "model_template_name_duplicated", "message": str(exc)},
        ) from None
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="model template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/model-templates/{template_id}", response_model=ResponseModel)
async def delete_model_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _model_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="model template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


@templates_router.post(
    "/model-templates/{template_id}/test-connection", response_model=ResponseModel
)
async def test_model_template_connection(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    """用已保存模板探测 API Base / Key 连通性。"""
    svc = _model_template_svc(handler)
    data = await svc.test_connection(template_id)
    if data is None:
        raise HTTPException(status_code=404, detail="model template not found")
    return ResponseModel(code=200, message="success", data=data.model_dump())


# --- embedding_template ---


@templates_router.post("/embedding-templates", response_model=ResponseModel)
async def create_embedding_template(
    body: EmbeddingTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _embedding_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/embedding-templates", response_model=ResponseModel)
async def list_embedding_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[EmbeddingTemplateListQuery, Query()],
):
    svc = _embedding_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/embedding-templates/{template_id}", response_model=ResponseModel)
async def get_embedding_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _embedding_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="embedding template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/embedding-templates/{template_id}", response_model=ResponseModel)
async def update_embedding_template(
    template_id: TemplateIdPath,
    body: EmbeddingTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _embedding_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="embedding template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/embedding-templates/{template_id}", response_model=ResponseModel)
async def delete_embedding_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _embedding_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="embedding template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- extension_config_template ---


@templates_router.post("/extension-config-templates", response_model=ResponseModel)
async def create_extension_config_template(
    body: ExtensionConfigTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _extension_config_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/extension-config-templates", response_model=ResponseModel)
async def list_extension_config_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[ExtensionConfigTemplateListQuery, Query()],
):
    svc = _extension_config_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/extension-config-templates/{template_id}", response_model=ResponseModel)
async def get_extension_config_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _extension_config_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="extension config template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/extension-config-templates/{template_id}", response_model=ResponseModel)
async def update_extension_config_template(
    template_id: TemplateIdPath,
    body: ExtensionConfigTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _extension_config_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="extension config template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/extension-config-templates/{template_id}", response_model=ResponseModel)
async def delete_extension_config_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _extension_config_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="extension config template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- skill_prebuilt_template ---


@templates_router.post("/skill-prebuilt-templates", response_model=ResponseModel)
async def create_skill_prebuilt_template(
    body: SkillPrebuiltTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _skill_prebuilt_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/skill-prebuilt-templates", response_model=ResponseModel)
async def list_skill_prebuilt_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[SkillPrebuiltTemplateListQuery, Query()],
):
    svc = _skill_prebuilt_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get(
    "/skill-prebuilt-templates/{template_id}", response_model=ResponseModel
)
async def get_skill_prebuilt_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _skill_prebuilt_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise AppError(ErrorCodes.SKILL_PREBUILT_TEMPLATE_NOT_FOUND, status_code=404)
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch(
    "/skill-prebuilt-templates/{template_id}", response_model=ResponseModel
)
async def update_skill_prebuilt_template(
    template_id: TemplateIdPath,
    body: SkillPrebuiltTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _skill_prebuilt_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise AppError(ErrorCodes.SKILL_PREBUILT_TEMPLATE_NOT_FOUND, status_code=404)
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete(
    "/skill-prebuilt-templates/{template_id}", response_model=ResponseModel
)
async def delete_skill_prebuilt_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _skill_prebuilt_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise AppError(ErrorCodes.SKILL_PREBUILT_TEMPLATE_NOT_FOUND, status_code=404)
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- expert_package_template ---


@templates_router.post("/expert-package-templates", response_model=ResponseModel)
async def create_expert_package_template(
    body: ExpertPackageTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _expert_package_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/expert-package-templates", response_model=ResponseModel)
async def list_expert_package_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[ExpertPackageTemplateListQuery, Query()],
):
    svc = _expert_package_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get(
    "/expert-package-templates/{template_id}", response_model=ResponseModel
)
async def get_expert_package_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _expert_package_template_svc(handler)
    row = await svc.get(template_id)
    if row is None:
        raise HTTPException(status_code=404, detail="expert package template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch(
    "/expert-package-templates/{template_id}", response_model=ResponseModel
)
async def update_expert_package_template(
    template_id: TemplateIdPath,
    body: ExpertPackageTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _expert_package_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ExpertPackageTemplateConflict as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "stale_template", "message": str(exc)},
        ) from exc
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="expert package template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete(
    "/expert-package-templates/{template_id}", response_model=ResponseModel
)
async def delete_expert_package_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _expert_package_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="expert package template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- permissions_template ---


@templates_router.post("/permissions-templates", response_model=ResponseModel)
async def create_permissions_template(
    body: PermissionsTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _permissions_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/permissions-templates", response_model=ResponseModel)
async def list_permissions_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[PermissionsTemplateListQuery, Query()],
):
    svc = _permissions_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/permissions-templates/{template_id}", response_model=ResponseModel)
async def get_permissions_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _permissions_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="permissions template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/permissions-templates/{template_id}", response_model=ResponseModel)
async def update_permissions_template(
    template_id: TemplateIdPath,
    body: PermissionsTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _permissions_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="permissions template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/permissions-templates/{template_id}", response_model=ResponseModel)
async def delete_permissions_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _permissions_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="permissions template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- execution_guard_template ---


@templates_router.post("/execution-guard-templates", response_model=ResponseModel)
async def create_execution_guard_template(
    body: ExecutionGuardTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _execution_guard_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/execution-guard-templates", response_model=ResponseModel)
async def list_execution_guard_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[ExecutionGuardTemplateListQuery, Query()],
):
    svc = _execution_guard_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/execution-guard-templates/{template_id}", response_model=ResponseModel)
async def get_execution_guard_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _execution_guard_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="execution guard template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/execution-guard-templates/{template_id}", response_model=ResponseModel)
async def update_execution_guard_template(
    template_id: TemplateIdPath,
    body: ExecutionGuardTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _execution_guard_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="execution guard template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/execution-guard-templates/{template_id}", response_model=ResponseModel)
async def delete_execution_guard_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _execution_guard_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="execution guard template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- a2ui_template ---


@templates_router.post("/a2ui-templates", response_model=ResponseModel)
async def create_a2ui_template(
    body: A2uiTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _a2ui_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/a2ui-templates", response_model=ResponseModel)
async def list_a2ui_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[A2uiTemplateListQuery, Query()],
):
    svc = _a2ui_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/a2ui-templates/{template_id}", response_model=ResponseModel)
async def get_a2ui_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _a2ui_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="a2ui template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/a2ui-templates/{template_id}", response_model=ResponseModel)
async def update_a2ui_template(
    template_id: TemplateIdPath,
    body: A2uiTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _a2ui_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="a2ui template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/a2ui-templates/{template_id}", response_model=ResponseModel)
async def delete_a2ui_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _a2ui_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="a2ui template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- recommendation_template ---


@templates_router.post("/recommendation-templates", response_model=ResponseModel)
async def create_recommendation_template(
    body: RecommendationTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _recommendation_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/recommendation-templates", response_model=ResponseModel)
async def list_recommendation_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[RecommendationTemplateListQuery, Query()],
):
    svc = _recommendation_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/recommendation-templates/{template_id}", response_model=ResponseModel)
async def get_recommendation_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _recommendation_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="recommendation template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/recommendation-templates/{template_id}", response_model=ResponseModel)
async def update_recommendation_template(
    template_id: TemplateIdPath,
    body: RecommendationTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _recommendation_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="recommendation template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/recommendation-templates/{template_id}", response_model=ResponseModel)
async def delete_recommendation_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _recommendation_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="recommendation template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- advanced_config_template ---


@templates_router.post("/advanced-config-templates", response_model=ResponseModel)
async def create_advanced_config_template(
    body: AdvancedConfigTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _advanced_config_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/advanced-config-templates", response_model=ResponseModel)
async def list_advanced_config_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[AdvancedConfigTemplateListQuery, Query()],
):
    svc = _advanced_config_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/advanced-config-templates/{template_id}", response_model=ResponseModel)
async def get_advanced_config_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _advanced_config_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="advanced config template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/advanced-config-templates/{template_id}", response_model=ResponseModel)
async def update_advanced_config_template(
    template_id: TemplateIdPath,
    body: AdvancedConfigTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _advanced_config_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="advanced config template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/advanced-config-templates/{template_id}", response_model=ResponseModel)
async def delete_advanced_config_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _advanced_config_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="advanced config template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- mcp_template ---


@templates_router.post("/mcp-templates", response_model=ResponseModel)
async def create_mcp_template(
    body: McpTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _mcp_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/mcp-templates", response_model=ResponseModel)
async def list_mcp_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[McpTemplateListQuery, Query()],
):
    svc = _mcp_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/mcp-templates/{template_id}", response_model=ResponseModel)
async def get_mcp_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _mcp_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="mcp template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/mcp-templates/{template_id}", response_model=ResponseModel)
async def update_mcp_template(
    template_id: TemplateIdPath,
    body: McpTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _mcp_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="mcp template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/mcp-templates/{template_id}", response_model=ResponseModel)
async def delete_mcp_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _mcp_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="mcp template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- source_config_template ---


@templates_router.post("/source-config-templates", response_model=ResponseModel)
async def create_source_config_template(
    body: SourceConfigTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _source_config_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/source-config-templates", response_model=ResponseModel)
async def list_source_config_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[SourceConfigTemplateListQuery, Query()],
):
    svc = _source_config_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get(
    "/source-config-templates/{template_id}", response_model=ResponseModel
)
async def get_source_config_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _source_config_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="source config template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch(
    "/source-config-templates/{template_id}", response_model=ResponseModel
)
async def update_source_config_template(
    template_id: TemplateIdPath,
    body: SourceConfigTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _source_config_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="source config template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete(
    "/source-config-templates/{template_id}", response_model=ResponseModel
)
async def delete_source_config_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _source_config_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="source config template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- react_template ---


@templates_router.post("/react-templates", response_model=ResponseModel)
async def create_react_template(
    body: ReactTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _react_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/react-templates", response_model=ResponseModel)
async def list_react_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[ReactTemplateListQuery, Query()],
):
    svc = _react_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/react-templates/{template_id}", response_model=ResponseModel)
async def get_react_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _react_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="react template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/react-templates/{template_id}", response_model=ResponseModel)
async def update_react_template(
    template_id: TemplateIdPath,
    body: ReactTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _react_template_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="react template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/react-templates/{template_id}", response_model=ResponseModel)
async def delete_react_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _react_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="react template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- service_config_template ---


@templates_router.post("/service-config-templates", response_model=ResponseModel)
async def create_service_config_template(
    body: ServiceConfigTemplateCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _service_config_template_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.post("/service-config-templates/import", response_model=ResponseModel)
async def import_service_config_templates(
    body: ServiceConfigTemplateImportBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    try:
        saved = await _service_config_template_svc(handler).import_templates(body.templates)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=[item.model_dump() for item in saved])


@templates_router.get("/service-config-templates", response_model=ResponseModel)
async def list_service_config_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[ServiceConfigTemplateListQuery, Query()],
    user: CurrentUser,
):
    svc = _service_config_template_svc(handler)
    try:
        data = await svc.list_templates(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    data["items"] = await overlay_list_items(
        handler, TEMPLATE_TYPE_SERVICE, require_user_id(user), data.get("items") or []
    )
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/service-config-templates/{template_id}", response_model=ResponseModel)
async def get_service_config_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    user: CurrentUser,
):
    svc = _service_config_template_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="service config template not found")
    return ResponseModel(
        code=200,
        message="success",
        data=await overlay_current_user_draft(
            handler, TEMPLATE_TYPE_SERVICE, template_id, require_user_id(user), row
        ),
    )


@templates_router.patch("/service-config-templates/{template_id}", response_model=ResponseModel)
async def update_service_config_template(
    template_id: TemplateIdPath,
    body: ServiceConfigTemplateUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    user: CurrentUser,
):
    svc = _service_config_template_svc(handler)
    try:
        existing = await svc.get(template_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="service config template not found")
        updates = body.model_dump(exclude_unset=True)
        if updates.get("enabled") is False and bool(getattr(existing, "enabled", True)):
            from manager_server.core.template.service_config_template import (
                _assert_service_config_not_referenced,
            )

            await _assert_service_config_not_referenced(
                handler, template_id, action="disable"
            )
        row = await save_template_patch_as_draft(
            handler,
            TEMPLATE_TYPE_SERVICE,
            template_id,
            require_user_id(user),
            updates,
        )
    except TemplateInUseError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc), "count": exc.count},
        ) from None
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=row)


@templates_router.delete("/service-config-templates/{template_id}", response_model=ResponseModel)
async def delete_service_config_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _service_config_template_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except TemplateInUseError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": exc.code, "message": str(exc), "count": exc.count},
        ) from None
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="service config template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )


# --- service_config_container（容器模板）---


@templates_router.post("/container-templates", response_model=ResponseModel)
async def create_container_template(
    body: ServiceConfigContainerCreateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _service_config_container_svc(handler)
    try:
        data = await svc.create(body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data.model_dump())


@templates_router.get("/container-templates", response_model=ResponseModel)
async def list_container_templates(
    handler: Annotated[DBHandler, Depends(get_db_handler)],
    query: Annotated[ServiceConfigContainerListQuery, Query()],
):
    svc = _service_config_container_svc(handler)
    try:
        data = await svc.list_containers(query)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    return ResponseModel(code=200, message="success", data=data)


@templates_router.get("/container-templates/{template_id}", response_model=ResponseModel)
async def get_container_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _service_config_container_svc(handler)
    try:
        row = await svc.get(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="container template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.patch("/container-templates/{template_id}", response_model=ResponseModel)
async def update_container_template(
    template_id: TemplateIdPath,
    body: ServiceConfigContainerUpdateBody,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _service_config_container_svc(handler)
    try:
        row = await svc.update(template_id, body)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if row is None:
        raise HTTPException(status_code=404, detail="container template not found")
    return ResponseModel(code=200, message="success", data=row.model_dump())


@templates_router.delete("/container-templates/{template_id}", response_model=ResponseModel)
async def delete_container_template(
    template_id: TemplateIdPath,
    handler: Annotated[DBHandler, Depends(get_db_handler)],
):
    svc = _service_config_container_svc(handler)
    try:
        ok = await svc.delete(template_id)
    except ValueError as exc:
        raise _http_from_value_error(exc) from None
    if not ok:
        raise HTTPException(status_code=404, detail="container template not found")
    return ResponseModel(
        code=200, message="success", data={"deleted": True, "template_id": template_id}
    )
