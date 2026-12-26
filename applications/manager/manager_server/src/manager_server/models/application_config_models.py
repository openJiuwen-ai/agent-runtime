"""应用配置表定义。"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

LOG_MASKING_RULE_TABLE_DEF = TableDefinition(
    table_name="log_masking_rule",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("rule_id", "string", length=64, nullable=False),
        ColumnDefinition("rule_name", "string", length=128, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("pattern", "string", length=512, nullable=False),
        ColumnDefinition(
            "replacement",
            "string",
            length=64,
            nullable=False,
            default="******",
        ),
        ColumnDefinition("priority", "integer", nullable=False),
        ColumnDefinition(
            "with_fingerprint",
            "boolean",
            nullable=False,
            default=False,
        ),
        ColumnDefinition("source", "string", length=16, nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id", "rule_id"], unique=True),
    ],
)

CRON_POLICY_TABLE_DEF = TableDefinition(
    table_name="cron_policy",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        # 界面上允许同时处于运行中的定时任务数。0 表示不能再从界面启用新任务。
        ColumnDefinition("max_jobs_per_user", "integer", nullable=False, default=5),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"], unique=True),
    ],
)

USER_PREFERENCE_DEFAULT_TABLE_DEF = TableDefinition(
    table_name="user_preference_default",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("preferred_language", "string", length=8, nullable=False),
        # 与 Gateway 默认行对齐；本期 UI 可不暴露。
        ColumnDefinition("extras", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"], unique=True),
    ],
)

MODEL_RESPONSE_LANGUAGE_DEFAULT_TABLE_DEF = TableDefinition(
    table_name="model_response_language_default",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition(
            "model_response_language",
            "string",
            length=8,
            nullable=False,
            default="auto",
        ),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"], unique=True),
    ],
)

LOGGING_CONFIG_TABLE_DEF = TableDefinition(
    table_name="logging_config",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("level", "string", length=16, nullable=False, default="INFO"),
        ColumnDefinition("console_level", "string", length=16, nullable=True),
        ColumnDefinition("gateway", "string", length=16, nullable=True),
        ColumnDefinition("channel", "string", length=16, nullable=True),
        ColumnDefinition("agent_server", "string", length=16, nullable=True),
        ColumnDefinition("full", "string", length=16, nullable=True),
        # openjiuwen core 根级别。可空，无默认值；空值由 worker 按 INFO 使用。
        ColumnDefinition("harness", "string", length=16, nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"], unique=True),
    ],
)

# 网页出站内容脱敏配置：单文档，整段 PUT 覆盖，与 Gateway content_masking_config 对齐。
CONTENT_MASKING_CONFIG_TABLE_DEF = TableDefinition(
    table_name="content_masking_config",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=False),
        # [{"title": str, "pattern": str}]，最多 32 条
        ColumnDefinition("rules", "json", nullable=False),
        ColumnDefinition("source", "string", length=16, nullable=False, default="manager"),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"], unique=True),
    ],
)

_TASK_MEMORY_CONFIG_TABLE_DEF = TableDefinition(
    table_name="task_memory_config",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=False),
        ColumnDefinition("llm_model", "string", length=256, nullable=True),
        ColumnDefinition("embedding_model", "string", length=256, nullable=True),
        ColumnDefinition("api_key", "string", length=512, nullable=True),
        ColumnDefinition("api_base", "string", length=1024, nullable=True),
        ColumnDefinition("retrieval_algo", "string", length=64, nullable=True),
        ColumnDefinition("summary_algo", "string", length=64, nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"], unique=True),
    ],
)

_MEMORY_CONFIG_TABLE_DEF = TableDefinition(
    table_name="memory_config",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("body", "json", nullable=True),
        ColumnDefinition("source", "string", length=16, nullable=False, default="manager"),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"], unique=True),
    ],
)

AUDIT_LOG_CONFIG_TABLE_DEF = TableDefinition(
    table_name="audit_log_config",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("schema_version", "string", length=32, nullable=False, default="1.0.0"),
        ColumnDefinition("otel_enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("otel_endpoint", "string", length=512, nullable=True),
        ColumnDefinition("otel_protocol", "string", length=16, nullable=False, default="grpc"),
        ColumnDefinition("data_center", "string", length=32, nullable=False, default="N"),
        ColumnDefinition("system_code", "string", length=64, nullable=False, default="-"),
        ColumnDefinition("node", "string", length=128, nullable=True),
        ColumnDefinition("ntp_servers", "json", nullable=False),
        ColumnDefinition(
            "ntp_sync_interval",
            "string",
            length=32,
            nullable=False,
            default="300s",
        ),
        ColumnDefinition("ntp_max_offset_ms", "integer", nullable=False, default=500),
        ColumnDefinition("ntp_failover", "boolean", nullable=False, default=True),
        ColumnDefinition("body", "json", nullable=False),
        ColumnDefinition("source", "string", length=16, nullable=False, default="manager"),
        ColumnDefinition("revision", "integer", nullable=False, default=1),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("updated_at", "datetime", nullable=False),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"], unique=True),
    ],
)


def _pod_config_table(name, fields, unique):
    return TableDefinition(
        table_name="pod_config_" + name,
        columns=with_reserve_columns([
            ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
            ColumnDefinition(name + "_id", "string", length=64, nullable=False),
            ColumnDefinition("cluster_id", "string", length=64, nullable=False),
            ColumnDefinition("service_kind", "string", length=32, nullable=False),
            *fields,
            ColumnDefinition("created_at", "datetime", nullable=False),
            ColumnDefinition("created_by", "string", length=128, nullable=False),
        ]),
        indexes=[IndexDefinition(
            ["cluster_id", "service_kind", *unique],
            unique=True,
            name="uq_pod_config_" + name,
        )],
    )


POD_CONFIG_PROFILE = _pod_config_table("profile", [
    ColumnDefinition("target_type", "string", length=16, nullable=False),
    ColumnDefinition("target_key", "string", length=253, nullable=False),
    ColumnDefinition("pod_uid", "string", length=64, nullable=True),
    ColumnDefinition("ephemeral", "boolean", nullable=False),
    ColumnDefinition("template_refs", "json", nullable=False),
    ColumnDefinition("spec", "json", nullable=False),
    ColumnDefinition("revision", "integer", nullable=False),
    ColumnDefinition("updated_at", "datetime", nullable=False),
    ColumnDefinition("updated_by", "string", length=128, nullable=False),
], ["target_type", "target_key"])

POD_CONFIG_RELEASE = _pod_config_table("release", [
    ColumnDefinition("release_revision", "integer", nullable=False),
    ColumnDefinition("target_selector", "json", nullable=False),
    ColumnDefinition("profiles_spec_snapshot", "json", nullable=False),
    ColumnDefinition("result_summary", "json", nullable=True),
    ColumnDefinition("status", "string", length=32, nullable=False),
    ColumnDefinition("rollback_from_id", "string", length=64, nullable=True),
], ["release_revision"])
