"""Tier B：纯 CLI 大厨的声明式接入（P2，建设中）。"""

from __future__ import annotations

from .paths import PathError, Predicate, parse_path, parse_predicate, resolve

__all__ = ["parse_path", "resolve", "Predicate", "parse_predicate", "PathError"]
