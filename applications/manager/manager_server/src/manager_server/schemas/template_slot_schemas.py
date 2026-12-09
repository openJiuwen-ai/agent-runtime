"""``template_ref`` 槽位常量（无 template_ref / policy schema 依赖）。"""

from __future__ import annotations

from typing import Literal

_MODEL_TEMPLATE_SLOTS: tuple[str, ...] = (
    "default_model",
    "video_model",
    "audio_model",
    "vision_model",
    "image_gen_model",
)

SKILL_PREBUILT_SLOT = "skill_prebuilt"
EXTENSION_CONFIG_SLOT = "extension_config"
MCP_SLOT = "mcp"
SOURCE_CONFIG_SLOT = "source_config"
EMBEDDING_MODEL_SLOT = "embedding_model"
PERMISSIONS_SLOT = "permissions"
EXECUTION_GUARD_SLOT = "execution_guard"
ADVANCED_CONFIG_SLOT = "advanced_config"
A2UI_SLOT = "a2ui"
RECOMMENDATION_SLOT = "recommendation"
REACT_SLOT = "react"
A2A_ACCESS_POLICY_SLOT = "a2a_access_policy"
# 单值槽。写入值是 expert_package_template.template_id。一行里的 packages 才是 Hub 包。
EXPERT_PACKAGE_SLOT = "expert_package"
# 服务配置不进 agent ``template_ref``；仅用于 ``jid_template_ref.slot`` 区分 Runtime 映射。
SERVICE_CONFIG_SLOT = "service_config"

_TEMPLATE_REF_SLOTS: tuple[str, ...] = (
    *_MODEL_TEMPLATE_SLOTS,
    SKILL_PREBUILT_SLOT,
    EXTENSION_CONFIG_SLOT,
    MCP_SLOT,
    SOURCE_CONFIG_SLOT,
    EMBEDDING_MODEL_SLOT,
    PERMISSIONS_SLOT,
    EXECUTION_GUARD_SLOT,
    ADVANCED_CONFIG_SLOT,
    A2UI_SLOT,
    RECOMMENDATION_SLOT,
    REACT_SLOT,
    A2A_ACCESS_POLICY_SLOT,
    EXPERT_PACKAGE_SLOT,
)

MODEL_TEMPLATE_SLOTS: frozenset[str] = frozenset(_MODEL_TEMPLATE_SLOTS)
TEMPLATE_REF_SLOTS: frozenset[str] = frozenset(_TEMPLATE_REF_SLOTS)
# default_model 允许多选，供用户面切换对话模型；其余模型槽仍为单值。
SINGLE_VALUE_TEMPLATE_REF_SLOTS: frozenset[str] = frozenset(
    (
        "video_model",
        "audio_model",
        "vision_model",
        "image_gen_model",
        EMBEDDING_MODEL_SLOT,
        PERMISSIONS_SLOT,
        EXECUTION_GUARD_SLOT,
        ADVANCED_CONFIG_SLOT,
        A2UI_SLOT,
        RECOMMENDATION_SLOT,
        REACT_SLOT,
        A2A_ACCESS_POLICY_SLOT,
        EXPERT_PACKAGE_SLOT,
    )
)

DefaultTemplateMappingTypeLiteral = Literal[
    "default_model",
    "video_model",
    "audio_model",
    "vision_model",
    "image_gen_model",
    "skill_prebuilt",
    "extension_config",
    "mcp",
    "source_config",
    "embedding_model",
    "permissions",
    "execution_guard",
    "advanced_config",
    "a2ui",
    "recommendation",
    "react",
    "a2a_access_policy",
    "expert_package",
]

MappingScopeTypeLiteral = Literal["user", "group", "bot"]
MAPPING_SCOPE_TYPES: frozenset[str] = frozenset({"user", "group", "bot"})

__all__ = (
    "MODEL_TEMPLATE_SLOTS",
    "SKILL_PREBUILT_SLOT",
    "EXTENSION_CONFIG_SLOT",
    "MCP_SLOT",
    "SOURCE_CONFIG_SLOT",
    "EMBEDDING_MODEL_SLOT",
    "PERMISSIONS_SLOT",
    "EXECUTION_GUARD_SLOT",
    "ADVANCED_CONFIG_SLOT",
    "A2UI_SLOT",
    "RECOMMENDATION_SLOT",
    "REACT_SLOT",
    "A2A_ACCESS_POLICY_SLOT",
    "EXPERT_PACKAGE_SLOT",
    "SERVICE_CONFIG_SLOT",
    "SINGLE_VALUE_TEMPLATE_REF_SLOTS",
    "TEMPLATE_REF_SLOTS",
    "DefaultTemplateMappingTypeLiteral",
    "MappingScopeTypeLiteral",
    "MAPPING_SCOPE_TYPES",
)
