"""Structured authentication audit events; never contains tokens / secrets / passwords.

Audit events go out through the dedicated logger ``identity_center.audit`` so the
deployment can route them to an audit file or collector. Fixed fields:
``audit_event`` / ``actor`` / ``result`` / ``ts`` (UTC ISO8601), plus optional
context such as ``surface`` / ``connection_id``. Callers must never pass credentials.
"""

from __future__ import annotations

from typing import Any

from identity_center.infrastructure.logger import get_logger
from identity_center.infrastructure.utils import utc_now

_audit_log = get_logger("identity_center.audit")


def audit(
    event: str,
    *,
    actor: str | None = None,
    result: str = "ok",
    **fields: Any,
) -> None:
    """Record one authentication audit event.

    ``actor`` defaults to ``anonymous`` (for failure events without a traceable
    session); ``fields`` only carries non-sensitive context (surface,
    connection_id, reason, ...).
    """
    _audit_log.info(
        "identity.audit",
        audit_event=event,
        actor=actor or "anonymous",
        result=result,
        ts=utc_now().isoformat(),
        **fields,
    )


__all__ = ["audit"]
