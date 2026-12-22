"""Tests for ``multi_harness.kit.task_dirs``.

Covers the agentserver-aligned allocation contract:
- same session_id always lands in the same dir (registry-stable across "restarts")
- different sessions get different ``chat-<n>`` dirs
- the real session id never appears in the path (only in ``metadata.json``)
- ``chat-<n>`` names are sequential per date
- missing tenant root returns None
- slugify handles unicode and Windows-reserved names
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ..kit.task_dirs import allocate_task_dirs, slugify_session


def test_returns_none_when_tenant_root_is_none() -> None:
    assert allocate_task_dirs(None, "s-1") is None
    assert allocate_task_dirs("", "s-1") is None


def test_same_session_lands_in_same_dir(tmp_path: Path) -> None:
    first = allocate_task_dirs(tmp_path, "session-abc")
    second = allocate_task_dirs(tmp_path, "session-abc")
    assert first is not None and second is not None
    assert first.work_dir == second.work_dir
    assert first.outputs_dir == second.outputs_dir


def test_different_sessions_get_different_chat_dirs(tmp_path: Path) -> None:
    a = allocate_task_dirs(tmp_path, "session-a")
    b = allocate_task_dirs(tmp_path, "session-b")
    assert a is not None and b is not None
    assert a.work_dir != b.work_dir
    # Both must end in /work under their own chat-<n> dir.
    assert a.work_dir.endswith("/work")
    assert b.work_dir.endswith("/work")
    assert a.work_dir.rsplit("/", 1)[0] != b.work_dir.rsplit("/", 1)[0]


def test_chat_dir_names_are_sequential(tmp_path: Path) -> None:
    dirs = [allocate_task_dirs(tmp_path, f"session-{i}") for i in range(3)]
    names = [Path(d.work_dir).parent.name for d in dirs if d is not None]
    assert names == ["chat-1", "chat-2", "chat-3"]


def test_real_session_id_not_in_path(tmp_path: Path) -> None:
    secret = "super-secret-uuid-1234567890"
    dirs = allocate_task_dirs(tmp_path, secret)
    assert dirs is not None
    # The path must not contain the raw session id; only the slugified fragment
    # appears in the registry filename, and the chat dir is chat-<n>.
    assert secret not in dirs.work_dir
    assert secret not in dirs.outputs_dir
    # metadata.json under the chat root stores the real session id.
    chat_root = Path(dirs.work_dir).parent
    metadata = json.loads((chat_root / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["session_id"] == secret
    assert metadata["chat_id"].startswith("chat-")


def test_registry_persists_across_instances(tmp_path: Path) -> None:
    """A second call (simulating a pod restart) reuses the registered root."""
    first = allocate_task_dirs(tmp_path, "session-restart")
    assert first is not None
    # The registry file exists on the tenant root.
    reg = tmp_path / ".task-registry" / "session-restart.json"
    assert reg.is_file()
    record = json.loads(reg.read_text(encoding="utf-8"))
    assert record["root_dir"] == str(Path(first.work_dir).parent.resolve())
    # Second call hits the registry and returns the same dirs.
    second = allocate_task_dirs(tmp_path, "session-restart")
    assert second is not None
    assert second.work_dir == first.work_dir


def test_hostile_session_id_never_becomes_a_path(tmp_path: Path) -> None:
    hostile = "../../etc/passwd"
    dirs = allocate_task_dirs(tmp_path, hostile)
    assert dirs is not None
    resolved = Path(dirs.work_dir).resolve()
    # Must stay under the tenant root.
    assert resolved.is_relative_to(tmp_path.resolve())
    assert ".." not in Path(dirs.work_dir).parts


def test_work_and_outputs_dirs_exist(tmp_path: Path) -> None:
    dirs = allocate_task_dirs(tmp_path, "s-1")
    assert dirs is not None
    assert Path(dirs.work_dir).is_dir()
    assert Path(dirs.outputs_dir).is_dir()


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("simple-id", "simple-id"),
        ("", "default"),
        (None, "default"),
        ("with spaces", "with-spaces"),
        ("a/b\\c", "a-b-c"),
        ("CON", "task-CON"),
        ("café", "café"),  # NFKC keeps accented letters as word chars
        ("---", "default"),  # reduces to empty after strip
    ],
)
def test_slugify_session(raw: str | None, expected: str) -> None:
    assert slugify_session(raw) == expected
