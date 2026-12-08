"""Standalone Manager catalog and identity XLSX import/export adapters.

The sheets intentionally reuse the cluster workbook schema.  Catalog imports
are snapshots: exported business IDs are retained so Agent template references
remain valid after a round trip.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.sqlalchemy_handler import SQLAlchemyHandler
from sqlalchemy import insert

from manager_server.core.template.push_template_to_gateway import (
    slot_template_pairs_from_template_ref,
)
from manager_server.core.template.compressor_model_resolver import (
    extract_react_model_template_ids,
)
from manager_server.infrastructure.logger import get_logger

from .cluster import (
    _IMPORT_ORDER,
    _INLINE_LIST_FIELDS,
    _SHEET_ORDER,
    _SLOT_TABLE,
    DEF_BY_TABLE,
    SPEC_BY_TABLE,
    _coerce_scalar,
    _columns,
    _dependency_actions,
    _identity_actions,
    _identity_request,
    _list,
    _manager_actions,
    _merge_special_rows,
    _object_id,
    _parse_leaf,
    _prepare_insert,
    _row_dict,
    _set_path,
    _sheet_map,
    _special_sheets,
    _table_sheet,
    _unique_filters,
    _validate_import_rows,
)
from .registry import ImportExportContext, SheetData, WorkbookData, adapter_registry
from .roles import (
    apply_role_rows,
    collect_roles_by_ids,
    decode_role_sheets,
    role_preflight_actions,
)
from .workbook import SENSITIVE_REDACTED

logger = get_logger(__name__)

_EXTRA_HEADERS = ["object_type", "object_id", "field_path", "value_type", "value"]
_USER_HEADERS = [
    "user_id",
    "username",
    "identity_provider",
    "display_name",
    "status",
    "initial_password",
]
_ORG_HEADERS = ["group_id", "display_name", "status"]
_BLOCKING_ACTIONS = {"conflict", "missing_dependency", "missing_sensitive_value"}


@dataclass(frozen=True, slots=True)
class CatalogKind:
    resource_type: str
    primary_table: str
    label: str
    allowed_tables: tuple[str, ...]
    source_kind: str | None = None


_SIMPLE_KINDS = (
    CatalogKind("model", "model_template", "Model", ("model_template",)),
    CatalogKind("embedding", "embedding_template", "EmbeddingModel", ("embedding_template",)),
    CatalogKind("skill", "skill_prebuilt_template", "PrebuiltSkill", ("skill_prebuilt_template",)),
    CatalogKind(
        "expert-package",
        "expert_package_template",
        "ExpertPackage",
        ("expert_package_template",),
    ),
    CatalogKind("guardrail", "permissions_template", "SafetyGuardrail", ("permissions_template",)),
    CatalogKind(
        "execution-guard", "execution_guard_template", "ExecutionGuard", ("execution_guard_template",)
    ),
    CatalogKind(
        "advanced-config", "advanced_config_template", "AdvancedConfig", ("advanced_config_template",)
    ),
    CatalogKind("source-config", "source_config_template", "SourceConfig", ("source_config_template",)),
    CatalogKind(
        "skill-source", "source_config_template", "SkillSource",
        ("source_config_template",), source_kind="skill",
    ),
    CatalogKind(
        "connector-source", "source_config_template", "ConnectorSource",
        ("source_config_template",), source_kind="connector",
    ),
    CatalogKind(
        "plugin-source", "source_config_template", "PluginSource",
        ("source_config_template",), source_kind="plugin",
    ),
    CatalogKind(
        "extension", "extension_config_template", "ExtensionConfig", ("extension_config_template",)
    ),
    CatalogKind("mcp", "mcp_template", "MCPConfig", ("mcp_template",)),
    CatalogKind("a2a-agent", "a2a_outbound_template", "A2AAgent", ("a2a_outbound_template",)),
)

_AGENT_DEP_TABLES = tuple(dict.fromkeys((*_SLOT_TABLE.values(), "a2a_outbound_template")))


def _report(resource_type: str, resource_id: str, actions: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for action in actions:
        key = str(action["action"])
        counts[key] = counts.get(key, 0) + 1
    return {
        "resource_type": resource_type,
        "resource_id": resource_id,
        "can_import": not any(item["action"] in _BLOCKING_ACTIONS for item in actions),
        "summary": counts,
        "actions": actions,
    }


def _selection_id(resource_ids: list[str]) -> str:
    return resource_ids[0] if len(resource_ids) == 1 else f"selection-{len(resource_ids)}"


def _extra_sheet(extras: list[dict[str, Any]]) -> SheetData:
    return SheetData(
        "90_ExtraFields",
        _EXTRA_HEADERS,
        extras,
        "Nested configuration leaves; field_path is stable and machine-readable.",
        {
            (index, "value")
            for index, row in enumerate(extras)
            if row.get("value") == SENSITIVE_REDACTED
        },
    )


def _sort_sheets(sheets: list[SheetData]) -> list[SheetData]:
    order = {name: index for index, name in enumerate(_SHEET_ORDER)}
    identity_order = {
        "22_OrganizationMembers": 22,
        "40_Roles": 40,
        "41_RolePermissions": 41,
        "42_RoleAssignments": 42,
    }
    return sorted(sheets, key=lambda item: order.get(item.name, identity_order.get(item.name, 999)))


async def _rows_by_ids(
    handler: DBHandler, table: str, resource_ids: list[str]
) -> list[dict[str, Any]]:
    spec = SPEC_BY_TABLE[table]
    if len(spec.unique) != 1:
        raise ValueError(f"collection export is not supported for {table}")
    key = spec.unique[0]
    rows: list[dict[str, Any]] = []
    for resource_id in resource_ids:
        row = await handler.get(table, {key: resource_id})
        if row is None:
            raise LookupError(f"{table} not found: {resource_id}")
        rows.append(_row_dict(row, spec.table_def))
    return rows


def _manager_workbook(
    *,
    resource_type: str,
    resource_ids: list[str],
    label: str,
    rows_by_table: dict[str, list[dict[str, Any]]],
    tables: tuple[str, ...],
) -> WorkbookData:
    extras: list[dict[str, Any]] = []
    sheets = [
        _table_sheet(SPEC_BY_TABLE[table], rows_by_table.get(table, []), extras) for table in tables
    ]
    special = {sheet.name: sheet for sheet in _special_sheets(rows_by_table)}
    if "agent_template" in tables:
        sheets.append(special["11_AgentTemplateRefs"])
    if "a2a_access_policy_template" in tables:
        sheets.append(special["21_A2APolicyMembers"])
    sheets.append(_extra_sheet(extras))
    return WorkbookData(
        resource_type=resource_type,
        resource_id=_selection_id(resource_ids),
        resource_name=label if len(resource_ids) == 1 else f"{label}Selection",
        sheets=_sort_sheets(sheets),
        metadata={"exported_at": datetime.now(UTC).isoformat()},
    )


def _decode_manager_workbook(
    workbook: WorkbookData,
    *,
    primary_table: str,
    allowed_tables: tuple[str, ...],
) -> dict[str, list[dict[str, Any]]]:
    sheets = _sheet_map(workbook)
    primary_sheet = SPEC_BY_TABLE[primary_table].sheet
    if primary_sheet not in sheets:
        raise ValueError(f"missing required sheet: {primary_sheet}")
    if "90_ExtraFields" not in sheets:
        raise ValueError("missing required sheet: 90_ExtraFields")

    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    for table in allowed_tables:
        spec = SPEC_BY_TABLE[table]
        sheet = sheets.get(spec.sheet)
        if sheet is None:
            continue
        columns = {
            column.name: column for column in _columns(spec.table_def, excluded=spec.excluded)
        }
        decoded: list[dict[str, Any]] = []
        for raw in sheet.rows:
            value = {
                name: _coerce_scalar(raw.get(name), column)
                for name, column in columns.items()
                if str(column.data_type).lower() != "json" and raw.get(name) not in (None, "")
            }
            for field in _INLINE_LIST_FIELDS.get(spec.table, ()):
                text = str(raw.get(field) or "")
                items = [line.strip() for line in text.splitlines() if line.strip()]
                if items:
                    value[field] = items
            decoded.append(value)
        rows_by_table[table] = decoded

    index: dict[tuple[str, str], dict[str, Any]] = {}
    for table, rows in rows_by_table.items():
        spec = SPEC_BY_TABLE[table]
        for row in rows:
            index[(table, _object_id(spec, row))] = row
    for extra in sheets["90_ExtraFields"].rows:
        object_type = str(extra.get("object_type") or "")
        if object_type not in allowed_tables:
            raise ValueError(f"90_ExtraFields contains unsupported object_type: {object_type}")
        key = (object_type, str(extra.get("object_id") or ""))
        target = index.get(key)
        if target is None:
            raise ValueError(f"90_ExtraFields references missing object: {key[0]} / {key[1]}")
        _set_path(
            target,
            str(extra.get("field_path") or ""),
            _parse_leaf(str(extra.get("value_type") or ""), extra.get("value")),
        )
    _merge_special_rows(rows_by_table, sheets)
    return rows_by_table


def _catalog_structural_actions(
    rows: dict[str, list[dict[str, Any]]], primary_table: str
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    if not rows.get(primary_table):
        actions.append(
            {
                "scope": "workbook",
                "object_type": primary_table,
                "object_id": "",
                "action": "missing_dependency",
                "detail": f"{SPEC_BY_TABLE[primary_table].sheet} contains no data rows",
            }
        )
    for table, values in rows.items():
        seen: set[tuple[tuple[str, str], ...]] = set()
        for index, row in enumerate(values, start=2):
            unique = _unique_filters(table, row)
            missing = [key for key, value in unique.items() if value in (None, "")]
            object_id = "|".join(str(value or "") for value in unique.values())
            if missing:
                actions.append(
                    {
                        "scope": "workbook",
                        "object_type": table,
                        "object_id": f"row:{index}",
                        "action": "missing_dependency",
                        "detail": f"missing business key column(s): {', '.join(missing)}",
                    }
                )
                continue
            signature = tuple((key, str(value)) for key, value in unique.items())
            if signature in seen:
                actions.append(
                    {
                        "scope": "workbook",
                        "object_type": table,
                        "object_id": object_id,
                        "action": "conflict",
                        "detail": f"duplicate business key at decoded row {index}",
                    }
                )
            seen.add(signature)
    return actions


async def _a2a_policy_dependency_actions(
    handler: DBHandler, rows: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    workbook_agent_ids = {
        str(row.get("template_id") or "") for row in rows.get("a2a_outbound_template", [])
    }
    for policy in rows.get("a2a_access_policy_template", []):
        for template_id in policy.get("member_template_ids") or []:
            item_id = str(template_id or "")
            if not item_id or item_id in workbook_agent_ids:
                continue
            if await handler.get("a2a_outbound_template", {"template_id": item_id}) is None:
                actions.append(
                    {
                        "scope": "manager",
                        "object_type": "a2a_access_policy_template",
                        "object_id": str(policy.get("policy_id") or ""),
                        "action": "missing_dependency",
                        "detail": f"missing a2a_outbound_template.template_id={item_id}",
                    }
                )
    return actions


class StandaloneCatalogImportService:
    """Validated snapshot creator used only by XLSX restore workflows."""

    def __init__(self, handler: DBHandler) -> None:
        self._handler = handler

    async def create_missing(self, rows: dict[str, list[dict[str, Any]]]) -> int:
        create_rows: list[tuple[str, dict[str, Any]]] = []
        for table in _IMPORT_ORDER:
            for row in rows.get(table, []):
                if await self._handler.get(table, _unique_filters(table, row)) is None:
                    create_rows.append((table, _prepare_insert(DEF_BY_TABLE[table], row)))
        if isinstance(self._handler, SQLAlchemyHandler) and self._handler.session_factory:
            async with self._handler.session_factory() as session, session.begin():
                for table, row in create_rows:
                    await session.execute(insert(self._handler.get_table(table)).values(**row))
        else:
            for table, row in create_rows:
                await self._handler.create(table, row)
        return len(create_rows)


class CatalogAdapter:
    def __init__(self, kind: CatalogKind) -> None:
        self.kind = kind
        self.resource_type = kind.resource_type

    async def export(self, context: ImportExportContext, resource_id: str) -> WorkbookData:
        return await self.export_many(context, [resource_id])

    def _check_source_kind(self, rows: list[dict[str, Any]]) -> None:
        if self.kind.source_kind and any(row.get("kind") != self.kind.source_kind for row in rows):
            raise ValueError(f"workbook can only contain {self.kind.source_kind} source configurations")

    async def export_many(
        self, context: ImportExportContext, resource_ids: list[str]
    ) -> WorkbookData:
        rows = await _rows_by_ids(context.handler, self.kind.primary_table, resource_ids)
        self._check_source_kind(rows)
        return _manager_workbook(
            resource_type=self.resource_type,
            resource_ids=resource_ids,
            label=self.kind.label,
            rows_by_table={self.kind.primary_table: rows},
            tables=self.kind.allowed_tables,
        )

    async def preflight(
        self, context: ImportExportContext, workbook: WorkbookData
    ) -> dict[str, Any]:
        rows = _decode_manager_workbook(
            workbook,
            primary_table=self.kind.primary_table,
            allowed_tables=self.kind.allowed_tables,
        )
        actions = _catalog_structural_actions(rows, self.kind.primary_table)
        actions.extend(_validate_import_rows(rows))
        self._check_source_kind(rows.get(self.kind.primary_table, []))
        actions.extend(await _manager_actions(context.handler, rows))
        actions.extend(await _dependency_actions(context.handler, rows))
        actions.extend(await _a2a_policy_dependency_actions(context.handler, rows))
        return _report(self.resource_type, workbook.resource_id, actions)

    async def apply(self, context: ImportExportContext, workbook: WorkbookData) -> dict[str, Any]:
        rows = _decode_manager_workbook(
            workbook,
            primary_table=self.kind.primary_table,
            allowed_tables=self.kind.allowed_tables,
        )
        report = await self.preflight(context, workbook)
        if not report["can_import"]:
            raise ValueError("workbook has blocking preflight issues")
        _validate_import_rows(rows)
        created = await StandaloneCatalogImportService(context.handler).create_missing(rows)
        return {
            "resource_type": self.resource_type,
            "resource_id": workbook.resource_id,
            "created_manager_objects": created,
            "created_identity_objects": [],
            "reused_objects": report["summary"].get("reuse", 0),
            "pending_sync": [],
        }


class A2APolicyAdapter(CatalogAdapter):
    def __init__(self) -> None:
        super().__init__(
            CatalogKind(
                "a2a-policy",
                "a2a_access_policy_template",
                "A2AAccessPolicy",
                ("a2a_access_policy_template",),
            )
        )


class AgentTemplateAdapter(CatalogAdapter):
    def __init__(self) -> None:
        super().__init__(
            CatalogKind(
                "agent-template",
                "agent_template",
                "AgentTemplate",
                (*_AGENT_DEP_TABLES, "agent_template"),
            )
        )

    async def export_many(
        self, context: ImportExportContext, resource_ids: list[str]
    ) -> WorkbookData:
        agent_rows = await _rows_by_ids(context.handler, "agent_template", resource_ids)
        rows: dict[str, list[dict[str, Any]]] = {"agent_template": agent_rows}
        wanted: dict[str, set[str]] = {}
        for agent in agent_rows:
            for slot, item_id in slot_template_pairs_from_template_ref(agent.get("template_ref")):
                table = _SLOT_TABLE.get(slot)
                if table:
                    wanted.setdefault(table, set()).add(item_id)
        for table, ids in wanted.items():
            key = "policy_id" if table == "a2a_access_policy_template" else "template_id"
            values: list[dict[str, Any]] = []
            for item_id in sorted(ids):
                row = await context.handler.get(table, {key: item_id})
                if row is None:
                    continue
                values.append(_row_dict(row, DEF_BY_TABLE[table]))
            rows[table] = values

        # react / recommendation 会再引用 model_template；补收这些二层模型行。
        extra_model_ids: set[str] = set()
        for react_row in rows.get("react_template", []):
            data = react_row.get("data")
            if not isinstance(data, dict):
                # data 非 dict（异常数据）时无法提取模型引用，记日志避免静默漏收集模型行。
                logger.warning(
                    "[export] react template %s data is not a dict; skip model collection",
                    react_row.get("template_id"),
                )
                continue
            extra_model_ids.update(extract_react_model_template_ids(data))
        for rec_row in rows.get("recommendation_template", []):
            model_id = str(rec_row.get("model") or "").strip()
            if model_id:
                extra_model_ids.add(model_id)
        if extra_model_ids:
            model_rows = rows.setdefault("model_template", [])
            existing = {str(r.get("template_id") or "") for r in model_rows}
            for model_id in sorted(extra_model_ids - existing):
                row = await context.handler.get("model_template", {"template_id": model_id})
                if row is not None:
                    model_rows.append(_row_dict(row, DEF_BY_TABLE["model_template"]))

        policies = rows.get("a2a_access_policy_template", [])
        if policies:
            member_ids: set[str] = set()
            include_all = False
            for policy in policies:
                member_ids.update(str(item) for item in policy.get("member_template_ids") or [])
                include_all = include_all or str(policy.get("mode") or "") == "denylist"
            if include_all:
                outbound = [
                    _row_dict(item, DEF_BY_TABLE["a2a_outbound_template"])
                    for item in await _list(context.handler, "a2a_outbound_template", {})
                ]
            else:
                outbound = []
                for item_id in sorted(member_ids):
                    row = await context.handler.get(
                        "a2a_outbound_template", {"template_id": item_id}
                    )
                    if row is not None:
                        outbound.append(_row_dict(row, DEF_BY_TABLE["a2a_outbound_template"]))
            rows["a2a_outbound_template"] = outbound

        return _manager_workbook(
            resource_type=self.resource_type,
            resource_ids=resource_ids,
            label=self.kind.label,
            rows_by_table=rows,
            tables=self.kind.allowed_tables,
        )


def _user_row(user: dict[str, Any]) -> dict[str, Any]:
    user_id = str(user.get("user_id") or "")
    return {
        "user_id": user_id,
        "username": user.get("username") or user_id,
        "identity_provider": user.get("identity_provider") or "federated",
        "display_name": user.get("display_name") or user_id,
        "status": user.get("status") or "active",
        "initial_password": "",
    }


async def _fetch_users(authorization: str | None, user_ids: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for user_id in user_ids:
        user = await _identity_request("GET", f"/v1/users/{quote(user_id, safe='')}", authorization)
        if user is None:
            raise LookupError(f"user not found: {user_id}")
        rows.append(_user_row(user))
    return rows


def _identity_duplicates(
    object_type: str, key: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, row in enumerate(rows, start=2):
        object_id = str(row.get(key) or "").strip()
        if not object_id:
            action, detail = "missing_dependency", f"missing business key column: {key}"
        elif object_id in seen:
            action, detail = "conflict", f"duplicate business key at decoded row {index}"
        else:
            seen.add(object_id)
            continue
        actions.append(
            {
                "scope": "workbook",
                "object_type": object_type,
                "object_id": object_id or f"row:{index}",
                "action": action,
                "detail": detail,
            }
        )
    return actions


async def _apply_users(
    context: ImportExportContext, users: list[dict[str, Any]]
) -> list[dict[str, str]]:
    created: list[dict[str, str]] = []
    for user in users:
        user_id = str(user.get("user_id") or "").strip()
        existing = await _identity_request(
            "GET", f"/v1/users/{quote(user_id, safe='')}", context.authorization
        )
        if existing is not None:
            continue
        await _identity_request(
            "POST",
            "/v1/users/",
            context.authorization,
            body={
                "user_id": user_id,
                "username": str(user.get("username") or user_id),
                "display_name": str(user.get("display_name") or user_id),
                "is_admin": False,
                "password": str(user.get("initial_password") or ""),
            },
        )
        status = str(user.get("status") or "active")
        if status != "active":
            await _identity_request(
                "PATCH",
                f"/v1/users/{quote(user_id, safe='')}",
                context.authorization,
                body={"status": status},
            )
        created.append({"object_type": "user", "object_id": user_id})
    return created


class UserAdapter:
    resource_type = "user"

    async def export(self, context: ImportExportContext, resource_id: str) -> WorkbookData:
        return await self.export_many(context, [resource_id])

    async def export_many(
        self, context: ImportExportContext, resource_ids: list[str]
    ) -> WorkbookData:
        users = await _fetch_users(context.authorization, resource_ids)
        return WorkbookData(
            resource_type=self.resource_type,
            resource_id=_selection_id(resource_ids),
            resource_name="User" if len(resource_ids) == 1 else "UserSelection",
            sheets=[
                SheetData(
                    "02_Users",
                    _USER_HEADERS,
                    users,
                    "Selected user profiles. Passwords are never exported; "
                    "fill initial_password for missing local users.",
                    {(index, "initial_password") for index in range(len(users))},
                )
            ],
        )

    @staticmethod
    def _decode(workbook: WorkbookData) -> list[dict[str, Any]]:
        sheet = _sheet_map(workbook).get("02_Users")
        if sheet is None:
            raise ValueError("missing required sheet: 02_Users")
        return sheet.rows

    async def preflight(
        self, context: ImportExportContext, workbook: WorkbookData
    ) -> dict[str, Any]:
        users = self._decode(workbook)
        actions = _identity_duplicates("user", "user_id", users)
        actions.extend(await _identity_actions(context.authorization, users, []))
        return _report(self.resource_type, workbook.resource_id, actions)

    async def apply(self, context: ImportExportContext, workbook: WorkbookData) -> dict[str, Any]:
        users = self._decode(workbook)
        report = await self.preflight(context, workbook)
        if not report["can_import"]:
            raise ValueError("workbook has blocking preflight issues")
        created = await _apply_users(context, users)
        return {
            "resource_type": self.resource_type,
            "resource_id": workbook.resource_id,
            "created_manager_objects": 0,
            "created_identity_objects": created,
            "reused_objects": report["summary"].get("reuse", 0),
            "pending_sync": [],
        }


class OrganizationAdapter:
    resource_type = "organization"

    async def export(self, context: ImportExportContext, resource_id: str) -> WorkbookData:
        return await self.export_many(context, [resource_id])

    async def export_many(
        self, context: ImportExportContext, resource_ids: list[str]
    ) -> WorkbookData:
        orgs: list[dict[str, Any]] = []
        memberships: list[dict[str, Any]] = []
        member_user_ids: set[str] = set()
        for group_id in resource_ids:
            org = await _identity_request(
                "GET", f"/v1/orgs/{quote(group_id, safe='')}", context.authorization
            )
            if org is None:
                raise LookupError(f"organization not found: {group_id}")
            orgs.append(
                {
                    "group_id": group_id,
                    "display_name": org.get("display_name") or group_id,
                    "status": org.get("status") or "active",
                }
            )
            response = (
                await _identity_request(
                    "GET", f"/v1/orgs/{quote(group_id, safe='')}/members", context.authorization
                )
                or {}
            )
            for member in response.get("users") or []:
                user_id = str(member.get("user_id") or "").strip()
                if not user_id:
                    continue
                member_user_ids.add(user_id)
                memberships.append({"group_id": group_id, "user_id": user_id})
        # The organization-members endpoint intentionally returns a compact user view
        # without the authentication provider. Resolve every member through the user
        # detail endpoint so local users remain creatable after migration instead of
        # being incorrectly exported as federated users.
        users = await _fetch_users(context.authorization, sorted(member_user_ids))
        return WorkbookData(
            resource_type=self.resource_type,
            resource_id=_selection_id(resource_ids),
            resource_name="Organization" if len(resource_ids) == 1 else "OrganizationSelection",
            sheets=[
                SheetData(
                    "02_Users",
                    _USER_HEADERS,
                    users,
                    "Referenced member profiles; fill initial_password only for missing local users.",
                    {(index, "initial_password") for index in range(len(users))},
                ),
                SheetData("03_Organizations", _ORG_HEADERS, orgs),
                SheetData("22_OrganizationMembers", ["group_id", "user_id"], memberships),
            ],
        )

    @staticmethod
    def _decode(
        workbook: WorkbookData,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        sheets = _sheet_map(workbook)
        for required in ("02_Users", "03_Organizations", "22_OrganizationMembers"):
            if required not in sheets:
                raise ValueError(f"missing required sheet: {required}")
        return (
            sheets["02_Users"].rows,
            sheets["03_Organizations"].rows,
            sheets["22_OrganizationMembers"].rows,
        )

    async def preflight(
        self, context: ImportExportContext, workbook: WorkbookData
    ) -> dict[str, Any]:
        users, orgs, memberships = self._decode(workbook)
        actions = _identity_duplicates("user", "user_id", users)
        actions.extend(_identity_duplicates("organization", "group_id", orgs))
        actions.extend(await _identity_actions(context.authorization, [], orgs))
        user_ids = {str(row.get("user_id") or "") for row in users}
        org_ids = {str(row.get("group_id") or "") for row in orgs}
        missing_org_ids: set[str] = set()
        for group_id in org_ids:
            existing = await _identity_request(
                "GET", f"/v1/orgs/{quote(group_id, safe='')}", context.authorization
            )
            if existing is None:
                missing_org_ids.add(group_id)
        required_user_ids = {
            str(row.get("user_id") or "")
            for row in memberships
            if str(row.get("group_id") or "") in missing_org_ids
        }
        required_users = [
            row for row in users if str(row.get("user_id") or "") in required_user_ids
        ]
        actions.extend(await _identity_actions(context.authorization, required_users, []))
        seen: set[tuple[str, str]] = set()
        for row in memberships:
            key = (str(row.get("group_id") or ""), str(row.get("user_id") or ""))
            detail = ""
            if key in seen:
                detail = "duplicate organization membership"
            elif key[0] not in org_ids or key[1] not in user_ids:
                detail = "membership references a user or organization absent from the workbook"
            if detail:
                actions.append(
                    {
                        "scope": "workbook",
                        "object_type": "organization_member",
                        "object_id": "|".join(key),
                        "action": "conflict",
                        "detail": detail,
                    }
                )
            seen.add(key)
        return _report(self.resource_type, workbook.resource_id, actions)

    async def apply(self, context: ImportExportContext, workbook: WorkbookData) -> dict[str, Any]:
        users, orgs, memberships = self._decode(workbook)
        report = await self.preflight(context, workbook)
        if not report["can_import"]:
            raise ValueError("workbook has blocking preflight issues")
        created: list[dict[str, str]] = []
        new_org_ids: set[str] = set()
        for org in orgs:
            group_id = str(org.get("group_id") or "")
            existing = await _identity_request(
                "GET", f"/v1/orgs/{quote(group_id, safe='')}", context.authorization
            )
            if existing is not None:
                continue
            await _identity_request(
                "POST",
                "/v1/orgs/",
                context.authorization,
                body={
                    "group_id": group_id,
                    "display_name": str(org.get("display_name") or group_id),
                },
            )
            status = str(org.get("status") or "active")
            if status != "active":
                await _identity_request(
                    "PATCH",
                    f"/v1/orgs/{quote(group_id, safe='')}",
                    context.authorization,
                    body={"status": status},
                )
            new_org_ids.add(group_id)
            created.append({"object_type": "organization", "object_id": group_id})
        required_user_ids = {
            str(row.get("user_id") or "")
            for row in memberships
            if str(row.get("group_id") or "") in new_org_ids
        }
        created.extend(
            await _apply_users(
                context,
                [row for row in users if str(row.get("user_id") or "") in required_user_ids],
            )
        )
        members_by_org: dict[str, list[str]] = {}
        for row in memberships:
            group_id = str(row.get("group_id") or "")
            if group_id in new_org_ids:
                members_by_org.setdefault(group_id, []).append(str(row.get("user_id") or ""))
        for group_id, user_ids in members_by_org.items():
            await _identity_request(
                "POST",
                f"/v1/orgs/{quote(group_id, safe='')}/members",
                context.authorization,
                body={"user_ids": user_ids},
            )
        return {
            "resource_type": self.resource_type,
            "resource_id": workbook.resource_id,
            "created_manager_objects": 0,
            "created_identity_objects": created,
            "reused_objects": report["summary"].get("reuse", 0),
            "pending_sync": [],
        }


class RoleAdapter:
    resource_type = "role"

    async def export(self, context: ImportExportContext, resource_id: str) -> WorkbookData:
        return await self.export_many(context, [resource_id])

    async def export_many(
        self, context: ImportExportContext, resource_ids: list[str]
    ) -> WorkbookData:
        role_rows = await collect_roles_by_ids(context.handler, resource_ids)
        user_ids = {
            str(item.get("user_id") or "")
            for item in role_rows.assignments
            if str(item.get("user_id") or "")
        }
        users = await _fetch_users(context.authorization, sorted(user_ids))
        return WorkbookData(
            resource_type=self.resource_type,
            resource_id=_selection_id(resource_ids),
            resource_name="Role" if len(resource_ids) == 1 else "RoleSelection",
            sheets=[
                SheetData(
                    "02_Users",
                    _USER_HEADERS,
                    users,
                    "Referenced assignee profiles; fill initial_password only for missing local users.",
                    {(index, "initial_password") for index in range(len(users))},
                ),
                *role_rows.sheets(),
            ],
        )

    @staticmethod
    def _decode(workbook: WorkbookData):
        sheets = _sheet_map(workbook)
        if "02_Users" not in sheets:
            raise ValueError("missing required sheet: 02_Users")
        return sheets["02_Users"].rows, decode_role_sheets(workbook, required=True)

    async def preflight(
        self, context: ImportExportContext, workbook: WorkbookData
    ) -> dict[str, Any]:
        users, role_rows = self._decode(workbook)
        actions = _identity_duplicates("user", "user_id", users)
        actions.extend(
            await _identity_actions(
                context.authorization,
                users,
                [],
            )
        )
        actions.extend(
            await role_preflight_actions(
                context.handler,
                users=users,
                role_rows=role_rows,
            )
        )
        return _report(self.resource_type, workbook.resource_id, actions)

    async def apply(self, context: ImportExportContext, workbook: WorkbookData) -> dict[str, Any]:
        users, role_rows = self._decode(workbook)
        report = await self.preflight(context, workbook)
        if not report["can_import"]:
            raise ValueError("workbook has blocking preflight issues")
        created_identity = await _apply_users(context, users)
        created_roles, created_assignments = await apply_role_rows(
            context.handler,
            role_rows=role_rows,
            operator_id=context.operator_id,
        )
        return {
            "resource_type": self.resource_type,
            "resource_id": workbook.resource_id,
            "created_manager_objects": created_roles + created_assignments,
            "created_identity_objects": created_identity,
            "reused_objects": report["summary"].get("reuse", 0),
            "pending_sync": [],
        }


class ReactTemplateAdapter(CatalogAdapter):
    """React 目录适配器：导出携带 body 引用的 model_template 行，避免导入后悬空模型引用。"""

    def __init__(self) -> None:
        super().__init__(
            CatalogKind(
                "react",
                "react_template",
                "ReactTemplate",
                ("model_template", "react_template"),
            )
        )

    async def export_many(
        self, context: ImportExportContext, resource_ids: list[str]
    ) -> WorkbookData:
        react_rows = await _rows_by_ids(context.handler, "react_template", resource_ids)
        rows: dict[str, list[dict[str, Any]]] = {"react_template": react_rows}
        model_ids: set[str] = set()
        for react_row in react_rows:
            data = react_row.get("data")
            if not isinstance(data, dict):
                # data 非 dict（异常数据）时无法提取模型引用，记日志避免静默漏收集模型行。
                logger.warning(
                    "[export] react template %s data is not a dict; skip model collection",
                    react_row.get("template_id"),
                )
                continue
            model_ids.update(extract_react_model_template_ids(data))
        if model_ids:
            values: list[dict[str, Any]] = []
            for model_id in sorted(model_ids):
                row = await context.handler.get("model_template", {"template_id": model_id})
                if row is not None:
                    values.append(_row_dict(row, DEF_BY_TABLE["model_template"]))
            rows["model_template"] = values
        return _manager_workbook(
            resource_type=self.resource_type,
            resource_ids=resource_ids,
            label=self.kind.label,
            rows_by_table=rows,
            tables=self.kind.allowed_tables,
        )


for _kind in _SIMPLE_KINDS:
    adapter_registry.register(CatalogAdapter(_kind))
adapter_registry.register(A2APolicyAdapter())
adapter_registry.register(AgentTemplateAdapter())
adapter_registry.register(ReactTemplateAdapter())
adapter_registry.register(UserAdapter())
adapter_registry.register(OrganizationAdapter())
adapter_registry.register(RoleAdapter())
