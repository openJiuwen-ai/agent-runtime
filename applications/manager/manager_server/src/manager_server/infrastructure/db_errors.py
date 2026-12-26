"""数据库完整性错误判定。"""

from __future__ import annotations

from typing import Any

# MySQL / MariaDB ER_DUP_ENTRY
_MYSQL_DUP_ENTRY = {1062, "1062"}
# PostgreSQL unique_violation
_PG_UNIQUE_VIOLATION = "23505"
# SQLite SQLITE_CONSTRAINT_PRIMARYKEY / SQLITE_CONSTRAINT_UNIQUE
_SQLITE_UNIQUE_CODES = {1555, 2067}


def _orig(exc: BaseException) -> Any:
    return getattr(exc, "orig", None) or exc


def is_unique_violation(exc: BaseException) -> bool:
    """Return True when *exc* is a unique/primary-key conflict on MySQL, PG, or SQLite."""
    orig = _orig(exc)
    args = getattr(orig, "args", ()) or ()
    if args and args[0] in _MYSQL_DUP_ENTRY:
        return True

    for obj in (orig, exc):
        sqlstate = getattr(obj, "sqlstate", None) or getattr(obj, "pgcode", None)
        if str(sqlstate or "") == _PG_UNIQUE_VIOLATION:
            return True
        if getattr(obj, "sqlite_errorcode", None) in _SQLITE_UNIQUE_CODES:
            return True

    text = f"{orig} {exc}".lower()
    return (
        "unique constraint failed" in text
        or "duplicate entry" in text
        or "duplicate key value violates unique constraint" in text
    )
