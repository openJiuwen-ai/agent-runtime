"""Workspace quota grants written by expansion approvals."""

from __future__ import annotations

import json
import re
from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.infrastructure.common import resolve_order_by
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.utils import iso_datetime, new_uuid4, utc_now
from manager_server.manager_config_push import gateway_request
from manager_server.models.quota_models import (
    WORKSPACE_QUOTA_GRANT_TABLE_DEF,
    WORKSPACE_QUOTA_POLICY_TABLE_DEF,
)
from manager_server.schemas.common_schemas import QUOTA_MAX_BYTES

logger = get_logger(__name__)

_TABLE = WORKSPACE_QUOTA_GRANT_TABLE_DEF.table_name
_POLICY_TABLE = WORKSPACE_QUOTA_POLICY_TABLE_DEF.table_name
_GATEWAY_COLLECTION = "/api/v1/workspace-quota/grants"
_PAGE = 500
_ALLOWED_SORT_FIELDS = frozenset({
    "user_id",
    "group_id",
    "bot_id",
    "limit_bytes",
    "soft_percent",
    "hard_percent",
    "source_order_num",
    "updated_at",
})
_DEFAULT_ORDER_BY: list[tuple[str, bool]] = [("updated_at", True)]
_INT_SORT_FIELDS = frozenset({"limit_bytes", "soft_percent", "hard_percent"})
_TEXT_SORT_FIELDS = frozenset({"user_id", "group_id", "bot_id", "source_order_num"})
_PATCH_FIELDS = frozenset({
    "user_id",
    "group_id",
    "bot_id",
    "limit_bytes",
    "soft_percent",
    "hard_percent",
    "source_order_num",
    "enabled",
})
_PERSONAL_EXPR = re.compile(
    r"^user_id == '((?:\\'|[^'])*)' and "
    r"group_id == '((?:\\'|[^'])*)' and "
    r"bot_id == '((?:\\'|[^'])*)'$"
)


def _g(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def _int_or_default(row: Any, name: str, default: int) -> int:
    value = _g(row, name)
    if value is None:
        return default
    return int(value)


def _enabled(row: Any) -> bool:
    return bool(_g(row, "enabled", True))


def _unescape_expr_value(value: str) -> str:
    return value.replace("\\'", "'")


def parse_personal_match_expr(expr: Any) -> tuple[str, str, str] | None:
    """Parse a personal triple match_expr into (user_id, group_id, bot_id)."""
    raw = expr
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith('"') or text.startswith("["):
            try:
                decoded = json.loads(text)
            except json.JSONDecodeError:
                decoded = text
            raw = decoded
    if isinstance(raw, list):
        if len(raw) != 1:
            return None
        raw = raw[0]
    text = str(raw or "").strip()
    matched = _PERSONAL_EXPR.match(text)
    if matched is None:
        return None
    return (
        _unescape_expr_value(matched.group(1)),
        _unescape_expr_value(matched.group(2)),
        _unescape_expr_value(matched.group(3)),
    )


def _require_percents(soft_percent: int, hard_percent: int) -> None:
    if not (0 <= soft_percent <= 100 and 0 <= hard_percent <= 100):
        raise ValueError("soft_percent and hard_percent must be between 0 and 100")
    if hard_percent <= soft_percent:
        raise ValueError("hard_percent must be greater than soft_percent")


def _require_limit(limit_bytes: int) -> None:
    if limit_bytes == -1 or 0 <= limit_bytes <= QUOTA_MAX_BYTES:
        return
    raise ValueError(f"limit_bytes must be -1 or between 0 and {QUOTA_MAX_BYTES}")


def _normalize_id(value: Any, field: str, *, allow_empty: bool = False) -> str:
    text = str(value or "").strip()
    if not text and not allow_empty:
        raise ValueError(f"{field} is required")
    if len(text) > 64:
        raise ValueError(f"{field} must be at most 64 characters")
    return text


def grant_dict(row: Any) -> dict[str, Any]:
    return {
        "grant_id": _g(row, "grant_id"),
        "cluster_id": _g(row, "cluster_id"),
        "user_id": str(_g(row, "user_id") or ""),
        "group_id": str(_g(row, "group_id") or ""),
        "bot_id": str(_g(row, "bot_id") or ""),
        "limit_bytes": int(_g(row, "limit_bytes")),
        "soft_percent": int(_g(row, "soft_percent", 80)),
        "hard_percent": int(_g(row, "hard_percent", 100)),
        "source_order_num": str(_g(row, "source_order_num") or ""),
        "locked": True,
        "enabled": _enabled(row),
        "created_at": iso_datetime(_g(row, "created_at")),
        "created_by": _g(row, "created_by"),
        "updated_at": iso_datetime(_g(row, "updated_at")),
        "updated_by": _g(row, "updated_by"),
    }


def gateway_body(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "grant_id": row["grant_id"],
        "user_id": row["user_id"],
        "group_id": row["group_id"],
        "bot_id": row["bot_id"],
        "limit_bytes": row["limit_bytes"],
        "soft_percent": row["soft_percent"],
        "hard_percent": row["hard_percent"],
        "source_order_num": row["source_order_num"],
        "enabled": row["enabled"],
    }


def gateway_upsert_request(row: Any) -> tuple[str, dict[str, Any]]:
    return _GATEWAY_COLLECTION, gateway_body(grant_dict(row))


def new_grant_id() -> str:
    return f"qp_{new_uuid4().replace('-', '')}"


def _matches_search(row: Any, query: str) -> bool:
    needle = query.strip().lower()
    if not needle:
        return True
    fields = [
        str(_g(row, "user_id") or ""),
        str(_g(row, "group_id") or ""),
        str(_g(row, "bot_id") or ""),
        str(_g(row, "source_order_num") or ""),
        str(_g(row, "limit_bytes", "")),
        str(_g(row, "soft_percent", "")),
        str(_g(row, "hard_percent", "")),
    ]
    return any(needle in field.lower() for field in fields)


def _sort_value(field: str, row: Any) -> Any:
    if field in _TEXT_SORT_FIELDS:
        return str(_g(row, field) or "").lower()
    if field == "updated_at":
        value = _g(row, "updated_at")
        if value is None:
            return ""
        iso = getattr(value, "isoformat", None)
        return iso() if callable(iso) else str(value)
    if field in _INT_SORT_FIELDS:
        try:
            return int(_g(row, field, 0) or 0)
        except (TypeError, ValueError):
            return 0
    return ""


def _sort_rows(rows: list[Any], sort_by: str | None, sort_order: str | None) -> None:
    order_by = resolve_order_by(
        sort_by,
        sort_order,
        allowed_sort_fields=_ALLOWED_SORT_FIELDS,
        default_order_by=_DEFAULT_ORDER_BY,
    )
    field, is_desc = order_by[0]

    def key(row: Any) -> tuple[Any, str]:
        return (_sort_value(field, row), str(_g(row, "grant_id") or ""))

    rows.sort(key=key, reverse=is_desc)


class WorkspaceQuotaGrantService:
    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def list_grants(
        self,
        *,
        cluster_id: str,
        grant_id: str | None = None,
        user_id: str | None = None,
        group_id: str | None = None,
        bot_id: str | None = None,
        enabled: bool | None = None,
        search: str | None = None,
        sort_by: str | None = None,
        sort_order: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        filters: dict[str, Any] = {"cluster_id": cluster_id.strip()}
        gid = (grant_id or "").strip()
        if gid:
            filters["grant_id"] = gid
        uid = (user_id or "").strip()
        if uid:
            filters["user_id"] = uid
        if group_id is not None:
            filters["group_id"] = str(group_id)
        bid = (bot_id or "").strip()
        if bid:
            filters["bot_id"] = bid
        if enabled is not None:
            filters["enabled"] = enabled
        rows = await self._list_all(filters)
        search_query = (search or "").strip()
        if search_query:
            rows = [row for row in rows if _matches_search(row, search_query)]
        _sort_rows(rows, sort_by, sort_order)
        page = max(int(page or 1), 1)
        page_size = min(max(int(page_size or 20), 1), 200)
        total = len(rows)
        offset = (page - 1) * page_size
        page_rows = rows[offset:offset + page_size]
        return {
            "items": [grant_dict(row) for row in page_rows],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    async def get(self, grant_id: str, *, cluster_id: str | None = None) -> dict[str, Any] | None:
        gid = grant_id.strip()
        if not gid:
            return None
        row = await self._handler.get(_TABLE, {"grant_id": gid})
        if row is None:
            return None
        if cluster_id is not None and str(_g(row, "cluster_id") or "") != cluster_id.strip():
            return None
        return grant_dict(row)

    async def find_by_triple(
        self,
        *,
        cluster_id: str,
        user_id: str,
        group_id: str,
        bot_id: str,
        enabled_only: bool = False,
    ) -> Any | None:
        filters: dict[str, Any] = {
            "cluster_id": cluster_id.strip(),
            "user_id": user_id,
            "group_id": group_id,
            "bot_id": bot_id,
        }
        if enabled_only:
            filters["enabled"] = True
        rows = await self._list_all(filters)
        return rows[0] if rows else None

    async def list_enabled(self, *, cluster_id: str) -> list[Any]:
        cid = cluster_id.strip()
        if not cid:
            return []
        return await self._list_all({"cluster_id": cid, "enabled": True})

    async def upsert_from_approval(
        self,
        *,
        cluster_id: str,
        user_id: str,
        group_id: str,
        bot_id: str,
        limit_bytes: int,
        source_order_num: str,
        actor_id: str | None = None,
        grant_id: str | None = None,
        soft_percent: int = 80,
        hard_percent: int = 100,
    ) -> dict[str, Any]:
        cid = cluster_id.strip()
        uid = _normalize_id(user_id, "user_id")
        gid = _normalize_id(group_id, "group_id", allow_empty=True)
        bid = _normalize_id(bot_id, "bot_id")
        order_num = _normalize_id(source_order_num, "source_order_num")
        _require_limit(int(limit_bytes))
        _require_percents(int(soft_percent), int(hard_percent))
        existing = await self.find_by_triple(
            cluster_id=cid, user_id=uid, group_id=gid, bot_id=bid,
        )
        now = utc_now()
        if existing is not None:
            current_id = str(_g(existing, "grant_id"))
            updated = await self._handler.update(
                _TABLE,
                {"grant_id": current_id},
                {
                    "limit_bytes": int(limit_bytes),
                    "soft_percent": int(soft_percent),
                    "hard_percent": int(hard_percent),
                    "source_order_num": order_num,
                    "enabled": True,
                    "updated_at": now,
                    "updated_by": actor_id,
                },
            )
            if updated is None:
                raise ValueError("failed to update workspace quota grant")
            return grant_dict(updated)
        row = {
            "cluster_id": cid,
            "grant_id": (grant_id or new_grant_id()).strip(),
            "user_id": uid,
            "group_id": gid,
            "bot_id": bid,
            "limit_bytes": int(limit_bytes),
            "soft_percent": int(soft_percent),
            "hard_percent": int(hard_percent),
            "source_order_num": order_num,
            "enabled": True,
            "created_at": now,
            "created_by": actor_id,
            "updated_at": now,
            "updated_by": actor_id,
        }
        created = await self._handler.create(_TABLE, row)
        if created is None:
            raise ValueError("failed to create workspace quota grant")
        return grant_dict(created)

    async def update(
        self,
        grant_id: str,
        changes: dict[str, Any],
        *,
        cluster_id: str | None = None,
        actor_id: str | None = None,
    ) -> dict[str, Any] | None:
        gid = grant_id.strip()
        existing = await self._handler.get(_TABLE, {"grant_id": gid})
        if existing is None:
            return None
        if cluster_id is not None and str(_g(existing, "cluster_id") or "") != cluster_id.strip():
            return None
        unknown = sorted(set(changes) - _PATCH_FIELDS)
        if unknown:
            raise ValueError(f"unsupported grant fields: {', '.join(unknown)}")
        if not changes:
            raise ValueError("at least one field is required")
        merged = grant_dict(existing)
        if "user_id" in changes:
            merged["user_id"] = _normalize_id(changes["user_id"], "user_id")
        if "group_id" in changes:
            merged["group_id"] = _normalize_id(changes["group_id"], "group_id", allow_empty=True)
        if "bot_id" in changes:
            merged["bot_id"] = _normalize_id(changes["bot_id"], "bot_id")
        if "limit_bytes" in changes:
            merged["limit_bytes"] = int(changes["limit_bytes"])
            _require_limit(merged["limit_bytes"])
        if "soft_percent" in changes:
            merged["soft_percent"] = int(changes["soft_percent"])
        if "hard_percent" in changes:
            merged["hard_percent"] = int(changes["hard_percent"])
        if "source_order_num" in changes:
            merged["source_order_num"] = _normalize_id(
                changes["source_order_num"], "source_order_num",
            )
        if "enabled" in changes:
            merged["enabled"] = bool(changes["enabled"])
        _require_percents(merged["soft_percent"], merged["hard_percent"])
        conflict = await self.find_by_triple(
            cluster_id=merged["cluster_id"],
            user_id=merged["user_id"],
            group_id=merged["group_id"],
            bot_id=merged["bot_id"],
        )
        if conflict is not None and str(_g(conflict, "grant_id")) != gid:
            raise ValueError("grant already exists for this user, group and bot")
        now = utc_now()
        updated = await self._handler.update(
            _TABLE,
            {"grant_id": gid},
            {
                "user_id": merged["user_id"],
                "group_id": merged["group_id"],
                "bot_id": merged["bot_id"],
                "limit_bytes": merged["limit_bytes"],
                "soft_percent": merged["soft_percent"],
                "hard_percent": merged["hard_percent"],
                "source_order_num": merged["source_order_num"],
                "enabled": merged["enabled"],
                "updated_at": now,
                "updated_by": actor_id,
            },
        )
        if updated is None:
            raise ValueError("failed to update workspace quota grant")
        return grant_dict(updated)

    async def delete(self, grant_id: str, *, cluster_id: str | None = None) -> dict[str, Any]:
        gid = grant_id.strip()
        existing = await self._handler.get(_TABLE, {"grant_id": gid})
        if existing is None:
            raise ValueError("workspace quota grant not found")
        if cluster_id is not None and str(_g(existing, "cluster_id") or "") != cluster_id.strip():
            raise ValueError("workspace quota grant not found")
        deleted = await self._handler.delete(_TABLE, {"grant_id": gid})
        if not deleted:
            raise ValueError("failed to delete workspace quota grant")
        return grant_dict(existing)

    async def push_upsert(self, cluster_id: str, grant: dict[str, Any]) -> Any:
        return await gateway_request(
            cluster_id, "PUT", _GATEWAY_COLLECTION, gateway_body(grant),
        )

    async def push_delete(self, cluster_id: str, grant_id: str) -> Any:
        return await gateway_request(
            cluster_id,
            "DELETE",
            f"{_GATEWAY_COLLECTION}/{grant_id}",
            {},
        )

    async def _list_all(self, filters: dict[str, Any]) -> list[Any]:
        rows: list[Any] = []
        offset = 0
        while True:
            batch = await self._handler.list_records(
                _TABLE, filters or None, limit=_PAGE, offset=offset,
            )
            rows.extend(batch)
            if len(batch) < _PAGE:
                return rows
            offset += _PAGE


async def _list_all_rows(
    handler: DBHandler,
    table: str,
    *,
    order_by: list[tuple[str, bool]],
) -> list[Any]:
    rows: list[Any] = []
    offset = 0
    while True:
        batch = await handler.list_records(
            table, {}, limit=_PAGE, offset=offset, order_by=order_by,
        )
        rows.extend(batch)
        if len(batch) < _PAGE:
            return rows
        offset += _PAGE


def _is_leftover_approval(row: Any) -> bool:
    source = str(_g(row, "source") or "").strip().lower()
    order_num = str(_g(row, "source_order_num") or "").strip()
    return source == "approval" or bool(order_num)


def _grant_indexes(
    rows: list[Any],
) -> tuple[set[str], set[tuple[str, str, str, str]]]:
    grant_ids: set[str] = set()
    triples: set[tuple[str, str, str, str]] = set()
    for row in rows:
        grant_id = str(_g(row, "grant_id") or "").strip()
        if grant_id:
            grant_ids.add(grant_id)
        triples.add((
            str(_g(row, "cluster_id") or ""),
            str(_g(row, "user_id") or ""),
            str(_g(row, "group_id") or ""),
            str(_g(row, "bot_id") or ""),
        ))
    return grant_ids, triples


async def _migrate_one_row(
    handler: DBHandler,
    row: Any,
    *,
    grant_ids: set[str],
    triples: set[tuple[str, str, str, str]],
) -> bool:
    if not _is_leftover_approval(row):
        return False
    triple = parse_personal_match_expr(_g(row, "match_expr"))
    if triple is None:
        logger.warning(
            "skip grant migration policy_id=%s: match_expr is not a personal triple",
            _g(row, "policy_id"),
        )
        return False
    user_id, group_id, bot_id = triple
    grant_id = str(_g(row, "policy_id") or "").strip()
    cluster_id = str(_g(row, "cluster_id") or "").strip()
    if not grant_id or not cluster_id:
        return False
    order_num = str(_g(row, "source_order_num") or "").strip()
    key = (cluster_id, user_id, group_id, bot_id)
    if grant_id not in grant_ids and key not in triples:
        now = utc_now()
        await handler.create(
            _TABLE,
            {
                "cluster_id": cluster_id,
                "grant_id": grant_id,
                "user_id": user_id,
                "group_id": group_id,
                "bot_id": bot_id,
                "limit_bytes": _int_or_default(row, "limit_bytes", 0),
                "soft_percent": _int_or_default(row, "soft_percent", 80),
                "hard_percent": _int_or_default(row, "hard_percent", 100),
                "source_order_num": order_num or grant_id,
                "enabled": _enabled(row),
                "created_at": _g(row, "created_at") or now,
                "created_by": _g(row, "created_by"),
                "updated_at": _g(row, "updated_at") or now,
                "updated_by": _g(row, "updated_by"),
            },
        )
        grant_ids.add(grant_id)
        triples.add(key)
    await handler.delete(_POLICY_TABLE, {"policy_id": grant_id})
    return True


async def migrate_approval_policies_to_grants(handler: DBHandler) -> int:
    """Move leftover approval-sourced policy rows into the grant table."""
    try:
        policy_rows = await _list_all_rows(
            handler, _POLICY_TABLE, order_by=[("id", True)],
        )
        leftovers = [row for row in policy_rows if _is_leftover_approval(row)]
        if not leftovers:
            return 0
        grant_ids, triples = _grant_indexes(
            await _list_all_rows(handler, _TABLE, order_by=[("id", True)]),
        )
    except Exception:
        logger.warning(
            "workspace quota grant migration skipped: failed to list quota rows",
            exc_info=True,
        )
        return 0

    moved = 0
    for row in leftovers:
        try:
            if await _migrate_one_row(
                handler, row, grant_ids=grant_ids, triples=triples,
            ):
                moved += 1
        except Exception:
            logger.warning(
                "skip grant migration policy_id=%s",
                _g(row, "policy_id"),
                exc_info=True,
            )
    if moved:
        logger.info("migrated %s approval quota policies into workspace_quota_grant", moved)
    return moved
