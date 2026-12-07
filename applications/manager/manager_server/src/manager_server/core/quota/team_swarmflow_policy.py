"""Team swarmflow 策略：先推 Gateway 再写 Manager（与团队配额同一推送顺序）。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.infrastructure.match_expr import validate_match_expr
from manager_server.infrastructure.utils import new_uuid4, utc_now
from manager_server.manager_config_push import gateway_request
from manager_server.models.quota_models import TEAM_SWARMFLOW_POLICY_TABLE_DEF

_TABLE = TEAM_SWARMFLOW_POLICY_TABLE_DEF.table_name
_GATEWAY = "/api/v1/team-swarmflow/policies"


def _g(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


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
