"""配额相关表定义。"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.table_def import (
    ColumnDefinition,
    IndexDefinition,
    TableDefinition,
    with_reserve_columns,
)

WORKSPACE_QUOTA_POLICY_TABLE_DEF = TableDefinition(
    table_name="workspace_quota_policy",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("policy_id", "string", length=64, nullable=False, unique=True),
        ColumnDefinition("policy_name", "string", length=128, nullable=False, default=""),
        ColumnDefinition("policy_desc", "string", length=512, nullable=True),
        ColumnDefinition("match_expr", "json", nullable=True),
        ColumnDefinition("priority", "integer", nullable=False, default=0),
        ColumnDefinition("limit_bytes", "bigint", nullable=False),
        ColumnDefinition("soft_percent", "integer", nullable=False, default=80),
        ColumnDefinition("hard_percent", "integer", nullable=False, default=100),
        ColumnDefinition("source", "string", length=32, nullable=False, default="manual"),
        ColumnDefinition("source_order_num", "string", length=64, nullable=True),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"]),
    ],
)

WORKSPACE_QUOTA_GRANT_TABLE_DEF = TableDefinition(
    table_name="workspace_quota_grant",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("grant_id", "string", length=64, nullable=False, unique=True),
        ColumnDefinition("user_id", "string", length=64, nullable=False),
        ColumnDefinition("group_id", "string", length=64, nullable=False, default=""),
        ColumnDefinition("bot_id", "string", length=64, nullable=False),
        ColumnDefinition("limit_bytes", "bigint", nullable=False),
        ColumnDefinition("soft_percent", "integer", nullable=False, default=80),
        ColumnDefinition("hard_percent", "integer", nullable=False, default=100),
        ColumnDefinition("source_order_num", "string", length=64, nullable=False),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"]),
        IndexDefinition(["cluster_id", "user_id", "group_id", "bot_id"], unique=True),
    ],
)

WORKSPACE_QUOTA_USAGE_TABLE_DEF = TableDefinition(
    table_name="workspace_quota_usage",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("user_id", "string", length=64, nullable=False),
        ColumnDefinition("group_id", "string", length=64, nullable=False),
        ColumnDefinition("bot_id", "string", length=64, nullable=False),
        ColumnDefinition("used_bytes", "bigint", nullable=False),
        ColumnDefinition("limit_bytes", "bigint", nullable=False),
        ColumnDefinition("source_policy_id", "string", length=64, nullable=False),
        ColumnDefinition("status", "string", length=16, nullable=False),
        ColumnDefinition("reported_at", "datetime", nullable=False),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["cluster_id", "user_id", "group_id", "bot_id"], unique=True),
        IndexDefinition(["cluster_id", "status"]),
    ],
)

TEAM_QUOTA_POLICY_TABLE_DEF = TableDefinition(
    table_name="team_quota_policy",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("policy_id", "string", length=64, nullable=False, unique=True),
        ColumnDefinition("policy_name", "string", length=128, nullable=False, default=""),
        ColumnDefinition("policy_desc", "string", length=512, nullable=True),
        ColumnDefinition("match_expr", "json", nullable=True),
        ColumnDefinition("priority", "integer", nullable=False, default=0),
        # INT32_MAX = 不限制（D-20261225-1743-team-quota-int32max）；存量 0 行
        # 读取时归一，新写入一律归一后落库。
        ColumnDefinition("max_teams_per_user", "integer", nullable=False, default=2147483647),
        ColumnDefinition("max_teammates_per_team", "integer", nullable=False, default=2147483647),
        ColumnDefinition("max_teams_per_org", "integer", nullable=False, default=2147483647),
        ColumnDefinition("source", "string", length=32, nullable=False, default="manual"),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"]),
    ],
)

TEAM_SWARMFLOW_POLICY_TABLE_DEF = TableDefinition(
    table_name="team_swarmflow_policy",
    columns=with_reserve_columns([
        ColumnDefinition("id", "integer", primary_key=True, autoincrement=True, nullable=False),
        ColumnDefinition("cluster_id", "string", length=64, nullable=False),
        ColumnDefinition("policy_id", "string", length=64, nullable=False, unique=True),
        ColumnDefinition("policy_name", "string", length=128, nullable=False, default=""),
        ColumnDefinition("policy_desc", "string", length=512, nullable=True),
        ColumnDefinition("match_expr", "json", nullable=True),
        ColumnDefinition("priority", "integer", nullable=False, default=0),
        ColumnDefinition("swarmflow", "json", nullable=True),
        ColumnDefinition("source", "string", length=32, nullable=False, default="manual"),
        ColumnDefinition("enabled", "boolean", nullable=False, default=True),
        ColumnDefinition("created_at", "datetime", nullable=False),
        ColumnDefinition("created_by", "string", length=64, nullable=True),
        ColumnDefinition("updated_at", "datetime", nullable=False),
        ColumnDefinition("updated_by", "string", length=64, nullable=True),
    ]),
    indexes=[
        IndexDefinition(["cluster_id"]),
        IndexDefinition(["enabled", "priority"], name="idx_team_swarmflow_policy_pri"),
    ],
)

QUOTA_TABLE_DEFINITIONS = (
    WORKSPACE_QUOTA_POLICY_TABLE_DEF,
    WORKSPACE_QUOTA_GRANT_TABLE_DEF,
    WORKSPACE_QUOTA_USAGE_TABLE_DEF,
    TEAM_QUOTA_POLICY_TABLE_DEF,
    TEAM_SWARMFLOW_POLICY_TABLE_DEF,
)
