"""管理面预置内置技能源 ``swarmskillhub``。"""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy.exc import IntegrityError

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.source_config_template import (
    _assert_plaza_display_name_unique,
    _display_name_key,
    effective_plaza_display_name,
)
from manager_server.infrastructure.db_errors import is_unique_violation
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.utils import new_uuid4, utc_now
from manager_server.models.template_models import SOURCE_CONFIG_TEMPLATE_TABLE_DEF
from manager_server.schemas.template_schemas import validate_source_entry

_log = get_logger(__name__)

BUILTIN_SKILL_SOURCE_ID = "swarmskillhub"
BUILTIN_SKILL_SOURCE_TEMPLATE_ID = "swarmskillhub"
_SOURCE_TABLE = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
_LIST_ALL_CAP = 10_000
_BUILTIN_DISPLAY_NAME = "SwarmSkillHub"
_DISPLAY_NAME_CANDIDATE_LIMIT = 100

_BUILTIN_SOURCE_ENTRY = validate_source_entry(
    {
        "source_id": BUILTIN_SKILL_SOURCE_ID,
        "provider_type": "swarmskillhub",
        "enabled": True,
        "priority": 100,
        "endpoint_ref": "https://swarmskills.openjiuwen.com",
        "capabilities": ["search", "check_updates", "get_artifact"],
        "download_policy": {
            "allowed_hosts": [
                "swarmskills.openjiuwen.com",
                "openjiuwen-market.obs.*.myhuaweicloud.com",
            ]
        },
        "options": {"display_name": _BUILTIN_DISPLAY_NAME},
        "verify_ssl": True,
        "allow_insecure_http": False,
    }
)


def _source_id_of(row: Any) -> str:
    entry = getattr(row, "source_entry", None)
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("source_id") or "").strip()


def _builtin_source_entry(display_name: str) -> dict[str, Any]:
    entry = copy.deepcopy(_BUILTIN_SOURCE_ENTRY)
    options = dict(entry.get("options") or {})
    options["display_name"] = display_name
    entry["options"] = options
    return validate_source_entry(entry)


def _builtin_display_name_candidates() -> list[str]:
    names = [_BUILTIN_DISPLAY_NAME, f"{_BUILTIN_DISPLAY_NAME} (内置)"]
    for index in range(2, _DISPLAY_NAME_CANDIDATE_LIMIT + 1):
        names.append(f"{_BUILTIN_DISPLAY_NAME} (内置 {index})")
    return names


async def _list_skill_sources(handler: DBHandler) -> list[Any]:
    return await handler.list_records(
        _SOURCE_TABLE,
        {"kind": "skill"},
        limit=_LIST_ALL_CAP,
        offset=0,
    )


async def _used_enabled_skill_display_names(handler: DBHandler) -> set[str]:
    used: set[str] = set()
    rows = await handler.list_records(
        _SOURCE_TABLE,
        {"kind": "skill", "enabled": True},
        limit=_LIST_ALL_CAP,
        offset=0,
    )
    for row in rows:
        name = effective_plaza_display_name(
            getattr(row, "source_entry", None),
            kind="skill",
        )
        key = _display_name_key(name)
        if key:
            used.add(key)
    return used


async def _pick_builtin_display_name(handler: DBHandler) -> str | None:
    used = await _used_enabled_skill_display_names(handler)
    for name in _builtin_display_name_candidates():
        if _display_name_key(name) not in used:
            return name
    return None


async def find_builtin_skill_source(handler: DBHandler) -> Any | None:
    """Return the skill source template for ``swarmskillhub``, preferring enabled rows."""
    matched = [
        row
        for row in await _list_skill_sources(handler)
        if _source_id_of(row) == BUILTIN_SKILL_SOURCE_ID
    ]
    if not matched:
        return None
    enabled = [row for row in matched if bool(getattr(row, "enabled", True))]
    pool = enabled or matched
    for row in pool:
        if str(getattr(row, "template_id", "") or "") == BUILTIN_SKILL_SOURCE_TEMPLATE_ID:
            return row
    return pool[0]


async def _insert_builtin_skill_source(handler: DBHandler) -> None:
    display_name = await _pick_builtin_display_name(handler)
    if display_name is None:
        _log.warning("skip builtin skill source seed: no available plaza display name")
        return
    if display_name != _BUILTIN_DISPLAY_NAME:
        _log.warning(
            "builtin skill source display name occupied, using fallback",
            display_name=display_name,
        )
    now = utc_now()
    payload = {
        "template_id": BUILTIN_SKILL_SOURCE_TEMPLATE_ID,
        "template_name": "SwarmSkillHub",
        "description": "内置 SwarmSkillHub 技能源",
        "kind": "skill",
        "source_entry": _builtin_source_entry(display_name),
        "enabled": True,
        "data": {"builtin": True},
        "created_at": now,
        "updated_at": now,
    }
    try:
        await _assert_plaza_display_name_unique(
            handler,
            kind="skill",
            source_entry=payload["source_entry"],
            enabled=True,
        )
        existing_row = await handler.get(
            _SOURCE_TABLE, {"template_id": BUILTIN_SKILL_SOURCE_TEMPLATE_ID}
        )
        if existing_row is not None:
            # Concurrent seed may have inserted the builtin source after the
            # outer find. Re-check by source_id before minting a second row.
            if await find_builtin_skill_source(handler) is not None:
                _log.warning(
                    "builtin skill source seed raced with concurrent creator",
                    template_id=str(getattr(existing_row, "template_id", "") or ""),
                )
                return
            payload["template_id"] = new_uuid4()
        await handler.create(_SOURCE_TABLE, payload)
    except IntegrityError as exc:
        if is_unique_violation(exc):
            _log.warning(
                "builtin skill source seed raced with concurrent creator",
                error=str(exc.orig or exc),
            )
            return
        raise
    except ValueError as exc:
        _log.warning("skip builtin skill source seed: %s", exc)


async def seed_builtin_skill_source(handler: DBHandler) -> None:
    """Idempotently create the builtin SwarmSkillHub skill source template."""
    if await find_builtin_skill_source(handler) is not None:
        return
    await _insert_builtin_skill_source(handler)
