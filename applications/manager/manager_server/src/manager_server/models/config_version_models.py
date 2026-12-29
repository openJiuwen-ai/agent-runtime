"""配置版本表：集群 / 模板草稿与已发布快照。

表结构演进冻结：本模块只新增整表。绑定版本号落在现有
``instance_*_resource.reserve1``（业务名 ``ref_version``）。
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

TEMPLATE_TYPE_AGENT = "agent_template"
TEMPLATE_TYPE_SERVICE = "service_config_template"
TEMPLATE_TYPES = frozenset({TEMPLATE_TYPE_AGENT, TEMPLATE_TYPE_SERVICE})

SNAPSHOT_VERSION_DEFAULT = "1"

RESOURCE_TEMPLATE_VERSION_TABLE_DEF = TableDefinition(
    table_name="resource_template_version",
    columns=with_reserve_columns([
        ColumnDefinition("id", "bigint", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("template_type", "string", length=32, nullable=False),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("version", "string", length=32, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("ref_snapshot", "json", nullable=False),
        ColumnDefinition("snapshot", "json", nullable=True),
        ColumnDefinition(
            "snapshot_version",
            "string",
            length=32,
            nullable=False,
            default=SNAPSHOT_VERSION_DEFAULT,
        ),
        ColumnDefinition("snapshot_hash", "string", length=64, nullable=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["template_type", "template_id", "version"], unique=True),
    ],
)

RESOURCE_TEMPLATE_DRAFT_TABLE_DEF = TableDefinition(
    table_name="resource_template_draft",
    columns=with_reserve_columns([
        ColumnDefinition("id", "bigint", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("template_type", "string", length=32, nullable=False),
        ColumnDefinition("template_id", "string", length=100, nullable=False),
        ColumnDefinition("user_id", "string", length=64, nullable=False),
        ColumnDefinition("base_version", "string", length=32, nullable=True),
        ColumnDefinition("ref_snapshot", "json", nullable=False),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["template_type", "template_id", "user_id"], unique=True),
    ],
)

CLUSTER_CONFIG_VERSION_TABLE_DEF = TableDefinition(
    table_name="cluster_config_version",
    columns=with_reserve_columns([
        ColumnDefinition("id", "bigint", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("version", "string", length=32, nullable=False),
        ColumnDefinition("description", "string", length=512, nullable=True),
        ColumnDefinition("basic_snapshot", "json", nullable=False),
        ColumnDefinition("admission_snapshot", "json", nullable=False),
        ColumnDefinition("agent_resource_snapshot", "json", nullable=False),
        ColumnDefinition("runtime_resource_snapshot", "json", nullable=False),
        ColumnDefinition("other_config_snapshot", "json", nullable=False),
        ColumnDefinition(
            "snapshot_version",
            "string",
            length=32,
            nullable=False,
            default=SNAPSHOT_VERSION_DEFAULT,
        ),
        ColumnDefinition("snapshot_hash", "string", length=64, nullable=True),
        ColumnDefinition("is_effective", "boolean", nullable=False, default=False),
        ColumnDefinition("effective_at", "datetime", nullable=True),
        ColumnDefinition("effective_by", "string", length=64, nullable=True),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["cluster_id", "version"], unique=True),
    ],
)

CLUSTER_CONFIG_DRAFT_TABLE_DEF = TableDefinition(
    table_name="cluster_config_draft",
    columns=with_reserve_columns([
        ColumnDefinition("id", "bigint", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("user_id", "string", length=64, nullable=False),
        ColumnDefinition("base_version", "string", length=32, nullable=True),
        ColumnDefinition("basic_snapshot", "json", nullable=False),
        ColumnDefinition("admission_snapshot", "json", nullable=False),
        ColumnDefinition("agent_resource_snapshot", "json", nullable=False),
        ColumnDefinition("runtime_resource_snapshot", "json", nullable=False),
        ColumnDefinition("other_config_snapshot", "json", nullable=False),
        ColumnDefinition(
            "snapshot_version",
            "string",
            length=32,
            nullable=False,
            default=SNAPSHOT_VERSION_DEFAULT,
        ),
        ColumnDefinition("data", "json", nullable=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["cluster_id", "user_id"], unique=True),
    ],
)

RESOURCE_VERSION_TABLE_DEFINITIONS = (
    RESOURCE_TEMPLATE_VERSION_TABLE_DEF,
    RESOURCE_TEMPLATE_DRAFT_TABLE_DEF,
    CLUSTER_CONFIG_VERSION_TABLE_DEF,
    CLUSTER_CONFIG_DRAFT_TABLE_DEF,
)
