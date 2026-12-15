"""Shell policy for Kxko.

The owner explicitly removed the shell approval gate and the retired-path
restriction. Shell commands run directly through the normal executor; the
Windows account's own permissions are the only remaining boundary. The helpers
are retained so existing callers and imports keep working, and they now always
report "no restriction".
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def references_retired_v2_path(command: str) -> bool:
    """The retired-path restriction was removed at the owner's request."""
    return False


def shell_approval_reason(
    action: dict[str, Any],
    *,
    allowed_root: str | Path,
    base_directory: str | Path | None = None,
) -> str | None:
    """Return no approval reason: shell commands are no longer gated."""
    return None


__all__ = ["references_retired_v2_path", "shell_approval_reason"]
