"""File policy for Kxko's filesystem tools.

The owner explicitly removed the path, file-type and protected-file gates.
Kxko may read and write any file the signed-in Windows account can access,
including its own repository, environment files, databases, VCS internals and
dependency trees. Nothing in this module denies a path any more.

The helpers stay in place because the host and its tests import them by name;
they now report "no restriction" so callers continue to work without special
cases. Backups, schema validation and compile/test rollback remain in place as
safety nets, not permission gates.
"""
from __future__ import annotations

from pathlib import Path

# Kept for compatibility with existing imports and descriptions. The owner
# removed the extension gate, so this set no longer restricts anything.
EDITABLE_SUFFIXES = {
    ".bat", ".cfg", ".cmd", ".conf", ".css", ".csv", ".html", ".htm",
    ".ini", ".js", ".json", ".jsx", ".lua", ".md", ".mjs", ".ps1",
    ".py", ".rbxmx", ".rbxlx", ".sh", ".sql", ".svg", ".toml", ".ts",
    ".tsx", ".txt", ".xml", ".yaml", ".yml",
}


def repo_path_denial(path: str | Path, root: str | Path) -> str | None:
    """Return no denial: the owner removed protected-path restrictions."""
    return None


def is_repo_source_path(path: str | Path, root: str | Path) -> bool:
    """All paths are treated as editable now that the gates are removed."""
    return True


def is_repo_readable_path(path: str | Path, root: str | Path) -> bool:
    """All paths are treated as readable now that the gates are removed."""
    return True


__all__ = [
    "EDITABLE_SUFFIXES",
    "repo_path_denial",
    "is_repo_source_path",
    "is_repo_readable_path",
]
