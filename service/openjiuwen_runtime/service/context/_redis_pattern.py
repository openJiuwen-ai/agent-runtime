# coding: utf-8
"""Redis SCAN patterns for namespaced keys."""


def namespace_pattern(prefix: str, pattern: str) -> str:
    """Escape the literal prefix while preserving the caller's Redis glob."""
    if not prefix:
        return pattern
    escaped = "".join("\\" + char if char in "\\*?[]" else char for char in prefix)
    return f"{escaped}:{pattern}"
