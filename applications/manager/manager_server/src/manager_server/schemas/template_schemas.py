"""模板 API 请求/响应模型。

涵盖 model_template、extension_config_template、skill_prebuilt_template、
permissions_template、execution_guard_template、service_config_template、agent_template。
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlparse, urlsplit

from croniter import croniter
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from manager_server.schemas.safe_text import SafeTextMixin
from manager_server.schemas.common_schemas import INT32_MAX

from manager_server.infrastructure.template_ref import (
    normalize_template_ref,
    normalize_template_ref_optional,
)

ModelTypeLiteral = Literal["default", "video", "audio", "vision", "image_gen"]
ExtensionComponentLiteral = Literal["gateway", "agent_server"]
ExtensionHookTypeLiteral = Literal["pre_request", "post_request", "error", "schedule"]
# k8s per-container restartPolicy：仅 init 容器支持（普通容器跟随 pod 级）；
# 容器模板下拉三选，默认 Always（spire-helper 类常驻 init sidecar 唯一合理值）
ContainerRestartPolicyLiteral = Literal["Always", "OnFailure", "Never"]
TemplateIdPath = Annotated[str, Field(min_length=1, max_length=100)]
TemplateRefField = Annotated[dict[str, list[str]], BeforeValidator(normalize_template_ref)]
OptionalTemplateRefField = Annotated[
    dict[str, list[str]] | None,
    BeforeValidator(normalize_template_ref_optional),
]

# croniter：5 段标准；6 段末尾为秒；7 段为 分 时 日 月 周 秒 年
_CRON_FIELD_COUNTS = frozenset({5, 6, 7})


def is_valid_hook_schedule(value: str) -> bool:
    """用 croniter 校验 hook_config.schedule（含字段取值范围）。"""
    text = value.strip()
    if not text:
        return False
    if len(text.split()) not in _CRON_FIELD_COUNTS:
        return False
    return croniter.is_valid(text)


def normalize_hook_schedule(schedule: str | None, *, required: bool) -> str | None:
    """规范化 schedule；required 时不可为空，有值时须为合法 cron。"""
    text = (schedule or "").strip()
    if not text:
        if required:
            raise ValueError("hook_config.schedule is required when hook_type=schedule")
        return None
    if not is_valid_hook_schedule(text):
        raise ValueError(
            "hook_config.schedule must be a valid cron expression "
            "(5/6/7 fields via croniter, e.g. '0 */5 * * *' or '0 0 */5 * * *')"
        )
    return text


def _validate_http_url(value: str) -> str:
    """校验为合法 http(s) URL（须含主机）。"""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("must be a valid http(s) URL")
    return value


def _validate_a2a_card_path(value: str) -> str:
    """Card 地址只能是同源绝对路径，禁止换源和目录回退。"""
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        raise ValueError("must be an absolute same-origin path starting with a single '/'")
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("must not contain a scheme, host, query, or fragment")
    decoded_path = unquote(parsed.path)
    if decoded_path.startswith("//") or "\\" in decoded_path:
        raise ValueError("must remain a same-origin path after URL decoding")
    decoded_segments = decoded_path.split("/")
    if ".." in decoded_segments:
        raise ValueError("must not contain parent-directory segments")
    return value


ApiBaseUrl = Annotated[
    str,
    Field(min_length=1, max_length=512),
    AfterValidator(_validate_http_url),
]
A2ASourceUrl = Annotated[
    str,
    Field(min_length=1, max_length=2048),
    AfterValidator(_validate_http_url),
]
A2ACardPath = Annotated[
    str,
    Field(min_length=1, max_length=512),
    AfterValidator(_validate_a2a_card_path),
]

_SKILL_SOURCE_URL_MAX_LEN = 2048

def _optional_skill_source_url(value: Any) -> str | None:
    """空字符串视为未填；有值则按 http(s) URL 校验。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > _SKILL_SOURCE_URL_MAX_LEN:
        raise ValueError("package_url must be at most 2048 characters")
    return _validate_http_url(text)


OptionalSkillSourceUrl = Annotated[
    str | None,
    BeforeValidator(_optional_skill_source_url),
]

# HTTP header 名（RFC 9110 token）。请求头落在 model_template.data.headers。
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_MAX_MODEL_HEADERS = 50
_MAX_HEADER_NAME_LEN = 256
_MAX_HEADER_VALUE_LEN = 8192


def normalize_model_template_data(value: Any) -> dict[str, Any] | None:
    """校验并规范化 ``data.headers``；无该键时原样返回。"""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("data must be an object")
    if "headers" not in value:
        return value

    headers = value.get("headers")
    data = dict(value)
    if headers is None:
        data.pop("headers", None)
        return data or None
    if not isinstance(headers, dict) or isinstance(headers, list):
        raise ValueError("data.headers must be an object")
    if len(headers) > _MAX_MODEL_HEADERS:
        raise ValueError(f"data.headers supports at most {_MAX_MODEL_HEADERS} entries")

    normalized: dict[str, str] = {}
    seen_names: set[str] = set()
    for raw_name, raw_value in headers.items():
        name = str(raw_name).strip()
        if (
            not name
            or len(name) > _MAX_HEADER_NAME_LEN
            or _HEADER_NAME_RE.fullmatch(name) is None
        ):
            raise ValueError(f"invalid header name: {raw_name!r}")
        folded = name.lower()
        if folded in seen_names:
            raise ValueError(f"duplicate header name: {name}")
        seen_names.add(folded)
        if not isinstance(raw_value, str):
            raise ValueError(f"header {name} value must be a string")
        if (
            "\r" in raw_value
            or "\n" in raw_value
            or len(raw_value) > _MAX_HEADER_VALUE_LEN
        ):
            raise ValueError(f"invalid header value for {name}")
        normalized[name] = raw_value

    if normalized:
        data["headers"] = normalized
    else:
        data.pop("headers", None)
    return data or None



PRIVATE_AGENT_TEMPLATE_KEYS = ("keycloak_client", "managed_agent_clients")
AGENT_TEMPLATE_OPERATION_KEY = "_jiuwen_template_operation"

# 可勾选斜杠命令清单。与 manager_web 前端清单 src/utils/agentSlashCommands.ts
# 保持一致。键为命令名，值为可勾选参数名；compact/plan 无参数，mcp 可勾选 list/show。
AGENT_SLASH_COMMAND_CATALOG: dict[str, tuple[str, ...]] = {
    "compact": (),
    "mcp": ("list", "show"),
    "plan": (),
}


def _validate_agent_slash_commands(value: Any) -> None:
    """保存时校验 data.slash_commands；缺失或空对象按全未勾选。"""
    if not isinstance(value, dict):
        raise ValueError("data.slash_commands must be an object")
    for command, args in value.items():
        if command not in AGENT_SLASH_COMMAND_CATALOG:
            raise ValueError(f"data.slash_commands.{command} is not a selectable slash command")
        if not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
            raise ValueError(f"data.slash_commands.{command} must be a list of argument names")
        if "list_tools" in args:
            raise ValueError("data.slash_commands must not include list_tools")
        allowed = AGENT_SLASH_COMMAND_CATALOG[command]
        if any(arg not in allowed for arg in args):
            raise ValueError(f"data.slash_commands.{command} contains unselectable arguments")
        if allowed and not args:
            raise ValueError(f"data.slash_commands.{command} must select at least one argument")


def validate_agent_template_data(data: dict[str, Any] | None) -> dict[str, Any] | None:
    for key in (*PRIVATE_AGENT_TEMPLATE_KEYS, AGENT_TEMPLATE_OPERATION_KEY):
        if data is not None and key in data:
            raise ValueError(f"data.{key} is managed by the server")
    if data is not None and "custom_config" in data:
        config = data["custom_config"]
        if not isinstance(config, list) or any(not isinstance(item, dict) for item in config):
            raise ValueError("data.custom_config must be an array of JSON objects")
    if data is not None and "slash_commands" in data:
        _validate_agent_slash_commands(data["slash_commands"])
    return data


AgentTemplateData = Annotated[dict[str, Any] | None, AfterValidator(validate_agent_template_data)]


class AgentTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    template_ref: TemplateRefField = Field(default_factory=dict)
    enabled: bool = True
    data: AgentTemplateData = None


class AgentTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    template_ref: OptionalTemplateRefField = None
    enabled: bool | None = None
    data: AgentTemplateData = None


class AgentTemplateListQuery(BaseModel):
    """Agent 模板列表查询参数。"""

    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        max_length=256,
        description="按 template_id、template_name、description 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、template_id、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class ModelTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    model_type: list[ModelTypeLiteral] = Field(default_factory=list)
    api_base: ApiBaseUrl
    api_key: str = Field(..., min_length=1)
    model_id: str = Field(..., min_length=1, max_length=128)
    model_provider: str = Field(..., min_length=1, max_length=64)
    parameters: dict[str, Any] | None = None
    timeout: int = Field(default=360, ge=1, le=INT32_MAX)
    verify_ssl: bool = False
    enabled: bool = True
    data: dict[str, Any] | None = None

    @field_validator("data")
    @classmethod
    def _normalize_data_headers(cls, value: Any) -> dict[str, Any] | None:
        return normalize_model_template_data(value)


class ModelTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    model_type: list[ModelTypeLiteral] | None = None
    api_base: ApiBaseUrl | None = None
    api_key: str | None = Field(default=None, min_length=1)
    model_id: str | None = Field(default=None, min_length=1, max_length=128)
    model_provider: str | None = Field(default=None, min_length=1, max_length=64)
    parameters: dict[str, Any] | None = None
    timeout: int | None = Field(default=None, ge=1, le=INT32_MAX)
    verify_ssl: bool | None = None
    enabled: bool | None = None
    data: dict[str, Any] | None = None

    @field_validator("data")
    @classmethod
    def _normalize_data_headers(cls, value: Any) -> dict[str, Any] | None:
        return normalize_model_template_data(value)


class ModelTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    model_type: list[str]
    api_base: str
    api_key: str
    model_id: str
    model_provider: str
    parameters: dict[str, Any] | None
    timeout: int
    retry_count: int
    verify_ssl: bool
    enabled: bool
    memory_references: list[dict[str, str]] = Field(default_factory=list)
    reference_count: int = 0
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class ModelTemplateConnectionTestBody(SafeTextMixin):
    """未落库草稿的连通性探测请求（弹窗内「测试连接」）。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    api_base: ApiBaseUrl
    api_key: str = Field(..., min_length=1)
    model_id: str = Field(..., min_length=1, max_length=128)
    model_provider: str = Field(..., min_length=1, max_length=64)
    timeout: int = Field(default=15, ge=1, le=INT32_MAX)
    verify_ssl: bool = False
    data: dict[str, Any] | None = None

    @field_validator("data")
    @classmethod
    def _normalize_data_headers(cls, value: Any) -> dict[str, Any] | None:
        return normalize_model_template_data(value)


class ModelTemplateConnectionTestOut(BaseModel):
    ok: bool
    latency_ms: int
    status_code: int | None = None
    checked_url: str
    model_id_found: bool | None = None
    detail: str | None = None
    # 失败分类码：timeout / network / auth / balance / rate_limit /
    # not_found / model_not_found / empty_response / target_blocked /
    # redirect / server / http_error / unknown；成功时为 None。
    error_code: str | None = None


class ModelTemplateListQuery(BaseModel):
    """模型模板列表查询参数。"""

    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    model_type: ModelTypeLiteral | None = Field(
        default=None,
        description="按模型类型筛选，如 default / video / audio / vision / image_gen",
    )
    model_provider: str | None = Field(
        default=None,
        max_length=64,
        description="按 provider 筛选，大小写不敏感",
    )
    search: str | None = Field(
        default=None,
        max_length=256,
        description=(
            "按 template_id、template_name、description、provider、"
            "模型 ID、模型类型、API base 模糊搜索"
        ),
    )
    sort_by: str | None = Field(
        default=None,
        description=(
            "排序字段：template_name、description、model_provider、model_id、"
            "model_type、api_base、updated_at"
        ),
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class EmbeddingTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    api_base: ApiBaseUrl
    api_key: str = Field(..., min_length=1)
    model_id: str = Field(..., min_length=1, max_length=128)
    model_provider: str = Field(..., min_length=1, max_length=64)
    parameters: dict[str, Any] | None = None
    client_config: dict[str, Any] | None = Field(
        default_factory=lambda: {
            "timeout": 60,
            "retry_count": 3,
            "verify_ssl": True,
        }
    )
    enabled: bool = True
    data: dict[str, Any] | None = None


class EmbeddingTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    api_base: ApiBaseUrl | None = None
    api_key: str | None = Field(default=None, min_length=1)
    model_id: str | None = Field(default=None, min_length=1, max_length=128)
    model_provider: str | None = Field(default=None, min_length=1, max_length=64)
    parameters: dict[str, Any] | None = None
    client_config: dict[str, Any] | None = None
    enabled: bool | None = None
    data: dict[str, Any] | None = None


class EmbeddingTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    api_base: str
    api_key: str
    model_id: str
    model_provider: str
    parameters: dict[str, Any] | None
    client_config: dict[str, Any] | None
    enabled: bool
    memory_references: list[dict[str, str]] = Field(default_factory=list)
    reference_count: int = 0
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class EmbeddingTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    model_provider: str | None = Field(default=None, max_length=64)
    search: str | None = Field(default=None, max_length=256)
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、model_provider、model_id、api_base、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class HookConfig(BaseModel):
    """扩展模板 hook_config 结构（与设计文档一致）。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    handler: str = Field(..., min_length=1, description="钩子实现路径或模块标识")
    params: dict[str, Any] | None = Field(default=None, description="传入钩子函数的静态参数")
    schedule: str | None = Field(
        default=None,
        description="仅 hook_type=schedule 时必填；cron 表达式（5/6/7 段）",
    )
    data: dict[str, Any] | None = Field(default=None, description="单条钩子扩展配置")


class ExtensionConfigTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    component: ExtensionComponentLiteral
    hook_type: ExtensionHookTypeLiteral
    hook_config: HookConfig
    custom_config: dict[str, Any] | None = None
    enabled: bool = True
    data: dict[str, Any] | None = None


class ExtensionConfigTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    component: ExtensionComponentLiteral | None = None
    hook_type: ExtensionHookTypeLiteral | None = None
    hook_config: HookConfig | None = None
    custom_config: dict[str, Any] | None = None
    enabled: bool | None = None
    data: dict[str, Any] | None = None


class ExtensionConfigTemplateListQuery(BaseModel):
    """扩展配置模板列表查询参数。"""

    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    component: ExtensionComponentLiteral | None = Field(
        default=None,
        description="目标组件：gateway / agent_server",
    )
    hook_type: ExtensionHookTypeLiteral | None = Field(
        default=None,
        description="钩子类型：pre_request / post_request / error / schedule",
    )
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description、component、hook_type 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、component、hook_type、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class ExtensionConfigTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    component: str
    hook_type: str
    hook_config: HookConfig
    custom_config: dict[str, Any] | None
    enabled: bool
    reference_count: int = 0
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class SkillPrebuiltTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    skill_id: str = Field(..., min_length=1, max_length=512)
    package_url: OptionalSkillSourceUrl = None
    source_id: str | None = Field(default=None, max_length=64)
    version_id: str | None = Field(default=None, max_length=128)
    enabled: bool = True
    data: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _require_install_path(self) -> SkillPrebuiltTemplateCreateBody:
        package_url = (self.package_url or "").strip()
        source_id = (self.source_id or "").strip()
        version_id = (self.version_id or "").strip()
        if source_id and version_id:
            return self
        if source_id or version_id:
            raise ValueError(
                "invalid_template: provider path requires source_id and version_id"
            )
        if package_url:
            return self
        raise ValueError(
            "invalid_template: cannot infer install path from fields"
        )


class SkillPrebuiltTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    skill_id: str | None = Field(default=None, min_length=1, max_length=512)
    package_url: OptionalSkillSourceUrl = None
    source_id: str | None = Field(default=None, max_length=64)
    version_id: str | None = Field(default=None, max_length=128)
    enabled: bool | None = None
    data: dict[str, Any] | None = None


class SkillPrebuiltTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    skill_id: str | None = Field(default=None, max_length=512)
    package_url: str | None = Field(default=None, max_length=2048)
    source_id: str | None = Field(default=None, max_length=64)
    search: str | None = Field(
        default=None,
        description=(
            "按 template_id、template_name、description、package_url、"
            "skill_id、source_id、version_id 模糊搜索"
        ),
    )
    sort_by: str | None = Field(
        default=None,
        description=(
            "排序字段：template_name、description、package_url、skill_id、"
            "source_id、version_id、updated_at"
        ),
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class SkillPrebuiltTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    skill_id: str
    package_url: str | None = None
    source_id: str | None = None
    version_id: str | None = None
    enabled: bool
    reference_count: int = 0
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


A2AAccessPolicyMode = Literal["allowlist", "denylist"]


class A2AOutboundTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    discovery_id: str = Field(..., min_length=1, max_length=128)
    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    credential: str | None = Field(default=None, max_length=4096)
    connect_timeout_seconds: float = Field(default=10.0, gt=0)
    sync_wait_seconds: float = Field(default=120.0, gt=0)
    enabled: bool = True
    data: dict[str, Any] | None = None


class A2AOutboundDiscoveryBody(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: A2ASourceUrl
    card_path: A2ACardPath | None = None


class A2ADiscoverySettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_http: bool
    allow_private_network: bool
    allow_public_http: bool


class A2AConfirmRevisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accept: bool


class A2AOutboundTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    credential: str | None = Field(default=None, max_length=4096)
    clear_credential: bool = False
    connect_timeout_seconds: float | None = Field(default=None, gt=0)
    sync_wait_seconds: float | None = Field(default=None, gt=0)
    enabled: bool | None = None
    data: dict[str, Any] | None = None

    @model_validator(mode="after")
    def validate_credential_operation(self):
        if self.clear_credential and (self.credential or "").strip():
            raise ValueError("credential and clear_credential cannot be used together")
        return self


class A2AOutboundTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(default=None, max_length=256)
    sort_by: str | None = None
    sort_order: str | None = None


class A2AOutboundTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    source_url: str
    card_path: str
    agent_card: dict[str, Any]
    card_fingerprint: str
    card_revision: int
    selected_interface: dict[str, Any]
    credential_configured: bool
    connect_timeout_seconds: float
    sync_wait_seconds: float
    enabled: bool
    reference_count: int = 0
    pending_revision: dict[str, Any] | None
    last_checked_at: str | None
    last_error_code: str | None
    last_error_summary: str | None
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class A2AOutboundTemplateEditOut(A2AOutboundTemplateOut):
    credential: str | None


class A2AAccessPolicyTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    policy_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    mode: A2AAccessPolicyMode
    member_template_ids: list[TemplateIdPath] = Field(default_factory=list)
    enabled: bool = True
    data: dict[str, Any] | None = None

    @field_validator("member_template_ids")
    @classmethod
    def deduplicate_members(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class A2AAccessPolicyTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    policy_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    mode: A2AAccessPolicyMode | None = None
    member_template_ids: list[TemplateIdPath] | None = None
    enabled: bool | None = None
    data: dict[str, Any] | None = None

    @field_validator("member_template_ids")
    @classmethod
    def deduplicate_members(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else list(dict.fromkeys(value))


class A2AAccessPolicyTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    mode: A2AAccessPolicyMode | None = None
    search: str | None = Field(default=None, max_length=256)
    sort_by: str | None = None
    sort_order: str | None = None


class A2AAccessPolicyTemplateOut(BaseModel):
    id: int
    policy_id: str
    policy_name: str
    description: str | None
    mode: A2AAccessPolicyMode
    member_template_ids: list[str]
    enabled: bool
    revision: int
    reference_count: int = 0
    data: dict[str, Any] | None = None
    created_at: str | None
    updated_at: str | None


class PermissionsTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    body: dict[str, Any] = Field(
        ...,
        description=("完整 permissions 段，结构与 config.yaml::permissions 一致"),
    )
    data: dict[str, Any] | None = None


class PermissionsTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    body: dict[str, Any] | None = None
    data: dict[str, Any] | None = None


class PermissionsTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class PermissionsTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    enabled: bool
    reference_count: int = 0
    body: dict[str, Any]
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class ExecutionGuardTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    body: dict[str, Any] = Field(
        ...,
        description="完整 execution_guard 段，含模型异常检测与循环断路器",
    )
    data: dict[str, Any] | None = None


class ExecutionGuardTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    body: dict[str, Any] | None = None
    data: dict[str, Any] | None = None


class ExecutionGuardTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class ExecutionGuardTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    enabled: bool
    reference_count: int = 0
    body: dict[str, Any]
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class AdvancedConfigTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    progressive_tool_enabled: bool = True
    progressive_tool_optimize: bool = False
    a4p_enabled: bool = False
    enable_kv_cache_affinity: bool = False
    data: dict[str, Any] | None = None


class AdvancedConfigTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    progressive_tool_enabled: bool | None = None
    progressive_tool_optimize: bool | None = None
    a4p_enabled: bool | None = None
    enable_kv_cache_affinity: bool | None = None
    data: dict[str, Any] | None = None


class AdvancedConfigTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class AdvancedConfigTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    enabled: bool
    reference_count: int = 0
    progressive_tool_enabled: bool
    progressive_tool_optimize: bool
    a4p_enabled: bool
    enable_kv_cache_affinity: bool
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class A2uiTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    a2ui_enabled: bool = False
    protocol_version: str = Field(default="0.8", min_length=1, max_length=16)
    stream_validation_enabled: bool = True
    dev_smoke_tools_enabled: bool = False
    data: dict[str, Any] | None = None


class A2uiTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    a2ui_enabled: bool | None = None
    protocol_version: str | None = Field(default=None, min_length=1, max_length=16)
    stream_validation_enabled: bool | None = None
    dev_smoke_tools_enabled: bool | None = None
    data: dict[str, Any] | None = None


class A2uiTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class A2uiTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    enabled: bool
    reference_count: int = 0
    a2ui_enabled: bool
    protocol_version: str
    stream_validation_enabled: bool
    dev_smoke_tools_enabled: bool
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class RecommendationTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    topic_enabled: bool = False
    prompt_enabled: bool = True
    model: str = Field(default="", max_length=128)
    data: dict[str, Any] | None = None


class RecommendationTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    topic_enabled: bool | None = None
    prompt_enabled: bool | None = None
    model: str | None = Field(default=None, max_length=128)
    data: dict[str, Any] | None = None


class RecommendationTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class RecommendationTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    enabled: bool
    reference_count: int = 0
    topic_enabled: bool
    prompt_enabled: bool
    model: str
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class ReactTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool = True
    body: dict[str, Any] = Field(
        ...,
        description=("完整 react 段，结构与 config.yaml::react 一致（不含模型三键）"),
    )


class ReactTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    body: dict[str, Any] | None = None


class ReactTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class ReactTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    enabled: bool
    reference_count: int = 0
    body: dict[str, Any]
    data: dict[str, Any] | None = None
    created_at: str | None
    updated_at: str | None

_VALID_MCP_TRANSPORTS = frozenset(
    {
        "stdio",
        "sse",
        "http",
        "streamable-http",
        "streamable_http",
    }
)


def validate_mcp_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """校验 MCP 模板内的 ``mcp_entry``（对齐 servers[] 结构，但不保留条目级 enabled）。

    企业模板开关只认模板行 ``enabled``；``mcp_entry.enabled`` 若传入则丢弃，避免双开关。
    """
    if not isinstance(entry, dict):
        raise ValueError("mcp_entry must be a JSON object")
    normalized = dict(entry)
    normalized.pop("enabled", None)
    name = str(normalized.get("name", "")).strip()
    if not name:
        raise ValueError("mcp_entry.name is required")
    transport = str(normalized.get("transport", "")).strip().lower()
    if transport not in _VALID_MCP_TRANSPORTS:
        raise ValueError(
            "mcp_entry.transport must be one of: " + ", ".join(sorted(_VALID_MCP_TRANSPORTS))
        )
    if transport == "stdio":
        command = str(normalized.get("command", "")).strip()
        if not command:
            raise ValueError("mcp_entry.command is required for stdio transport")
    else:
        url = str(normalized.get("url", "")).strip()
        if not url:
            raise ValueError("mcp_entry.url is required for remote MCP transport")
    normalized["name"] = name
    normalized["transport"] = transport
    return normalized


class McpTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    mcp_entry: dict[str, Any]
    enabled: bool = True
    data: dict[str, Any] | None = None

    @field_validator("mcp_entry")
    @classmethod
    def _validate_mcp_entry(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_mcp_entry(value)


class McpTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    mcp_entry: dict[str, Any] | None = None
    enabled: bool | None = None
    data: dict[str, Any] | None = None

    @field_validator("mcp_entry")
    @classmethod
    def _validate_mcp_entry(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return validate_mcp_entry(value)


class McpTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description、mcp_entry.name 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class McpTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    mcp_entry: dict[str, Any]
    enabled: bool
    reference_count: int = 0
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None



SOURCE_CONFIG_KINDS = frozenset({"skill", "connector", "plugin"})


def validate_source_kind(kind: str) -> str:
    value = str(kind or "").strip().lower()
    if value not in SOURCE_CONFIG_KINDS:
        raise ValueError(
            "kind must be one of: " + ", ".join(sorted(SOURCE_CONFIG_KINDS))
        )
    return value


def validate_source_entry(entry: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ValueError("source_entry must be a JSON object")
    normalized = dict(entry)
    source_id = str(normalized.get("source_id") or "").strip()
    provider_type = str(normalized.get("provider_type") or "").strip()
    if not source_id:
        raise ValueError("source_entry.source_id is required")
    if not provider_type:
        raise ValueError("source_entry.provider_type is required")
    normalized["source_id"] = source_id
    normalized["provider_type"] = provider_type
    if "enabled" in normalized:
        normalized["enabled"] = bool(normalized.get("enabled"))
    if "priority" in normalized and normalized["priority"] is not None:
        try:
            normalized["priority"] = int(normalized["priority"])
        except (TypeError, ValueError) as exc:
            raise ValueError("source_entry.priority must be an integer") from exc
    if "capabilities" in normalized and normalized["capabilities"] is not None:
        caps = normalized["capabilities"]
        if not isinstance(caps, (list, tuple, set, frozenset)):
            raise ValueError("source_entry.capabilities must be an array")
        normalized["capabilities"] = [
            str(item).strip() for item in caps if str(item).strip()
        ]
    if "options" in normalized and normalized["options"] is not None:
        if not isinstance(normalized["options"], dict):
            raise ValueError("source_entry.options must be an object")
    if "download_policy" in normalized and normalized["download_policy"] is not None:
        if not isinstance(normalized["download_policy"], dict):
            raise ValueError("source_entry.download_policy must be an object")
        policy = dict(normalized["download_policy"])
        hosts = policy.get("allowed_hosts")
        if hosts is None:
            raise ValueError("source_entry.download_policy.allowed_hosts is required")
        if not isinstance(hosts, list):
            raise ValueError(
                "source_entry.download_policy.allowed_hosts must be an array"
            )
        cleaned_hosts = [str(item).strip() for item in hosts if str(item).strip()]
        if not cleaned_hosts:
            raise ValueError(
                "source_entry.download_policy.allowed_hosts must not be empty"
            )
        policy["allowed_hosts"] = cleaned_hosts
        normalized["download_policy"] = policy
    else:
        raise ValueError(
            "source_entry.download_policy.allowed_hosts is required"
        )
    if "verify_ssl" in normalized and normalized["verify_ssl"] is not None:
        if not isinstance(normalized["verify_ssl"], bool):
            raise ValueError("source_entry.verify_ssl must be a boolean")
    if "allow_insecure_http" in normalized and normalized["allow_insecure_http"] is not None:
        if not isinstance(normalized["allow_insecure_http"], bool):
            raise ValueError("source_entry.allow_insecure_http must be a boolean")
    for key in ("endpoint_ref", "auth_ref"):
        if key in normalized and normalized[key] is not None:
            normalized[key] = str(normalized[key]).strip() or None
    return normalized


class SourceConfigTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    kind: str = Field(..., min_length=1, max_length=32)
    source_entry: dict[str, Any]
    enabled: bool = True
    data: dict[str, Any] | None = None

    @field_validator("kind")
    @classmethod
    def _validate_kind(cls, value: str) -> str:
        return validate_source_kind(value)

    @field_validator("source_entry")
    @classmethod
    def _validate_source_entry(cls, value: dict[str, Any]) -> dict[str, Any]:
        return validate_source_entry(value)


class SourceConfigTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    kind: str | None = Field(default=None, min_length=1, max_length=32)
    source_entry: dict[str, Any] | None = None
    enabled: bool | None = None
    data: dict[str, Any] | None = None

    @field_validator("kind")
    @classmethod
    def _validate_kind(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_source_kind(value)

    @field_validator("source_entry")
    @classmethod
    def _validate_source_entry(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if value is None:
            return None
        return validate_source_entry(value)


class SourceConfigTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    kind: str | None = Field(
        default=None,
        description="按 kind 过滤：skill / connector / plugin",
    )
    search: str | None = Field(
        default=None,
        description="按 template_id、名称、描述、kind、source_id、provider_type 模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、kind、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")

    @field_validator("kind")
    @classmethod
    def _validate_kind(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = str(value).strip()
        if not stripped:
            return None
        return validate_source_kind(stripped)


class SourceConfigTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    kind: str
    source_entry: dict[str, Any]
    enabled: bool
    reference_count: int = 0
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


# 与库表类型上限一致：integer → 有符号 32 位
_SERVICE_INT_MAX = INT32_MAX


# --- service_config_container（容器模板）---


class ServiceConfigContainerCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    container_id: str = Field(..., min_length=1, max_length=100)
    name: str = Field(default="agent", max_length=128)
    image: str = Field(..., min_length=1, max_length=512)
    image_pull_policy: str = Field(default="IfNotPresent", max_length=64)
    ports: list[dict[str, Any]] | None = None
    env: list[dict[str, Any]] | None = None
    env_from: list[dict[str, Any]] | None = None
    resources: dict[str, Any] | None = None
    volume_mounts: list[dict[str, Any]] | None = None
    security_context: dict[str, Any] | None = None
    command: list[str] | None = None
    args: list[str] | None = None
    readiness_probe: dict[str, Any] | None = None
    restart_policy: ContainerRestartPolicyLiteral | None = "Always"
    enabled: bool = True
    data: dict[str, Any] | None = None


class ServiceConfigContainerUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    container_id: str | None = Field(default=None, min_length=1, max_length=100)
    name: str | None = Field(default=None, max_length=128)
    image: str | None = Field(default=None, min_length=1, max_length=512)
    image_pull_policy: str | None = Field(default=None, max_length=64)
    ports: list[dict[str, Any]] | None = None
    env: list[dict[str, Any]] | None = None
    env_from: list[dict[str, Any]] | None = None
    resources: dict[str, Any] | None = None
    volume_mounts: list[dict[str, Any]] | None = None
    security_context: dict[str, Any] | None = None
    command: list[str] | None = None
    args: list[str] | None = None
    readiness_probe: dict[str, Any] | None = None
    restart_policy: ContainerRestartPolicyLiteral | None = None
    enabled: bool | None = None
    data: dict[str, Any] | None = None


class ServiceConfigContainerListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(default=None, max_length=256)
    sort_by: str | None = Field(
        default=None,
        description="排序字段：container_id、updated_at（template_name 为内存回退）",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class ServiceConfigContainerOut(BaseModel):
    id: int
    # API 主键与 container_id 同值（表结构无独立 template_id 列）
    template_id: str
    template_name: str = ""
    description: str | None = None
    container_id: str
    name: str
    image: str
    image_pull_policy: str
    ports: list[dict[str, Any]] | None
    env: list[dict[str, Any]] | None
    env_from: list[dict[str, Any]] | None
    resources: dict[str, Any] | None
    volume_mounts: list[dict[str, Any]] | None
    security_context: dict[str, Any] | None
    command: list[str] | None
    args: list[str] | None
    readiness_probe: dict[str, Any] | None
    # 仅 init 形态装配时生效（k8s 普通容器无 per-container restartPolicy）
    restart_policy: ContainerRestartPolicyLiteral | None = None
    # 引用统计：被多少个运行时模板绑定（main + sidecar，去重）
    reference_count: int = 0
    enabled: bool
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


class ServiceConfigTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    namespace: str = Field(default="default", max_length=128)
    node_name: str | None = Field(default=None, max_length=128)
    fs_group: int | None = Field(default=None, ge=0, le=_SERVICE_INT_MAX)
    pod_name: str = Field(default="agentserver", max_length=128)
    sse_path: str = Field(default="/sse", max_length=128)
    kubeconfig: str | None = Field(default=None, max_length=512)
    ready_timeout: int = Field(default=300, ge=1, le=_SERVICE_INT_MAX)
    ready_poll_interval: int = Field(default=2, ge=1, le=_SERVICE_INT_MAX)
    main_container_id: str | None = Field(default=None, max_length=100)
    sidecar_container_ids: list[str] | None = None
    # init 形态 sidecar 标记（sidecar_container_ids 的有序子集；列表序 =
    # k8s initContainers 启动顺序，多个 init sidecar 时即"优先创建"顺序）
    init_sidecar_container_ids: list[str] | None = None
    volumes: list[dict[str, Any]] | None = None
    pod_labels: dict[str, str] | None = None
    min_idle_pods: int = Field(default=0, ge=0, le=_SERVICE_INT_MAX)
    pod_concurrency: int = Field(default=2, ge=1, le=_SERVICE_INT_MAX)
    pod_ttl: int = Field(default=300, ge=1, le=_SERVICE_INT_MAX)
    message_timeout: int = Field(default=600, ge=1, le=_SERVICE_INT_MAX)
    scope_concurrency: int = Field(default=3, ge=1, le=_SERVICE_INT_MAX)
    session_ttl: int = Field(default=60, ge=1, le=_SERVICE_INT_MAX)
    periodic_refresh_enabled: bool = False
    periodic_refresh_times: list[str] | None = None
    periodic_refresh_timezone: str = Field(
        default="Asia/Shanghai", max_length=64)
    enabled: bool = True
    data: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _normalize_pod_labels(self) -> ServiceConfigTemplateCreateBody:
        from openjiuwen_runtime.foundation.config_contract.template_spec import (
            normalize_pod_labels_fields,
        )

        kwargs: dict[str, Any] = {"pod_labels": self.pod_labels}
        normalize_pod_labels_fields("", kwargs)
        self.pod_labels = kwargs["pod_labels"]
        return self

    @model_validator(mode="after")
    def _normalize_periodic_refresh(self) -> ServiceConfigTemplateCreateBody:
        from openjiuwen_runtime.foundation.config_contract.template_spec import (
            normalize_periodic_refresh_fields,
        )

        kwargs: dict[str, Any] = {
            "periodic_refresh_enabled": self.periodic_refresh_enabled,
            "periodic_refresh_times": list(self.periodic_refresh_times or []),
            "periodic_refresh_timezone": self.periodic_refresh_timezone,
        }
        normalize_periodic_refresh_fields("", kwargs)
        self.periodic_refresh_enabled = kwargs["periodic_refresh_enabled"]
        self.periodic_refresh_times = kwargs["periodic_refresh_times"]
        self.periodic_refresh_timezone = kwargs["periodic_refresh_timezone"]
        return self


class ServiceConfigTemplateImportBody(BaseModel):
    templates: list[ServiceConfigTemplateCreateBody] = Field(min_length=1)


class ServiceConfigTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    namespace: str | None = Field(default=None, max_length=128)
    node_name: str | None = Field(default=None, max_length=128)
    fs_group: int | None = Field(default=None, ge=0, le=_SERVICE_INT_MAX)
    pod_name: str | None = Field(default=None, max_length=128)
    sse_path: str | None = Field(default=None, max_length=128)
    kubeconfig: str | None = Field(default=None, max_length=512)
    ready_timeout: int | None = Field(default=None, ge=1, le=_SERVICE_INT_MAX)
    ready_poll_interval: int | None = Field(default=None, ge=1, le=_SERVICE_INT_MAX)
    main_container_id: str | None = Field(default=None, max_length=100)
    sidecar_container_ids: list[str] | None = None
    init_sidecar_container_ids: list[str] | None = None
    volumes: list[dict[str, Any]] | None = None
    pod_labels: dict[str, str] | None = None
    min_idle_pods: int | None = Field(default=None, ge=0, le=_SERVICE_INT_MAX)
    pod_concurrency: int | None = Field(default=None, ge=1, le=_SERVICE_INT_MAX)
    pod_ttl: int | None = Field(default=None, ge=1, le=_SERVICE_INT_MAX)
    message_timeout: int | None = Field(default=None, ge=1, le=_SERVICE_INT_MAX)
    scope_concurrency: int | None = Field(default=None, ge=1, le=_SERVICE_INT_MAX)
    session_ttl: int | None = Field(default=None, ge=1, le=_SERVICE_INT_MAX)
    periodic_refresh_enabled: bool | None = None
    periodic_refresh_times: list[str] | None = None
    periodic_refresh_timezone: str | None = Field(default=None, max_length=64)
    enabled: bool | None = None
    data: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _normalize_pod_labels_partial(
        self,
    ) -> ServiceConfigTemplateUpdateBody:
        if "pod_labels" not in self.model_fields_set:
            return self
        from openjiuwen_runtime.foundation.config_contract.template_spec import (
            normalize_pod_labels_fields,
        )

        kwargs: dict[str, Any] = {"pod_labels": self.pod_labels}
        normalize_pod_labels_fields("", kwargs)
        self.pod_labels = kwargs["pod_labels"]
        return self

    @model_validator(mode="after")
    def _normalize_periodic_refresh_partial(
        self,
    ) -> ServiceConfigTemplateUpdateBody:
        """部分更新：只规范化本次给出的字段形态；启用+时刻完备性由合并行预检兜底。"""
        from openjiuwen_runtime.foundation.config_contract.template_spec import (
            normalize_periodic_refresh_fields,
        )

        fields_set = self.model_fields_set
        if not ({
            "periodic_refresh_enabled",
            "periodic_refresh_times",
            "periodic_refresh_timezone",
        } & fields_set):
            return self
        # 用 enabled=false 跑规范化，避免「只改 timezone」被空 times 误杀；
        # enabled=true 且缺时刻由 service 层 merged_row 预检拒绝。
        kwargs: dict[str, Any] = {"periodic_refresh_enabled": False}
        if "periodic_refresh_times" in fields_set:
            kwargs["periodic_refresh_times"] = list(
                self.periodic_refresh_times or [])
        if "periodic_refresh_timezone" in fields_set:
            kwargs["periodic_refresh_timezone"] = (
                self.periodic_refresh_timezone or "Asia/Shanghai")
        normalize_periodic_refresh_fields("", kwargs)
        if "periodic_refresh_times" in fields_set:
            self.periodic_refresh_times = kwargs["periodic_refresh_times"]
        if "periodic_refresh_timezone" in fields_set:
            self.periodic_refresh_timezone = kwargs["periodic_refresh_timezone"]
        return self


class ServiceConfigTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    namespace: str | None = Field(default=None, max_length=128)
    search: str | None = Field(default=None, max_length=256)
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class ServiceConfigContainerBrief(BaseModel):
    """运行时模板绑定的容器模板摘要（不内联完整容器规格）。"""

    container_id: str
    template_id: str
    template_name: str
    image: str


class ServiceConfigTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    namespace: str
    node_name: str | None
    fs_group: int | None
    pod_name: str
    sse_path: str
    kubeconfig: str | None
    ready_timeout: int
    ready_poll_interval: int
    main_container_id: str | None
    sidecar_container_ids: list[str] | None
    init_sidecar_container_ids: list[str] | None = None
    volumes: list[dict[str, Any]] | None
    pod_labels: dict[str, str] | None = None
    main_image: str | None = None
    # 绑定关系投影：main 绑定在前，sidecar 随后；未解析到的引用不出现在列表
    bound_containers: list[ServiceConfigContainerBrief] | None = None
    min_idle_pods: int
    pod_concurrency: int
    pod_ttl: int
    message_timeout: int
    scope_concurrency: int
    session_ttl: int
    periodic_refresh_enabled: bool = False
    periodic_refresh_times: list[str] | None = None
    periodic_refresh_timezone: str = "Asia/Shanghai"
    enabled: bool
    # 引用统计：被多少条集群运行时资源绑定
    reference_count: int = 0
    data: dict[str, Any] | None
    created_at: str | None
    updated_at: str | None


ExpertPackageKind = Literal["agent_template", "agent_group"]


class ExpertPackageItem(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    kind: ExpertPackageKind
    asset_id: str = Field(..., min_length=1, max_length=128)
    version: str = Field(default="", max_length=64)


class SwarmflowConfig(BaseModel):
    """Swarmflow 企业策略（JSON 列）：键白名单 + 取值约束，创建/更新/出参共用。

    仅允许 bool/int 字段且 ``extra="forbid"``，任意未知键、字符串值与
    越界数值在入库前即被 422 拦截，不依赖自由文本安全校验。
    Agent 两项上限为必填域：缺键或显式 null（旧 schema ``model_dump`` 的
    存量落库形态）按 8/32 兜底；单工作流上限不得超过总量硬上限，该关系
    校验由服务层仅在实际修改这两项时执行（见 core/quota/team_swarmflow_policy.py），
    存量越界行原样回传（启用开关、无关字段编辑）不被历史数据卡死。
    """

    model_config = ConfigDict(extra="forbid")

    allowed: bool = True
    default_enabled: bool = False
    max_workflows: int = Field(default=16, ge=1, le=10_000)
    agents_per_run: int = Field(default=8, ge=1, le=10_000)
    max_agents_total: int = Field(default=32, ge=1, le=100_000)
    swarmflow_budget: int | None = Field(default=None, ge=1, le=INT32_MAX)

    @model_validator(mode="before")
    @classmethod
    def _treat_null_agent_caps_as_unset(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {
                key: value
                for key, value in data.items()
                if not (key in ("agents_per_run", "max_agents_total") and value is None)
            }
        return data


def _assign_normalized_packages(model: Any) -> None:
    from manager_server.core.template.expert_package_template import normalize_package_items

    if model.packages is None:
        return
    model.packages = [ExpertPackageItem(**item) for item in normalize_package_items(model.packages)]


class ExpertPackageTemplateCreateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str = Field(..., min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    packages: list[ExpertPackageItem] = Field(..., min_length=1)
    enabled: bool = True

    @model_validator(mode="after")
    def _normalize_packages(self) -> ExpertPackageTemplateCreateBody:
        _assign_normalized_packages(self)
        return self


class ExpertPackageTemplateUpdateBody(SafeTextMixin):
    model_config = ConfigDict(str_strip_whitespace=True)

    template_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    packages: list[ExpertPackageItem] | None = Field(default=None, min_length=1)
    enabled: bool | None = None
    expected_revision: int | None = Field(
        default=None,
        description="打开编辑时的 revision；与库中不一致时返回 409，防止静默覆盖",
    )

    @model_validator(mode="after")
    def _normalize_packages(self) -> ExpertPackageTemplateUpdateBody:
        _assign_normalized_packages(self)
        return self


class ExpertPackageTemplateListQuery(BaseModel):
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=200)
    enabled: bool | None = None
    search: str | None = Field(
        default=None,
        description="按 template_id、template_name、description 和 packages 里的 Hub 标识模糊搜索",
    )
    sort_by: str | None = Field(
        default=None,
        description="排序字段：template_name、description、updated_at",
    )
    sort_order: str | None = Field(default=None, description="排序方向：asc、desc")


class ExpertPackageTemplateOut(BaseModel):
    id: int
    template_id: str
    template_name: str
    description: str | None
    packages: list[ExpertPackageItem]
    enabled: bool
    revision: int = 0
    reference_count: int = 0
    created_at: str | None
    updated_at: str | None
