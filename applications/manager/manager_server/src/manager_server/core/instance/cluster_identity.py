# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""把 instance_info 的集群身份下发到 Gateway 库的唯一一行。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.manager_config_push import gateway_request
from manager_server.models.instance_models import INSTANCE_INFO_TABLE_DEF

_GATEWAY_PATH = "/api/v1/cluster-identity"


def cluster_identity_body(row: Any) -> dict[str, str]:
    """从 instance_info 行抽出 Gateway cluster_identity 要存的三个字段。"""
    cluster_id = str(getattr(row, "jiuwenclaw_id", "") or "").strip()
    namespace = str(getattr(row, "namespace", "") or "").strip() or "default"
    return {
        "cluster_id": cluster_id,
        "cluster_name": str(getattr(row, "jiuwenclaw_name", "") or "").strip(),
        "namespace": namespace,
    }


async def push_cluster_identity_to_gateway(
    handler: DBHandler,
    jiuwenclaw_id: str,
) -> dict[str, Any]:
    """把该实例的 id、显示名、命名空间 PUT 到 Gateway。"""
    jid = str(jiuwenclaw_id or "").strip()
    if not jid:
        raise ValueError("jiuwenclaw_id is required")
    row = await handler.get(INSTANCE_INFO_TABLE_DEF.table_name, {"jiuwenclaw_id": jid})
    if row is None:
        return {
            "success_flag": True,
            "result": {"synced": False},
            "transport": "http",
        }
    return await gateway_request(
        jid,
        "PUT",
        _GATEWAY_PATH,
        cluster_identity_body(row),
    )
