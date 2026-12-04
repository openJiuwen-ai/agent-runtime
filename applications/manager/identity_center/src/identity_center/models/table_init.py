"""身份库表初始化（幂等）。

文档同步（强制）：新增/修改身份库 ``TableDefinition`` 时，必须同步更新
**agent-runtime** 仓
``docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业版数据库表结构.md``
（版本记录 + 对应表字段表「使用说明」；``reserve*`` 未启用写「未使用」）。
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.handler import DBHandler

from identity_center.models.identity_models import IDENTITY_TABLE_DEFINITIONS


async def init_all_tables(handler: DBHandler) -> None:
    for table_def in IDENTITY_TABLE_DEFINITIONS:
        await handler.init_table(table_def)
