"""实例 ID（DB 列 ``cluster_id``）校验。

模块名与 ``validate_jiuwenclaw_id`` 暂保留，供路由层（P2）过渡导入；
内部按 ``cluster_id`` 查库。
"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.instance.instance_service import get_instance_row


async def validate_cluster_id(handler: DBHandler, cluster_id: str) -> str:
    """校验并规范化 ``cluster_id``；实例不存在时抛出 ``ValueError``。"""
    normalized = cluster_id.strip()
    if not normalized:
        raise ValueError("cluster_id is required")
    inst = await get_instance_row(handler, normalized)
    if inst is None:
        raise ValueError(f"unknown cluster_id={normalized!r}")
    return normalized


async def validate_jiuwenclaw_id(handler: DBHandler, jiuwenclaw_id: str) -> str:
    """兼容旧名：等价于 ``validate_cluster_id``。"""
    return await validate_cluster_id(handler, jiuwenclaw_id)
