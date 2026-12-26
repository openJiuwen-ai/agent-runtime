"""Team 配额策略：先推 Gateway 再写 Manager。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.infrastructure.match_expr import validate_match_expr
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.utils import new_uuid4, utc_now
from manager_server.manager_config_push import gateway_request
from manager_server.models.quota_models import TEAM_QUOTA_POLICY_TABLE_DEF
from manager_server.schemas.common_schemas import INT32_MAX

_TABLE = TEAM_QUOTA_POLICY_TABLE_DEF.table_name
_GATEWAY = "/api/v1/team-quota/policies"
logger = get_logger(__name__)


def _g(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _normalize_limit(raw: Any, *, org: bool = False) -> int:
    """Preserve missing/legacy zero; corrupt X/Y fail closed, unlike Z."""
    if raw is None or raw == "":
        return INT32_MAX
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        if org:
            return INT32_MAX
        logger.warning("Invalid team quota X/Y limit %r; using 1", raw)
        return 1
    if value == 0:
        return INT32_MAX
    if value < 0:
        if org:
            return INT32_MAX
        logger.warning("Negative team quota X/Y limit %r; using 1", raw)
        return 1
    return min(value, INT32_MAX)


def _policy_dict(row: Any) -> dict[str, Any]:
    return {
        "cluster_id": _g(row, "cluster_id"),
        "policy_id": _g(row, "policy_id"),
        "policy_name": _g(row, "policy_name"),
        "policy_desc": _g(row, "policy_desc"),
        "match_expr": _g(row, "match_expr"),
        "priority": int(_g(row, "priority", 0) or 0),
        "max_teams_per_user": _normalize_limit(_g(row, "max_teams_per_user")),
        "max_teammates_per_team": _normalize_limit(_g(row, "max_teammates_per_team")),
        "max_teams_per_org": _normalize_limit(_g(row, "max_teams_per_org"), org=True),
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
        "max_teams_per_user": int(row["max_teams_per_user"]),
        "max_teammates_per_team": int(row["max_teammates_per_team"]),
        "max_teams_per_org": int(row["max_teams_per_org"]),
        "source": row.get("source") or "manual",
        "enabled": bool(row.get("enabled", True)),
    }


def gateway_upsert_request(row: Any) -> tuple[str, dict[str, Any]]:
    """Return the Gateway path and upsert payload for a stored policy."""
    return _GATEWAY, _gateway_body(_policy_dict(row))


class TeamQuotaPolicyService:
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
        policy_name: str = "team-quota",
        policy_desc: str | None = None,
        match_expr: Any = None,
        priority: int = 0,
        max_teams_per_user: int = INT32_MAX,
        max_teammates_per_team: int = INT32_MAX,
        max_teams_per_org: int = INT32_MAX,
        enabled: bool = True,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        cid = cluster_id.strip()
        if not cid:
            raise ValueError("cluster_id is required")

        # Reject X/Y zero; normalize legacy Z zero before pushing or saving.
        def parse_limit(name: str, raw: Any) -> int:
            try:
                return int(raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{name} must be an integer") from exc

        x_raw = parse_limit("max_teams_per_user", max_teams_per_user)
        y_raw = parse_limit("max_teammates_per_team", max_teammates_per_team)
        z_raw = parse_limit("max_teams_per_org", max_teams_per_org)
        for name, value in (
            ("max_teams_per_user", x_raw),
            ("max_teammates_per_team", y_raw),
        ):
            if value < 1 or value > INT32_MAX:
                raise ValueError(f"{name} must be between 1 and INT32_MAX")
        if z_raw < 0 or z_raw > INT32_MAX:
            raise ValueError("max_teams_per_org must be between 0 and INT32_MAX")
        x = x_raw
        y = y_raw
        z = INT32_MAX if z_raw == 0 else z_raw
        expr = validate_match_expr(match_expr)
        pid = (policy_id or "").strip() or new_uuid4()
        now = utc_now()
        existing = await self._handler.get(_TABLE, {"policy_id": pid})
        row = {
            "cluster_id": cid,
            "policy_id": pid,
            "policy_name": (policy_name or "team-quota").strip() or "team-quota",
            "policy_desc": (policy_desc or "").strip() or None,
            "match_expr": expr,
            "priority": int(priority),
            "max_teams_per_user": x,
            "max_teammates_per_team": y,
            "max_teams_per_org": z,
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
                raise ValueError("failed to create team quota policy")
            return _policy_dict(created)
        if str(_g(existing, "cluster_id") or "") != cid:
            raise ValueError("policy does not belong to this cluster")
        updated = await self._handler.update(_TABLE, {"policy_id": pid}, row)
        return _policy_dict(updated or {**dict(existing), **row})

    async def delete(self, policy_id: str, *, cluster_id: str) -> None:
        pid = policy_id.strip()
        existing = await self._handler.get(_TABLE, {"policy_id": pid})
        if existing is None:
            raise ValueError("policy not found")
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

    async def list_usage(self, *, cluster_id: str) -> dict[str, Any]:
        cid = cluster_id.strip()
        try:
            data = await gateway_request(cid, "GET", "/api/v1/team-quota/usage", None)
        except Exception as exc:
            raise ValueError(f"failed to read gateway usage: {exc}") from exc
        inner = data.get("result") if isinstance(data, dict) else None
        if isinstance(inner, dict) and "items" in inner:
            return inner
        return {"items": [], "count": 0}
