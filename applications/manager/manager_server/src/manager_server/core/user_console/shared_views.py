"""Initialize the user-plane views and read-only account during Manager startup.

``create_views`` is dialect-aware (PostgreSQL / MySQL / MariaDB / SQLite) and is
also used standalone by the lite single-machine deployment tool, which shares
this one implementation for its SQLite database instead of keeping its own DDL.
"""

import asyncio
import hashlib
import os
import re

from openjiuwen_runtime.foundation.db.handler import DBHandler
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from manager_server.infrastructure.db import create_db_handler

_VIEWS = (
    "user_access_instance",
    "user_access_instance_grant",
    "user_access_agent_resource",
    "user_access_agent_definition",
    "user_access_instance_service_resource",
)


async def _create_reader(
    connection: AsyncConnection, username: str, password: str, schema: str | None = None,
) -> None:
    if connection.dialect.name == "sqlite":
        # SQLite has no accounts or grants: the user plane reads the same
        # database file directly, so there is nothing to provision or audit.
        return
    database = connection.engine.url.database
    quote = connection.dialect.identifier_preparer.quote
    if connection.dialect.name in {"mysql", "mariadb"}:
        account = {"name": username, "host": "%", "password": password}
        await connection.execute(text(
            "CREATE USER IF NOT EXISTS :name@:host IDENTIFIED BY :password"
        ), account)
        grants = await connection.execute(text("SHOW GRANTS FOR :name@:host"), account)
        allowed = ("GRANT USAGE ON *.* TO ", *(
            f"GRANT SELECT ON {database}.{view} TO " for view in _VIEWS
        ))
        for row in grants:
            grant = row[0].replace('`', '').replace('"', '')
            if not grant.startswith(allowed) or "WITH GRANT OPTION" in grant:
                raise ValueError("User-plane account already has permissions beyond its shared views")
        for view in _VIEWS:
            await connection.execute(text(
                f"GRANT SELECT ON {quote(database)}.{quote(view)} TO :name@:host"
            ), account)
        return

    roles = await connection.execute(text(
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
        "FROM pg_roles WHERE rolname = :name"
    ), {"name": username})
    role = roles.one_or_none()
    if role is None:
        literal = (await connection.execute(
            text("SELECT quote_literal(CAST(:password AS text))"), {"password": password},
        )).scalar_one()
        await connection.exec_driver_sql(f"CREATE ROLE {quote(username)} LOGIN PASSWORD {literal}")
    elif any(role):
        raise ValueError("User-plane account must not have PostgreSQL administrative privileges")
    member = await connection.execute(text(
        "SELECT 1 FROM pg_auth_members WHERE member = "
        "(SELECT oid FROM pg_roles WHERE rolname = :name)"
    ), {"name": username})
    if member.first():
        raise ValueError("User-plane account must not inherit other database roles")
    schema = schema or "public"
    privileges = await connection.execute(text(
        "SELECT table_schema, table_name, privilege_type, is_grantable "
        "FROM information_schema.table_privileges WHERE grantee = :name"
    ), {"name": username})
    for row in privileges:
        is_shared_view = row.table_schema == schema and row.table_name in _VIEWS
        if (
            not is_shared_view or row.privilege_type != "SELECT"
            or row.is_grantable == "YES"
        ):
            raise ValueError("User-plane account already has permissions beyond its shared views")
    await connection.execute(text(f"GRANT CONNECT ON DATABASE {quote(database)} TO {quote(username)}"))
    await connection.execute(text(f"GRANT USAGE ON SCHEMA {quote(schema)} TO {quote(username)}"))
    for view in _VIEWS:
        await connection.execute(text(
            f"GRANT SELECT ON {quote(schema)}.{quote(view)} TO {quote(username)}"
        ))


async def initialize_user_access(handler: DBHandler) -> None:
    """Complete shared access after the existing Manager tables have been created."""
    username = os.getenv("WEB_SERVER_DB_USER", "")
    if not username:
        return
    password = os.getenv("WEB_SERVER_DB_PASSWORD", "")
    is_dedicated_account = (
        username.lower() not in {"root", "postgres"}
        and username != getattr(handler, "user", None)
    )
    if (
        not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,31}", username)
        or not is_dedicated_account
        or not password
    ):
        raise ValueError("A separate user-plane account and password are required")
    engine = handler.get_engine()
    schema = getattr(handler, "schema", None)
    sqlite_dialect = engine.dialect.name == "sqlite"
    if engine.dialect.name not in {"mysql", "mariadb", "postgresql", "sqlite"}:
        raise ValueError(
            "User-plane database initialization requires MySQL/MariaDB, PostgreSQL or SQLite"
        )
    lock = "user_access_" + hashlib.sha256(f"{engine.url.database}/{username}".encode()).hexdigest()[:40]
    try:
        async with engine.begin() as connection:
            if sqlite_dialect:
                # SQLite (lite single-machine deployment): no advisory lock is
                # needed — one manager process owns the database file and the
                # file lock already serializes writers.
                await create_views(connection, schema)
                await _create_reader(connection, username, password, schema)
            elif engine.dialect.name == "postgresql":
                await connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:name))"), {"name": lock},
                )
                await create_views(connection, schema)
                await _create_reader(connection, username, password, schema)
            else:
                acquired = await connection.execute(text("SELECT GET_LOCK(:name, 30)"), {"name": lock})
                if acquired.scalar() != 1:
                    raise RuntimeError("Timed out waiting for user-plane database initialization")
                try:
                    await create_views(connection, schema)
                    await _create_reader(connection, username, password, schema)
                finally:
                    await connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock})
        if not sqlite_dialect:
            # The dedicated-account connectivity check only applies to server
            # dialects; SQLite has no accounts to verify.
            reader = create_async_engine(
                engine.url.set(username=username, password=password), poolclass=NullPool,
                hide_parameters=True,
            )
            try:
                async with reader.connect() as connection:
                    await connection.execute(text("SELECT 1"))
            finally:
                await reader.dispose()
    except SQLAlchemyError:
        # DDL failures must not expose password literals or connection parameters.
        raise RuntimeError(
            "User-plane DB initialization failed; check provisioning privileges and account credentials"
        ) from None


async def create_views(connection: AsyncConnection, schema: str | None = None) -> None:
    """Publish stable, explicitly enumerated projections."""
    dialect = connection.dialect
    mysql_family = dialect.name in {"mysql", "mariadb"}
    sqlite_dialect = dialect.name == "sqlite"
    quote = dialect.identifier_preparer.quote
    prefix = f"{quote(schema)}." if schema else ""
    if dialect.name not in {"postgresql", "mysql", "mariadb", "sqlite"}:
        raise ValueError("User backend projections require PostgreSQL, MySQL/MariaDB or SQLite")

    async def _publish(name: str, select_sql: str) -> None:
        # MySQL/PostgreSQL use CREATE OR REPLACE so an already-deployed view is
        # replaced without drop/recreate (PG requires existing columns to keep
        # their names and order; new columns are appended at the end). SQLite
        # has neither OR REPLACE nor SECURITY DEFINER: drop + create instead.
        if sqlite_dialect:
            await connection.execute(text(f"DROP VIEW IF EXISTS {prefix}{quote(name)}"))
            await connection.execute(
                text(f"CREATE VIEW {prefix}{quote(name)} AS SELECT {select_sql}")
            )
        else:
            security = "SQL SECURITY DEFINER " if mysql_family else ""
            await connection.execute(text(
                f"CREATE OR REPLACE {security}VIEW {prefix}{quote(name)} "
                f"AS SELECT {select_sql}"
            ))

    views = (
        # 基表列与视图对外列统一为 cluster_*。
        ("user_access_instance", "instance_info",
         "cluster_id, cluster_name, "
         "gateway_host AS gateway_http, gateway_host AS gateway_ws"),
        ("user_access_instance_grant", "instance_grant",
         "cluster_id, subject_type, subject_id, login_policy, "
         "enabled, expires_at"),
        # The user plane only needs the Agent template name to gate the entry
        # list; template payloads and identifiers other than the pair key stay
        # inside Manager.
        ("user_access_agent_definition", "agent_definition",
         "agent_config_template_id, runtime_template_id, agent_name"),
        ("user_access_instance_service_resource", "instance_service_resource",
         "cluster_id, resource_id, ref_template_id, priority, "
         "match_expr, enabled, expires_at"),
    )
    for view, table, columns in views:
        await _publish(view, f"{columns} FROM {prefix}{quote(table)}")

    agent_select = (
        "r.cluster_id, r.resource_id, r.resource_name, "
        "r.match_expr, r.enabled, r.expires_at, r.ref_template_id, "
    )
    # PostgreSQL CREATE OR REPLACE VIEW requires existing columns to keep their
    # names and order. Append new columns at the end for both dialects so an
    # already-deployed view can be replaced without a drop/recreate.
    if mysql_family:
        agent_select += (
            "CASE WHEN JSON_TYPE(JSON_EXTRACT(t.data, '$.upload_local_skill')) = 'BOOLEAN' "
            "AND JSON_UNQUOTE(JSON_EXTRACT(t.data, '$.upload_local_skill')) = 'true' "
            "THEN 1 ELSE 0 END AS upload_local_skill, "
            "CASE WHEN JSON_TYPE(JSON_EXTRACT(t.data, '$.allow_custom_connector')) = 'BOOLEAN' "
            "AND JSON_UNQUOTE(JSON_EXTRACT(t.data, '$.allow_custom_connector')) = 'true' "
            "THEN 1 ELSE 0 END AS allow_custom_connector, "
            "CASE WHEN JSON_TYPE(JSON_EXTRACT(t.data, '$.allow_skill_publish')) = 'BOOLEAN' "
            "AND JSON_UNQUOTE(JSON_EXTRACT(t.data, '$.allow_skill_publish')) = 'true' "
            "THEN 1 ELSE 0 END AS allow_skill_publish, "
            "CASE WHEN JSON_TYPE(JSON_EXTRACT(t.data, '$.upload_local_expert')) = 'BOOLEAN' "
            "AND JSON_UNQUOTE(JSON_EXTRACT(t.data, '$.upload_local_expert')) = 'true' "
            "THEN 1 ELSE 0 END AS upload_local_expert"
        )
    elif sqlite_dialect:
        # SQLite json_type returns the literal type name for JSON booleans
        # ('true'/'false'), so one type comparison matches the MySQL branch's
        # BOOLEAN type check plus UNQUOTE value check.
        agent_select += (
            "CASE WHEN json_type(t.data, '$.upload_local_skill') = 'true' "
            "THEN 1 ELSE 0 END AS upload_local_skill, "
            "CASE WHEN json_type(t.data, '$.allow_custom_connector') = 'true' "
            "THEN 1 ELSE 0 END AS allow_custom_connector, "
            "CASE WHEN json_type(t.data, '$.allow_skill_publish') = 'true' "
            "THEN 1 ELSE 0 END AS allow_skill_publish, "
            "CASE WHEN json_type(t.data, '$.upload_local_expert') = 'true' "
            "THEN 1 ELSE 0 END AS upload_local_expert"
        )
    else:
        agent_select += (
            "COALESCE((CAST(t.data AS jsonb) -> 'upload_local_skill') = 'true'::jsonb, false) "
            "AS upload_local_skill, "
            "COALESCE((CAST(t.data AS jsonb) -> 'allow_custom_connector') = 'true'::jsonb, false) "
            "AS allow_custom_connector, "
            "COALESCE((CAST(t.data AS jsonb) -> 'allow_skill_publish') = 'true'::jsonb, false) "
            "AS allow_skill_publish, "
            "COALESCE((CAST(t.data AS jsonb) -> 'upload_local_expert') = 'true'::jsonb, false) "
            "AS upload_local_expert"
        )
    await _publish(
        "user_access_agent_resource",
        f"{agent_select} "
        f"FROM {prefix}{quote('instance_agent_resource')} r "
        f"LEFT JOIN {prefix}{quote('agent_template')} t "
        f"ON t.template_id = r.ref_template_id",
    )


async def _main() -> None:
    handler = create_db_handler()
    await handler.connect()
    try:
        engine = handler.get_engine()
        async with engine.begin() as connection:
            await create_views(connection, getattr(handler, "schema", None))
    finally:
        await handler.disconnect()


if __name__ == "__main__":
    asyncio.run(_main())
