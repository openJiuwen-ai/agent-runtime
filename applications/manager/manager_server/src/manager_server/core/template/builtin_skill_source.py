"""管理面预置内置技能源 ``swarmskillhub``。"""

from __future__ import annotations

from typing import Any

from sqlalchemy.exc import IntegrityError

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.source_config_template import (
    _assert_plaza_display_name_unique,
)
from manager_server.infrastructure.logger import get_logger
from manager_server.infrastructure.template_ref import read_template_ref_from_row
from manager_server.infrastructure.utils import new_uuid4, utc_now
from manager_server.models.template_models import (
    AGENT_TEMPLATE_TABLE_DEF,
    SOURCE_CONFIG_TEMPLATE_TABLE_DEF,
)
from manager_server.schemas.template_schemas import (
    AgentTemplateUpdateBody,
    validate_source_entry,
)

_log = get_logger(__name__)

BUILTIN_SKILL_SOURCE_ID = "swarmskillhub"
BUILTIN_SKILL_SOURCE_TEMPLATE_ID = "swarmskillhub"
_SOURCE_TABLE = SOURCE_CONFIG_TEMPLATE_TABLE_DEF.table_name
_AGENT_TABLE = AGENT_TEMPLATE_TABLE_DEF.table_name
_LIST_ALL_CAP = 10_000
_BACKFILL_DONE_KEY = "builtin_skill_source_backfilled"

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
        "options": {"display_name": "SwarmSkillHub"},
        "verify_ssl": True,
        "allow_insecure_http": False,
    }
)


def _source_id_of(row: Any) -> str:
    entry = getattr(row, "source_entry", None)
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("source_id") or "").strip()


def _row_data(row: Any) -> dict[str, Any]:
    data = getattr(row, "data", None)
    return dict(data) if isinstance(data, dict) else {}


async def _list_skill_sources(handler: DBHandler) -> list[Any]:
    return await handler.list_records(
        _SOURCE_TABLE,
        {"kind": "skill"},
        limit=_LIST_ALL_CAP,
        offset=0,
    )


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
    now = utc_now()
    payload = {
        "template_id": BUILTIN_SKILL_SOURCE_TEMPLATE_ID,
        "template_name": "SwarmSkillHub",
        "description": "内置 SwarmSkillHub 技能源",
        "kind": "skill",
        "source_entry": dict(_BUILTIN_SOURCE_ENTRY),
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
        existing_id = await handler.get(
            _SOURCE_TABLE, {"template_id": BUILTIN_SKILL_SOURCE_TEMPLATE_ID}
        )
        if existing_id is not None:
            payload["template_id"] = new_uuid4()
        await handler.create(_SOURCE_TABLE, payload)
    except IntegrityError as exc:
        orig = exc.orig
        errno = orig.args[0] if orig is not None and getattr(orig, "args", None) else None
        pgcode = getattr(orig, "pgcode", None)
        if errno == 1062 or pgcode == "23505":
            _log.warning(
                "builtin skill source seed raced with concurrent creator",
                errno=errno or pgcode,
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


def _append_source_ref(
    template_ref: dict[str, list[str]], source_template_id: str
) -> dict[str, list[str]]:
    refs = dict(template_ref)
    current = list(refs.get("source_config") or [])
    if source_template_id not in current:
        current.append(source_template_id)
    refs["source_config"] = current
    return refs


async def backfill_agent_templates_with_builtin_skill_source(handler: DBHandler) -> None:
    """One-shot: bind the builtin skill source onto existing Agent templates."""
    from manager_server.core.template.agent_template import AgentTemplateService

    row = await find_builtin_skill_source(handler)
    if row is None or not bool(getattr(row, "enabled", True)):
        return
    data = _row_data(row)
    if data.get(_BACKFILL_DONE_KEY):
        return

    source_template_id = str(row.template_id)
    service = AgentTemplateService(handler)
    templates = await handler.list_records(_AGENT_TABLE, {}, limit=_LIST_ALL_CAP, offset=0)
    failed = False
    for template in templates:
        template_id = str(getattr(template, "template_id", "") or "").strip()
        if not template_id:
            continue
        current = read_template_ref_from_row(template)
        next_ref = _append_source_ref(current, source_template_id)
        if next_ref == current:
            continue
        try:
            await service.update(
                template_id,
                AgentTemplateUpdateBody(template_ref=next_ref),
            )
        except Exception as exc:  # noqa: BLE001
            failed = True
            _log.warning(
                "builtin skill source backfill failed",
                template_id=template_id,
                error=str(exc),
            )
    if failed:
        return

    latest = await find_builtin_skill_source(handler)
    if latest is None:
        return
    next_data = _row_data(latest)
    next_data[_BACKFILL_DONE_KEY] = True
    await handler.update(
        _SOURCE_TABLE,
        {"template_id": str(latest.template_id)},
        {"data": next_data, "updated_at": utc_now()},
    )
