"""Repository-aware file policy for Kxko's own source tree.

The original runtime treated the entire repository as hostile external storage:
every read or edit outside ``workspace/`` needed a separate phone approval. That
made self-maintenance practically impossible and pushed the agent into editing
throw-away workspace copies.

This module keeps a narrow, explicit boundary instead:

* normal source files inside the Kxko repository are editable by a task;
* credentials, databases, VCS internals, dependency trees, and the retired V2
  checkout remain denied;
* anything outside the repository still uses the existing one-time approval
  flow.
"""
from __future__ import annotations

from pathlib import Path

EDITABLE_SUFFIXES = {
    ".bat", ".cfg", ".cmd", ".conf", ".css", ".csv", ".html", ".htm",
    ".ini", ".js", ".json", ".jsx", ".lua", ".md", ".mjs", ".ps1",
    ".py", ".rbxmx", ".rbxlx", ".sh", ".sql", ".svg", ".toml", ".ts",
    ".tsx", ".txt", ".xml", ".yaml", ".yml",
}

_DENIED_PARTS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__",
    "memory", "backups", ".cache", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "dist", "build",
}
_DENIED_NAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "credentials.json", "secrets.json", "id_rsa", "id_ed25519",
}
_DENIED_SUFFIXES = {
    ".db", ".sqlite", ".sqlite3", ".pem", ".key", ".p12", ".pfx",
    ".pyc", ".pyo", ".log",
}
_DENIED_PREFIXES = (".env.",)


def _resolved(path: str | Path) -> Path:
    return Path(path).resolve()


def repo_path_denial(path: str | Path, root: str | Path) -> str | None:
    """Return a human-readable reason when a repo path must stay protected."""
    root_path = _resolved(root)
    try:
        target = _resolved(path)
        relative = target.relative_to(root_path)
    except (OSError, RuntimeError, ValueError):
        return "path is outside the Kxko repository"
    parts = tuple(part.casefold() for part in relative.parts)
    if not parts:
        return "the repository root itself is not a file target"
    if any(part in _DENIED_PARTS for part in parts):
        return "this path is a protected runtime, database, dependency, or VCS location"
    name = relative.name.casefold()
    if name in _DENIED_NAMES or name.startswith(_DENIED_PREFIXES):
        return "credential and environment files are never editable"
    if relative.suffix.casefold() in _DENIED_SUFFIXES:
        return "this file type can contain secrets, databases, logs, or compiled code"
    if len(parts) >= 2 and parts[0] == "repos" and parts[1] == "v2":
        return "the retired repos/V2 checkout is permanently blocked"
    if len(parts) >= 2 and parts[0] == "workspace" and parts[1] == "cycles":
        return "cycle bookkeeping paths must never be addressed directly"
    return None


def is_repo_source_path(path: str | Path, root: str | Path) -> bool:
    """True when a path is a safe, editable file inside the Kxko repository."""
    target = _resolved(path)
    if repo_path_denial(target, root) is not None:
        return False
    try:
        target.relative_to(_resolved(root))
    except ValueError:
        return False
    return target.is_file() or target.suffix.casefold() in EDITABLE_SUFFIXES


def is_repo_readable_path(path: str | Path, root: str | Path) -> bool:
    """True when a repository path is safe to read, including new source files."""
    return repo_path_denial(path, root) is None
