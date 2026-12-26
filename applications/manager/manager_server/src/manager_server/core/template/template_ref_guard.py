"""Agent 模板 ``template_ref`` 引用存在性校验。"""

from __future__ import annotations

from typing import Any

from openjiuwen_runtime.foundation.db.handler import DBHandler

from manager_server.core.template.push_template_to_gateway import (
    TEMPLATE_KIND_SPECS,
    extract_literal_template_ids_from_ref,
)
from manager_server.infrastructure.errors import AppError, ErrorCodes
from manager_server.infrastructure.template_ref import normalize_template_ref

_SLOT_TO_KIND: dict[str, str] = {
    slot: kind
    for kind, spec in TEMPLATE_KIND_SPECS.items()
    for slot in spec.slot_keys
}


def iter_literal_template_refs(template_ref: Any) -> list[tuple[str, str, str]]:
    """返回 ``(slot, kind, template_id)``，忽略运行时映射段和未知槽位。"""
    refs = normalize_template_ref(template_ref) if template_ref else {}
    out: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for slot, raw_list in refs.items():
        kind = _SLOT_TO_KIND.get(str(slot or "").strip())
        if not kind:
            continue
        for raw in raw_list:
            for template_id in extract_literal_template_ids_from_ref(str(raw)):
                key = (slot, template_id)
                if key in seen:
                    continue
                seen.add(key)
                out.append((slot, kind, template_id))
    return out


async def assert_template_refs_exist(handler: DBHandler, template_ref: Any) -> None:
    """``template_ref`` 中的字面量模板必须仍存在，否则拒绝保存。"""
    missing: list[dict[str, str]] = []
    for slot, kind, template_id in iter_literal_template_refs(template_ref):
        spec = TEMPLATE_KIND_SPECS[kind]
        row = await handler.get(spec.table_name, {spec.id_field: template_id})
        if row is None:
            missing.append({"slot": slot, "template_id": template_id})
    if not missing:
        return
    raise AppError(
        ErrorCodes.REFERENCED_TEMPLATE_NOT_FOUND,
        status_code=400,
        slot=missing[0]["slot"],
        template_id=", ".join(dict.fromkeys(item["template_id"] for item in missing)),
        missing=missing,
    )
