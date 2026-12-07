"""模板表定义：model_template、embedding_template、extension_config_template、
skill_prebuilt_template、expert_package_template、permissions_template、
execution_guard_template、A2A 模板、
service_config_container、service_config_template、agent_template（id 自增主键；对外引用 UUID 业务键）。
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

MODEL_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="model_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("model_type", "json", nullable=False),
        ColumnDefinition("model_tags", "json", nullable=True),
        ColumnDefinition("api_base", "string", length=512, nullable=False),
        ColumnDefinition("api_key", "string", length=4096, nullable=False),
        ColumnDefinition("model_id", "string", length=128, nullable=False),
        ColumnDefinition("model_provider", "string", length=64, nullable=False),
        ColumnDefinition("parameters", "json", nullable=True),
        ColumnDefinition("timeout", "integer", nullable=False, default=360),
        ColumnDefinition("retry_count", "integer", nullable=False, default=3),
        ColumnDefinition("verify_ssl", "boolean", nullable=False, default=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
        # MariaDB/MySQL 列多为 *_ci collation，本唯一索引即大小写不敏感。
        # PG/SQLite 默认大小写敏感：table_init._ensure_model_template_name_ci_unique
        # 另补 LOWER(template_name) 函数唯一索引（跨库方言对齐，非版本升级迁移）。
        IndexDefinition(
            ["template_name"],
            unique=True,
            name="uq_model_template_name_ci",
        ),
    ],
)

EMBEDDING_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="embedding_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("embed_tags", "json", nullable=True),
        ColumnDefinition("api_base", "string", length=512, nullable=False),
        ColumnDefinition("api_key", "string", length=4096, nullable=False),
        ColumnDefinition("model_id", "string", length=128, nullable=False),
        ColumnDefinition("model_provider", "string", length=64, nullable=False),
        ColumnDefinition("parameters", "json", nullable=True),
        ColumnDefinition("client_config", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

EXTENSION_CONFIG_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="extension_config_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("component", "string", length=32, nullable=False),
        ColumnDefinition("hook_type", "string", length=32, nullable=False),
        ColumnDefinition("hook_config", "json", nullable=False),
        ColumnDefinition("custom_config", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

SKILL_PREBUILT_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="skill_prebuilt_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("skill_id", "string", length=512, nullable=False),
        ColumnDefinition("package_url", "string", length=2048, nullable=True),
        ColumnDefinition("source_id", "string", length=64, nullable=True),
        ColumnDefinition("version_id", "string", length=128, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

EXPERT_PACKAGE_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="expert_package_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("packages", "json", nullable=False),
        # Swarmflow 企业策略（企业最小接入设计方案 §4.2）：JSON 对象，键为
        # allowed / default_enabled / max_workflows / agents_per_run / max_agents_total / swarmflow_budget；
        # 键白名单与取值约束见 schemas/template_schemas.py::SwarmflowConfig。
        ColumnDefinition("swarmflow", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("revision", "integer", nullable=False, default=0),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

A2A_OUTBOUND_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="a2a_outbound_template",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("a2a_tags", "json", nullable=True),
        ColumnDefinition("source_url", "string", length=2048, nullable=False),
        ColumnDefinition("card_path", "string", length=512, nullable=False),
        ColumnDefinition("registration_key", "string", length=71, nullable=True),
        ColumnDefinition("agent_card", "json", nullable=False),
        ColumnDefinition("card_fingerprint", "string", length=128, nullable=False),
        ColumnDefinition("card_revision", "integer", nullable=False, default=1),
        ColumnDefinition("selected_interface", "json", nullable=False),
        ColumnDefinition("credential", "string", length=4096, nullable=True),
        ColumnDefinition("connect_timeout_seconds", "float", nullable=False, default=10.0),
        ColumnDefinition("sync_wait_seconds", "float", nullable=False, default=120.0),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("pending_revision", "json", nullable=True),
        ColumnDefinition("last_checked_at", "datetime", nullable=True),
        ColumnDefinition("last_error_code", "string", length=64, nullable=True),
        ColumnDefinition("last_error_summary", "string", length=512, nullable=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
        IndexDefinition(["registration_key"], unique=True),
    ],
)

A2A_OUTBOUND_DISCOVERY_TABLE_DEF = TableDefinition(
    table_name="a2a_outbound_discovery",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("discovery_id", "string", length=128, nullable=False),
        ColumnDefinition("payload", "json", nullable=False),
        ColumnDefinition("expires_at", "datetime", nullable=False),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=True),
    ]),
    indexes=[IndexDefinition(["discovery_id"], unique=True)],
)

A2A_DISCOVERY_SETTINGS_TABLE_DEF = TableDefinition(
    table_name="a2a_discovery_settings",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("settings_id", "string", length=32, nullable=False),
        ColumnDefinition("allow_http", "boolean", nullable=False, default=False),
        ColumnDefinition("allow_private_network", "boolean", nullable=False, default=False),
        ColumnDefinition("allow_public_http", "boolean", nullable=False, default=False),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[IndexDefinition(["settings_id"], unique=True)],
)

A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="a2a_access_policy_template",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("policy_id", "string", length=100, nullable=False),
        ColumnDefinition("policy_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("mode", "string", length=16, nullable=False),
        ColumnDefinition("member_template_ids", "json", nullable=False, default=list),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[IndexDefinition(["policy_id"], unique=True)],
)

PERMISSIONS_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="permissions_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("body", "json", nullable=False),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

EXECUTION_GUARD_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="execution_guard_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("body", "json", nullable=False),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# React 运行策略模板：react 配置整段存 data JSON（不再拆列）。
REACT_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="react_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# 高级配置模板：四布尔列 + data 预留；经 agent_template.template_ref.advanced_config 引用。
ADVANCED_CONFIG_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="advanced_config_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition(
            "progressive_tool_enabled",
            "boolean",
            nullable=False,
            default=True,
        ),
        ColumnDefinition(
            "progressive_tool_optimize",
            "boolean",
            nullable=False,
            default=False,
        ),
        ColumnDefinition("a4p_enabled", "boolean", nullable=False, default=False),
        ColumnDefinition(
            "enable_kv_cache_affinity",
            "boolean",
            nullable=False,
            default=False,
        ),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# A2UI 模板：经 agent_template.template_ref.a2ui 引用。
# enabled 是配方是否启用；a2ui_enabled 对应运行时 config.a2ui.enabled。
A2UI_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="a2ui_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("a2ui_enabled", "boolean", nullable=False, default=False),
        ColumnDefinition(
            "protocol_version",
            "string",
            length=16,
            nullable=False,
            default="0.8",
        ),
        ColumnDefinition(
            "stream_validation_enabled",
            "boolean",
            nullable=False,
            default=True,
        ),
        ColumnDefinition(
            "dev_smoke_tools_enabled",
            "boolean",
            nullable=False,
            default=False,
        ),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# Recommendation 模板：经 agent_template.template_ref.recommendation 引用。
RECOMMENDATION_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="recommendation_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("topic_enabled", "boolean", nullable=False, default=False),
        ColumnDefinition("prompt_enabled", "boolean", nullable=False, default=True),
        ColumnDefinition(
            "model",
            "string",
            length=128,
            nullable=False,
            default="",
        ),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# 容器规格目录（与 Runtime service_config_container 对齐；平台全局，不带 cluster_id）。
# 模板经 main_container_id / sidecar_container_ids 引用；create/update 时 UPSERT 本表。
# command/args 与 Runtime 对齐（存量库须手工 ALTER 补列）。
# 段落 JSON 列为内部规范形（snake 键）；模板经 main_container_id / sidecar_container_ids 引用。

MCP_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="mcp_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("mcp_entry", "json", nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)


SOURCE_CONFIG_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="source_config_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("kind", "string", length=32, nullable=False),
        ColumnDefinition("source_entry", "json", nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
        IndexDefinition(["kind"]),
    ],
)


# ---------------------------------------------------------------------------
# reserve 列语义认领（表结构演进冻结：存量表不新增具名列，扩展走预留列；
# 启用语义须同步 docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业版数据库表结构.md）：
# - service_config_container.reserve1 -> restart_policy
#   （k8s 容器级重启策略 Always/OnFailure/Never|null，仅 init 形态装配生效）
# - service_config_template.reserve5 -> init_sidecar_container_ids
#   （init 形态 sidecar 有序子集，JSON 数组，列表序 = initContainers 启动顺序）
SERVICE_CONFIG_CONTAINER_RESTART_POLICY_COLUMN = "reserve1"
SERVICE_CONFIG_TEMPLATE_INIT_SIDECAR_COLUMN = "reserve5"


SERVICE_CONFIG_CONTAINER_TABLE_DEF = TableDefinition(
    table_name="service_config_container",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("container_id", "string", length=100, nullable=False),
        ColumnDefinition("name", "string", length=128, nullable=False),
        ColumnDefinition("image", "string", length=512, nullable=False),
        ColumnDefinition(
            "image_pull_policy",
            "string",
            length=64,
            nullable=False,
            default="IfNotPresent",
        ),
        ColumnDefinition("ports", "json", nullable=True),
        ColumnDefinition("env", "json", nullable=True),
        ColumnDefinition("env_from", "json", nullable=True),
        ColumnDefinition("resources", "json", nullable=True),
        ColumnDefinition("volume_mounts", "json", nullable=True),
        ColumnDefinition("security_context", "json", nullable=True),
        ColumnDefinition("command", "json", nullable=True),
        ColumnDefinition("args", "json", nullable=True),
        ColumnDefinition("readiness_probe", "json", nullable=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["container_id"], unique=True),
    ],
)

SERVICE_CONFIG_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="service_config_template",
    columns=with_reserve_columns([
        ColumnDefinition(
            "id",
            "integer",
            primary_key=True,
            autoincrement=True,
            nullable=False,
        ),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False, default=""),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("namespace", "string", length=128, nullable=False, default="default"),
        ColumnDefinition("node_name", "string", length=128, nullable=True),
        # Pod 级 securityContext.fsGroup（与 Runtime 对齐；存量库须手工 ALTER）
        ColumnDefinition("fs_group", "integer", nullable=True),
        ColumnDefinition("pod_name", "string", length=128, nullable=False, default="agentserver"),
        ColumnDefinition("sse_path", "string", length=128, nullable=False, default="/sse"),
        ColumnDefinition("kubeconfig", "string", length=512, nullable=True),
        ColumnDefinition("ready_timeout", "integer", nullable=False, default=300),
        ColumnDefinition("ready_poll_interval", "integer", nullable=False, default=2),
        # 容器规格经 main_container_id / sidecar_container_ids 引用目录；
        # volumes 为 Pod 级卷定义（与 Runtime 三段式对齐）。
        ColumnDefinition("main_container_id", "string", length=100, nullable=True),
        ColumnDefinition("sidecar_container_ids", "json", nullable=True),
        ColumnDefinition("volumes", "json", nullable=True),
        # 自定义 Pod labels（A 类）
        ColumnDefinition("pod_labels", "json", nullable=True),
        # 策略四列与 Runtime/wire 术语同名（曾用 EE 名 min_idle_services/
        # service_concurrency/service_ttl/session_concurrency；存量库须手工 RENAME）。
        ColumnDefinition("min_idle_pods", "integer", nullable=False, default=0),
        ColumnDefinition("pod_concurrency", "integer", nullable=False, default=2),
        ColumnDefinition("pod_ttl", "integer", nullable=False, default=300),
        ColumnDefinition("scope_concurrency", "integer", nullable=False, default=3),
        ColumnDefinition("session_ttl", "integer", nullable=False, default=60),
        ColumnDefinition("message_timeout", "integer", nullable=False, default=600),
        # 定期重建 AgentServer（B 类）
        ColumnDefinition(
            "periodic_refresh_enabled", "boolean", nullable=False, default=False),
        ColumnDefinition("periodic_refresh_times", "json", nullable=True),
        ColumnDefinition(
            "periodic_refresh_timezone", "string", length=64,
            nullable=False, default="Asia/Shanghai"),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)

# 原表名 bot。平台全局 Agent 模板目录（不带 cluster_id）；对外业务键 template_id。
AGENT_TEMPLATE_TABLE_DEF = TableDefinition(
    table_name="agent_template",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("template_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("agent_tags", "json", nullable=True),
        ColumnDefinition("template_ref", "json", nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["template_id"], unique=True),
    ],
)
