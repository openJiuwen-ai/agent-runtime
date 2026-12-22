"""Per-tenant task directory allocation, aligned with agentserver's
``ProjectlessTaskWorkspace``.

Layout under a tenant root::

    <tenant-root>/
        .task-registry/
            <safe_session>.json    # {"root_dir": "<absolute path>"}
        projects/
            <YYYY-MM-DD>/
                chat-<n>/
                    .session_id    # safe_session marker (collision guard)
                    metadata.json  # chat_id, session_id, created_at
                    work/
                    outputs/

A session is bound to its task directory via the registry: the same
``session_id`` always lands in the same directory, even after a pod restart
(the registry lives on the persistent tenant root). New task directories use
ASCII-only ``chat-<n>`` names so the real session id never appears in the
path — it is stored in ``metadata.json`` instead.

Known divergence from agentserver: the date directory is anchored to *today*
(local time). agentserver uses the session's creation date from
``session_metadata.json``, which multi_harness does not have access to. A
resumed session that spans a calendar-day boundary will allocate under the
new day. Multi_harness could close this gap if the gateway ever forwards the
session creation timestamp.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import unicodedata
import uuid
from pathlib import Path

__all__ = ["TaskDirs", "allocate_task_dirs", "slugify_session"]

#: Registry directory under the tenant root (hidden, persistent).
_REGISTRY_SUBDIR = ".task-registry"
#: Chat directory name prefix.
_CHAT_DIR_PREFIX = "chat"
#: Metadata sidecar filename.
_METADATA_FILENAME = "metadata.json"
#: Session-id marker filename (collision-disambiguation guard during allocation).
_SESSION_MARKER = ".session_id"
#: Max length of a slugified session fragment.
_MAX_TASK_NAME_LENGTH = 48
#: Windows reserved device names (defensive guard; the layout may be served
#: from a Windows file share even when multi_harness runs on Linux).
_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "AUX",
        "CLOCK$",
        "COM1",
        "COM2",
        "COM3",
        "COM4",
        "COM5",
        "COM6",
        "COM7",
        "COM8",
        "COM9",
        "CON",
        "LPT1",
        "LPT2",
        "LPT3",
        "LPT4",
        "LPT5",
        "LPT6",
        "LPT7",
        "LPT8",
        "LPT9",
        "NUL",
        "PRN",
    }
)


class TaskDirs(tuple):
    """Allocated task directories for one session."""

    __slots__ = ()

    def __new__(cls, work_dir: str, outputs_dir: str) -> "TaskDirs":
        return tuple.__new__(cls, (work_dir, outputs_dir))

    @property
    def work_dir(self) -> str:
        return self[0]

    @property
    def outputs_dir(self) -> str:
        return self[1]


def slugify_session(value: str | None, *, fallback: str = "default") -> str:
    """Reduce a session id to a stable, filesystem-safe name fragment.

    Aligned with agentserver's ``slugify``: NFKC normalize, replace non-word
    chars with ``-``, strip, length-cap, guard against Windows reserved names.
    The result is used as the registry filename key, never as the chat dir name
    (which is always ``chat-<n>``).
    """
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"[^\w.-]+", "-", text, flags=re.UNICODE)
    text = text.strip(" .-_")
    text = text[:_MAX_TASK_NAME_LENGTH].rstrip(" .-_")
    if not text:
        return fallback
    if text.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        return f"task-{text}"
    return text


def allocate_task_dirs(
    tenant_root: str | os.PathLike[str] | None,
    session_id: str | None,
) -> TaskDirs | None:
    """Allocate or reuse ``projects/<date>/chat-<n>/{work,outputs}``.

    Args:
        tenant_root: Tenant workspace root (the per-tenant cwd). When falsy
            (no tenant workspace), returns None — the caller falls back to
            its own cwd/temp handling.
        session_id: Host session id. Same id always lands in the same dir.

    Returns:
        ``TaskDirs(work_dir, outputs_dir)`` or None when ``tenant_root`` is
        falsy.
    """
    if not tenant_root:
        return None
    root = Path(tenant_root).resolve()
    safe_session = slugify_session(session_id)
    task_root = _read_registered_root(root, safe_session)
    if task_root is None:
        task_root = _allocate_root(root, safe_session)
        _write_registered_root(root, safe_session, task_root)
        _write_metadata(task_root, session_id=session_id)
    work = task_root / "work"
    outputs = task_root / "outputs"
    work.mkdir(parents=True, exist_ok=True)
    outputs.mkdir(parents=True, exist_ok=True)
    return TaskDirs(str(work), str(outputs))


# ---------- registry ----------


def _registry_path(root: Path, safe_session: str) -> Path:
    return root / _REGISTRY_SUBDIR / f"{safe_session}.json"


def _read_registered_root(root: Path, safe_session: str) -> Path | None:
    """Return the bound task root for ``safe_session`` if one exists and is valid."""
    path = _registry_path(root, safe_session)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    raw = record.get("root_dir") if isinstance(record, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    resolved = Path(raw).expanduser().resolve()
    # Defensive: the bound root must live under this tenant root and exist.
    if not resolved.is_relative_to(root) or not resolved.is_dir():
        return None
    return resolved


def _write_registered_root(root: Path, safe_session: str, task_root: Path) -> None:
    """Atomically bind ``safe_session`` -> ``task_root`` in the registry."""
    reg_dir = root / _REGISTRY_SUBDIR
    reg_dir.mkdir(parents=True, exist_ok=True)
    path = _registry_path(root, safe_session)
    # A unique sibling keeps concurrent turns for the same session from
    # clobbering one another's temporary registry file before os.replace().
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps({"root_dir": str(task_root)}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


# ---------- chat-<n> allocation ----------


def _allocate_root(root: Path, safe_session: str) -> Path:
    """Scan ``projects/<date>/chat-<n>`` for a free slot or a matching marker."""
    date_str = datetime.date.today().isoformat()
    date_dir = root / "projects" / date_str
    date_dir.mkdir(parents=True, exist_ok=True)
    index = 1
    while True:
        candidate = date_dir / f"{_CHAT_DIR_PREFIX}-{index}"
        if candidate.exists():
            # Reuse if the existing slot belongs to this session.
            if _read_session_marker(candidate) == safe_session:
                return candidate.resolve()
            index += 1
            continue
        try:
            candidate.mkdir(parents=True)
        except FileExistsError:
            # Lost a concurrent allocation race; retry on the next index.
            continue
        _write_session_marker(candidate, safe_session)
        return candidate.resolve()


def _session_marker_path(task_root: Path) -> Path:
    return task_root / _SESSION_MARKER


def _read_session_marker(task_root: Path) -> str | None:
    try:
        marker = _session_marker_path(task_root).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return marker or None


def _write_session_marker(task_root: Path, safe_session: str) -> None:
    try:
        _session_marker_path(task_root).write_text(safe_session, encoding="utf-8")
    except OSError:
        # The registry is the source of truth; the marker is only a
        # collision-disambiguation guard during allocation.
        pass


# ---------- metadata ----------


def _write_metadata(task_root: Path, *, session_id: str | None) -> None:
    """Persist chat_id/session_id/created_at separately from the path name."""
    metadata_path = task_root / _METADATA_FILENAME
    now = datetime.datetime.now().astimezone().isoformat()
    metadata = {
        "chat_id": task_root.name,
        "session_id": str(session_id or ""),
        "created_at": now,
    }
    temporary = metadata_path.with_name(
        f".{metadata_path.name}.{uuid.uuid4().hex}.tmp"
    )
    try:
        temporary.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, metadata_path)
    finally:
        temporary.unlink(missing_ok=True)
