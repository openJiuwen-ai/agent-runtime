"""身份库表初始化（幂等）。

表结构演进冻结：禁止改已有列/索引/约束，不提供版本升级兼容迁移；
后续只允许启用 ``reserve*`` 或新增整表。

文档同步（强制）：启用预留字段、新增表或改身份库 ``TableDefinition`` 时，
必须同步更新 **agent-runtime** 仓
``docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业版数据库表结构.md``
（版本记录 + 对应表字段表「使用说明」；``reserve*`` 未启用写「未使用」）。
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.schema_migration import drop_columns

from identity_center.models.identity_models import IDENTITY_TABLE_DEFINITIONS

# 闲置 data → 已换 reserve1~5（密钥/短命态表不动）
_UNUSED_DATA_DROPS: tuple[tuple[str, str], ...] = (
    ("identity_user", "data"),
    ("identity_org", "data"),
    ("federated_identity", "data"),
    ("federation_role_mapping", "data"),
)


async def init_all_tables(handler: DBHandler) -> None:
    for table_def in IDENTITY_TABLE_DEFINITIONS:
        await handler.init_table(table_def)
    await drop_columns(handler, _UNUSED_DATA_DROPS)
