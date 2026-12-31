"""Claw Manager 库表初始化（幂等）。

表结构演进冻结：禁止改已有列/索引/约束，不提供版本升级兼容迁移；
后续只允许启用 ``reserve*`` 或新增整表。跨库方言特例见
``_ensure_model_template_name_ci_unique``（非版本迁移）。

文档同步（强制）：启用预留字段、新增表或改本文件时，必须同步更新
**agent-runtime** 仓
``docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业版数据库表结构.md``
（版本记录 + 对应表字段表「使用说明」；``reserve*`` 未启用写「未使用」）。
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.sqlalchemy_handler import SQLAlchemyHandler
from openjiuwen_runtime.foundation.log import get_logger
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from manager_server.models.application_config_models import (
    AUDIT_LOG_CONFIG_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
    POD_CONFIG_PROFILE, POD_CONFIG_RELEASE,
    _MEMORY_CONFIG_TABLE_DEF,
    _TASK_MEMORY_CONFIG_TABLE_DEF,
    LOG_MASKING_RULE_TABLE_DEF,
    LOGGING_CONFIG_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    USER_PREFERENCE_DEFAULT_TABLE_DEF,
    MODEL_RESPONSE_LANGUAGE_DEFAULT_TABLE_DEF,
)
from manager_server.models.agent_definition_models import AGENT_DEFINITION_TABLE_DEF
from manager_server.models.approval_models import APPROVAL_TABLE_DEFINITIONS
from manager_server.models.deployment_models import (
    DEPLOYMENT_DEFAULT_ENV_TABLE_DEF,
    DEPLOYMENT_LOG_TABLE_DEF,
    DEPLOYMENT_TASK_TABLE_DEF,
)
from manager_server.models.quota_models import QUOTA_TABLE_DEFINITIONS
from manager_server.models.config_version_models import RESOURCE_VERSION_TABLE_DEFINITIONS
from manager_server.models.authz_models import AUTHZ_TABLE_DEFINITIONS
from manager_server.models.instance_access_models import (
    INSTANCE_ACCESS_TABLE_DEFINITIONS,
)
from manager_server.models.instance_models import INSTANCE_INFO_TABLE_DEF
from manager_server.models.instance_resource_models import INSTANCE_RESOURCE_TABLE_DEFINITIONS
from manager_server.models.jid_template_ref_models import (
    JID_TEMPLATE_REF_TABLE_DEF,
)
from manager_server.models.key_models import (
    INSTANCE_ENC_PUBKEY_TABLE_DEF,
    MANAGER_IDENTITY_TABLE_DEF,
)
from manager_server.models.link_binding_models import INSTANCE_LINK_BINDING_TABLE_DEF
from manager_server.models.template_models import (
    A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
    A2A_DISCOVERY_SETTINGS_TABLE_DEF,
    A2A_OUTBOUND_DISCOVERY_TABLE_DEF,
    A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
    AGENT_TEMPLATE_TABLE_DEF,
    EMBEDDING_TEMPLATE_TABLE_DEF,
    EXTENSION_CONFIG_TEMPLATE_TABLE_DEF,
    MCP_TEMPLATE_TABLE_DEF,
    SOURCE_CONFIG_TEMPLATE_TABLE_DEF,
    MODEL_TEMPLATE_TABLE_DEF,
    PERMISSIONS_TEMPLATE_TABLE_DEF,
    EXECUTION_GUARD_TEMPLATE_TABLE_DEF,
    ADVANCED_CONFIG_TEMPLATE_TABLE_DEF,
    A2UI_TEMPLATE_TABLE_DEF,
    RECOMMENDATION_TEMPLATE_TABLE_DEF,
    REACT_TEMPLATE_TABLE_DEF,
    EXPERT_PACKAGE_TEMPLATE_TABLE_DEF,
    SERVICE_CONFIG_CONTAINER_TABLE_DEF,
    SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
    SKILL_PREBUILT_TEMPLATE_TABLE_DEF,
)

_log = get_logger(__name__)

# PG/SQLite 上 template_name 大小写不敏感唯一（方言差异，非版本升级迁移）。
_MODEL_TEMPLATE_NAME_LOWER_INDEX = "uq_model_template_name_lower"

ALL_TABLE_DEFINITIONS = (
    INSTANCE_INFO_TABLE_DEF,
    INSTANCE_LINK_BINDING_TABLE_DEF,
    MANAGER_IDENTITY_TABLE_DEF,
    INSTANCE_ENC_PUBKEY_TABLE_DEF,
    _TASK_MEMORY_CONFIG_TABLE_DEF,
    LOG_MASKING_RULE_TABLE_DEF,
    LOGGING_CONFIG_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    USER_PREFERENCE_DEFAULT_TABLE_DEF,
    MODEL_RESPONSE_LANGUAGE_DEFAULT_TABLE_DEF,
    POD_CONFIG_PROFILE, POD_CONFIG_RELEASE,
    _MEMORY_CONFIG_TABLE_DEF,
    AUDIT_LOG_CONFIG_TABLE_DEF,
    A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
    A2A_OUTBOUND_DISCOVERY_TABLE_DEF,
    A2A_DISCOVERY_SETTINGS_TABLE_DEF,
    A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
    MODEL_TEMPLATE_TABLE_DEF,
    EMBEDDING_TEMPLATE_TABLE_DEF,
    EXTENSION_CONFIG_TEMPLATE_TABLE_DEF,
    SKILL_PREBUILT_TEMPLATE_TABLE_DEF,
    EXPERT_PACKAGE_TEMPLATE_TABLE_DEF,
    PERMISSIONS_TEMPLATE_TABLE_DEF,
    EXECUTION_GUARD_TEMPLATE_TABLE_DEF,
    ADVANCED_CONFIG_TEMPLATE_TABLE_DEF,
    A2UI_TEMPLATE_TABLE_DEF,
    RECOMMENDATION_TEMPLATE_TABLE_DEF,
    REACT_TEMPLATE_TABLE_DEF,
    MCP_TEMPLATE_TABLE_DEF,
    SOURCE_CONFIG_TEMPLATE_TABLE_DEF,
    SERVICE_CONFIG_CONTAINER_TABLE_DEF,
    SERVICE_CONFIG_TEMPLATE_TABLE_DEF,
    AGENT_TEMPLATE_TABLE_DEF,
    AGENT_DEFINITION_TABLE_DEF,
    JID_TEMPLATE_REF_TABLE_DEF,
    *INSTANCE_ACCESS_TABLE_DEFINITIONS,
    *INSTANCE_RESOURCE_TABLE_DEFINITIONS,
    *AUTHZ_TABLE_DEFINITIONS,
    *QUOTA_TABLE_DEFINITIONS,
    *RESOURCE_VERSION_TABLE_DEFINITIONS,
    *APPROVAL_TABLE_DEFINITIONS,
    DEPLOYMENT_TASK_TABLE_DEF,
    DEPLOYMENT_LOG_TABLE_DEF,
    DEPLOYMENT_DEFAULT_ENV_TABLE_DEF,
)


async def _ensure_model_template_name_ci_unique(handler: DBHandler) -> None:
    """PG/SQLite 补 ``LOWER(template_name)`` 函数唯一索引（跨库方言对齐）。

    MariaDB/MySQL 的 ``uq_model_template_name_ci`` 已在 TableDefinition 声明，
    由 ``init_table`` 创建（列 *_ci collation 下即大小写不敏感），此处跳过。
    foundation 的 IndexDefinition 无法表达函数索引，故新建库也需本路径。
    """
    if not isinstance(handler, SQLAlchemyHandler):
        return

    dialect = handler.get_engine().dialect.name
    if dialect == "mysql":
        return

    table_name = MODEL_TEMPLATE_TABLE_DEF.table_name

    def migrate(sync_connection) -> None:
        inspector = inspect(sync_connection)
        if not inspector.has_table(table_name):
            return
        quote = sync_connection.dialect.identifier_preparer.quote
        index_names = {
            idx.get("name") for idx in inspector.get_indexes(table_name) if idx.get("name")
        }
        if _MODEL_TEMPLATE_NAME_LOWER_INDEX in index_names:
            return
        table = quote(table_name)
        col = quote("template_name")
        idx = quote(_MODEL_TEMPLATE_NAME_LOWER_INDEX)
        sync_connection.execute(text(
            f"CREATE UNIQUE INDEX {idx} ON {table} (LOWER({col}))"
        ))
        _log.info("created %s on %s", _MODEL_TEMPLATE_NAME_LOWER_INDEX, table_name)

    try:
        async with handler.get_engine().begin() as connection:
            await connection.run_sync(migrate)
    except DBAPIError as exc:
        message = str(exc.orig).lower()
        already = (
            "duplicate key name" in message
            or "already exists" in message
            or "1061" in message
        )
        if already:
            return
        _log.warning(
            "create %s failed (case-insensitive duplicates may exist): %s",
            _MODEL_TEMPLATE_NAME_LOWER_INDEX,
            exc,
        )


async def init_all_tables(handler: DBHandler) -> None:
    for table_def in ALL_TABLE_DEFINITIONS:
        await handler.init_table(table_def)
    # 方言对齐：PG/SQLite 补 LOWER(template_name) 唯一索引（非版本升级迁移）
    await _ensure_model_template_name_ci_unique(handler)
    from manager_server.core.authz import seed_authz_defaults
    from manager_server.core.template.builtin_skill_source import (
        seed_builtin_skill_source,
    )

    await seed_authz_defaults(handler)
    await seed_builtin_skill_source(handler)
    from manager_server.core.quota.workspace_quota_grant import (
        migrate_approval_policies_to_grants,
    )

    try:
        await migrate_approval_policies_to_grants(handler)
    except Exception:
        _log.warning(
            "workspace quota grant migration failed after table init; continuing",
            exc_info=True,
        )
