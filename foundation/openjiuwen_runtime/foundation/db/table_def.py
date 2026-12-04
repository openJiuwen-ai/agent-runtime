# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ColumnDefinition:
    """列定义"""
    name: str
    data_type: str
    primary_key: bool = False
    nullable: bool = True
    default: Any = None
    unique: bool = False
    autoincrement: bool = False
    length: Optional[int] = None


@dataclass
class IndexDefinition:
    """索引定义"""
    columns: list[str]
    unique: bool = False
    name: Optional[str] = None


@dataclass
class TableDefinition:
    """表定义"""
    table_name: str
    columns: list[ColumnDefinition]
    indexes: list[IndexDefinition] = field(default_factory=list)

    def get_primary_key(self) -> Optional[str]:
        """获取主键列名"""
        for col in self.columns:
            if col.primary_key:
                return col.name
        return None

    def get_column_names(self) -> list[str]:
        """获取所有列名"""
        return [col.name for col in self.columns]


# 企业版表结构整改：向前兼容预留列（版本升级用）。
# 业务稳定字段应晋升为具名列，勿长期依赖 reserve*。
# 启用某一 reserve* 的业务语义时：必须同步 **agent-runtime** 仓
# docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业版数据库表结构.md
# （版本记录 + 该表字段「使用说明」从「未使用」改为具体含义）。
RESERVE_COLUMN_DEFINITIONS: tuple[ColumnDefinition, ...] = (
    ColumnDefinition("reserve1", "string", length=256, nullable=True),
    ColumnDefinition("reserve2", "bigint", nullable=True),
    ColumnDefinition("reserve3", "bigint", nullable=True),
    ColumnDefinition("reserve4", "text", nullable=True),
    ColumnDefinition("reserve5", "json", nullable=True),
)


def with_reserve_columns(
    columns: list[ColumnDefinition],
) -> list[ColumnDefinition]:
    """在列列表末尾追加 reserve1~5（若尚未声明）。

    企业版表结构演进冻结：禁止改已有列；扩展优先启用本预留列，否则新增整表。
    启用 ``reserve*`` 或新增表后请同步 **agent-runtime** 仓
    ``docs/jiuwenswarm-ee/zh/开发文档/设计文档/企业版数据库表结构.md``。
    """
    names = {col.name for col in columns}
    extra = [col for col in RESERVE_COLUMN_DEFINITIONS if col.name not in names]
    return list(columns) + extra
