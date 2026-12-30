"""Prepare Skill Source SPI import paths for the Manager process."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_DIR_NAME = "skill_source"
_SDK_PACKAGES = ("e2a", "agent_gateway", "jiuwenswarm")


def skill_source_root() -> Path:
    """Return the vendored SPI SDK and extension tree shipped with Manager."""
    return Path(__file__).resolve().parents[5] / _DIR_NAME


def _candidate_roots() -> list[Path]:
    roots: list[Path] = [skill_source_root()]
    here = Path(__file__).resolve()
    for parent in here.parents:
        for candidate in (
            parent / _DIR_NAME,
            parent / "agent-runtime" / "applications" / "manager" / _DIR_NAME,
        ):
            if candidate not in roots:
                roots.append(candidate)
    return roots


def ensure_skill_source() -> Path:
    """Make the SPI SDK importable and return the skill_source root."""
    root = next((path for path in _candidate_roots() if (path / "sdk").is_dir()), None)
    if root is None:
        raise RuntimeError("skill source root not found")
    root = root.resolve()
    sdk = root / "sdk"
    for package in _SDK_PACKAGES:
        if not (sdk / package).is_dir():
            raise RuntimeError(f"skill source import package not found: {sdk / package}")
    sdk_path = str(sdk)
    if sdk_path not in sys.path:
        sys.path.append(sdk_path)
    os.environ.setdefault("JIUWENSWARM_EDITION", "enterprise")
    return root


def extension_search_dirs(root: Path | None = None) -> list[Path]:
    """Configured extension dirs first, followed by the builtin extensions dir."""
    root = root or ensure_skill_source()
    raw = os.getenv("MANAGER_SKILL_SOURCE_EXTENSION_DIRS", "")
    candidates = [Path(item.strip()).expanduser() for item in raw.split(";") if item.strip()]
    candidates.append(root / "extensions")
    dirs: list[Path] = []
    for path in candidates:
        resolved = path.resolve()
        if resolved not in dirs:
            dirs.append(resolved)
    return dirs
