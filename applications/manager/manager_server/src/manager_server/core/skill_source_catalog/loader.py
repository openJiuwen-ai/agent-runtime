"""Load SkillSourceExtension factories for Manager catalog search."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

from manager_server.core.skill_source_catalog.bootstrap import (
    ensure_skill_source,
    extension_search_dirs,
)
from manager_server.infrastructure.logger import get_logger

_log = get_logger(__name__)

_EXTENSIONS: dict[str, Any] | None = None


class _SkillSourceRegistry:
    """Minimal registry: only skill source factories are retained."""

    def __init__(self) -> None:
        self._skill_source_extensions: dict[str, Any] = {}

    def register_skill_source_extension(self, extension: Any) -> None:
        provider_type = str(getattr(extension, "provider_type", "") or "").strip()
        if not provider_type:
            raise ValueError("skill source provider_type must not be empty")
        if provider_type in self._skill_source_extensions:
            raise ValueError(f"skill source provider_type already registered: {provider_type}")
        self._skill_source_extensions[provider_type] = extension

    def get_skill_source_extension(self, provider_type: str) -> Any | None:
        return self._skill_source_extensions.get(str(provider_type or "").strip())

    def list_skill_source_extensions(self) -> list[Any]:
        return list(self._skill_source_extensions.values())

    def __getattr__(self, name: str) -> Any:
        if name.startswith("register_"):
            def _ignored(*_args: Any, **_kwargs: Any) -> None:
                return None

            setattr(self, name, _ignored)
            return _ignored
        raise AttributeError(name)


def _discover_extension_roots(search_dirs: list[Path]) -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()
    for base in search_dirs:
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir():
                continue
            if not (child / "extension.py").is_file():
                continue
            resolved = child.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            roots.append(resolved)
    return roots


def _load_extension_module(root: Path) -> Any:
    module_name = f"manager_skill_source_ext_{root.name}"
    entry = root / "extension.py"
    spec = importlib.util.spec_from_file_location(
        module_name,
        entry,
        submodule_search_locations=[str(root)],
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"failed to load skill source extension from {root}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


async def load_skill_source_extensions(*, force: bool = False) -> dict[str, Any]:
    """Scan extension dirs and register SkillSourceExtension factories."""
    global _EXTENSIONS
    if _EXTENSIONS is not None and not force:
        return _EXTENSIONS

    source_root = ensure_skill_source()
    registry = _SkillSourceRegistry()
    loaded: dict[str, Any] = {}
    for root in _discover_extension_roots(extension_search_dirs(source_root)):
        try:
            module = _load_extension_module(root)
            register = getattr(module, "register_extensions", None)
            if register is None:
                _log.warning("skip skill source extension without register_extensions", path=str(root))
                continue
            registered = register(registry)
            if hasattr(registered, "__await__"):
                registered = await registered
            for extension in registry.list_skill_source_extensions():
                provider_type = str(getattr(extension, "provider_type", "") or "").strip()
                if provider_type:
                    loaded[provider_type] = extension
        except Exception:  # noqa: BLE001
            _log.warning("failed to load skill source extension", path=str(root), exc_info=True)
    _EXTENSIONS = loaded
    _log.info("skill source extensions loaded", provider_types=sorted(loaded))
    return loaded


def reset_skill_source_extensions() -> None:
    """Test helper: drop cached factories."""
    global _EXTENSIONS
    _EXTENSIONS = None
