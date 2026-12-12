"""Team swarmflow 策略：先推 Gateway 再写 Manager（与团队配额同一推送顺序）。"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.infrastructure.match_expr import validate_match_expr
from manager_server.infrastructure.utils import new_uuid4, utc_now
from manager_server.manager_config_push import gateway_request
from manager_server.models.quota_models import TEAM_SWARMFLOW_POLICY_TABLE_DEF
from manager_server.schemas.template_schemas import SwarmflowConfig

_TABLE = TEAM_SWARMFLOW_POLICY_TABLE_DEF.table_name
_GATEWAY = "/api/v1/team-swarmflow/policies"


def _g(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _effective_agent_caps(old: Any) -> tuple[int, int] | None:
    """存量行 swarmflow 按当前 schema 归一化后的 Agent 上限对；无存量或形态非法时 None。"""
    if not isinstance(old, dict) or not old:
        return None
    try:
        normalized = SwarmflowConfig.model_validate(old)
    except ValidationError:
        return None
    return normalized.agents_per_run, normalized.max_agents_total


def _validate_agent_caps_against_legacy(payload: dict[str, Any] | None, existing: Any) -> None:
    """单工作流 Agent 上限 ≤ 总量硬上限仅在本次实际修改这两项时强制。

    存量行可能保存旧 schema 允许的越界组合；启用开关、无关字段编辑会把原
    dict 原样回传，此时放行以免历史数据卡死运维操作，两项值保持不变。
    """
    if payload is None:
        return
    new_caps = (payload.get("agents_per_run"), payload.get("max_agents_total"))
    if not (isinstance(new_caps[0], int) and isinstance(new_caps[1], int)):
        return
    old_caps = _effective_agent_caps(_g(existing, "swarmflow")) if existing is not None else None
    if new_caps == old_caps:
        return
    if new_caps[0] > new_caps[1]:
        raise ValueError("agents_per_run must not exceed max_agents_total")


def _policy_dict(row: Any) -> dict[str, Any]:
    swarmflow = _g(row, "swarmflow")
    return {
        "cluster_id": _g(row, "cluster_id"),
        "policy_id": _g(row, "policy_id"),
        "policy_name": _g(row, "policy_name"),
        "policy_desc": _g(row, "policy_desc"),
        "match_expr": _g(row, "match_expr"),
        "priority": int(_g(row, "priority", 0) or 0),
        "swarmflow": swarmflow if isinstance(swarmflow, dict) else None,
        "source": _g(row, "source") or "manual",
        "enabled": bool(_g(row, "enabled", True)),
        "created_at": _g(row, "created_at"),
        "updated_at": _g(row, "updated_at"),
    }


def _gateway_body(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "policy_id": row["policy_id"],
        "policy_name": row["policy_name"],
        "policy_desc": row.get("policy_desc"),
        "match_expr": row.get("match_expr") if row.get("match_expr") is not None else [],
        "priority": int(row.get("priority") or 0),
        "swarmflow": row.get("swarmflow") if isinstance(row.get("swarmflow"), dict) else None,
        "source": row.get("source") or "manual",
        "enabled": bool(row.get("enabled", True)),
    }


def gateway_upsert_request(row: Any) -> tuple[str, dict[str, Any]]:
    """Return the Gateway path and upsert payload for a stored policy."""
    return _GATEWAY, _gateway_body(_policy_dict(row))


class TeamSwarmflowPolicyService:
    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def list_policies(self, *, cluster_id: str) -> dict[str, Any]:
        cid = cluster_id.strip()
        rows = await self._handler.list_records(_TABLE, {"cluster_id": cid}, limit=500, offset=0)
        items = [_policy_dict(r) for r in rows]
        items.sort(key=lambda r: int(r.get("priority") or 0), reverse=True)
        return {"items": items, "total": len(items)}

    async def upsert(
        self,
        *,
        cluster_id: str,
        policy_id: str | None = None,
        policy_name: str = "team-swarmflow",
        policy_desc: str | None = None,
        match_expr: Any = None,
        priority: int = 0,
        swarmflow: dict[str, Any] | None = None,
        enabled: bool = True,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        cid = cluster_id.strip()
        if not cid:
            raise ValueError("cluster_id is required")
        expr = validate_match_expr(match_expr)
        payload = swarmflow if isinstance(swarmflow, dict) and swarmflow else None
        pid = (policy_id or "").strip() or new_uuid4()
        now = utc_now()
        existing = await self._handler.get(_TABLE, {"policy_id": pid})
        if existing is not None and str(_g(existing, "cluster_id") or "") != cid:
            raise ValueError("policy does not belong to this cluster")
        _validate_agent_caps_against_legacy(payload, existing)
        row = {
            "cluster_id": cid,
            "policy_id": pid,
            "policy_name": (policy_name or "team-swarmflow").strip() or "team-swarmflow",
            "policy_desc": (policy_desc or "").strip() or None,
            "match_expr": expr,
            "priority": int(priority),
            "swarmflow": payload,
            "source": "manual",
            "enabled": bool(enabled),
            "updated_at": now,
            "updated_by": actor_id,
        }
        try:
            await gateway_request(cid, "PUT", _GATEWAY, _gateway_body(row))
        except Exception as exc:
            raise ValueError(f"failed to sync to gateway: {exc}") from exc
        if existing is None:
            row["created_at"] = now
            row["created_by"] = actor_id
            created = await self._handler.create(_TABLE, row)
            if created is None:
                raise ValueError("failed to create team swarmflow policy")
            return _policy_dict(created)
        updated = await self._handler.update(_TABLE, {"policy_id": pid}, row)
        return _policy_dict(updated or {**dict(existing), **row})

    async def delete(self, policy_id: str, *, cluster_id: str) -> None:
        pid = policy_id.strip()
        existing = await self._handler.get(_TABLE, {"policy_id": pid})
        if existing is None:
            return
        if str(_g(existing, "cluster_id") or "") != cluster_id.strip():
            raise ValueError("policy not found")
        try:
            await gateway_request(
                cluster_id.strip(),
                "DELETE",
                f"{_GATEWAY}/{pid}",
                {},
            )
        except Exception as exc:
            raise ValueError(f"failed to sync to gateway: {exc}") from exc
        await self._handler.delete(_TABLE, {"policy_id": pid})
