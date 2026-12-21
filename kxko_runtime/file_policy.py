"""Path policy for filesystem tools.

Kxko can work across the owner's accessible workspace and external project
folders, but files that commonly contain authentication material remain
unreadable and unmodifiable through agent file tools.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

EDITABLE_SUFFIXES = {
    ".bat", ".cfg", ".cmd", ".conf", ".css", ".csv", ".html", ".htm",
    ".ini", ".js", ".json", ".jsx", ".lua", ".md", ".mjs", ".ps1",
    ".py", ".rbxmx", ".rbxlx", ".sh", ".sql", ".svg", ".toml", ".ts",
    ".tsx", ".txt", ".xml", ".yaml", ".yml",
}

_SAFE_ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template"}
_PRIVATE_KEY_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".ppk", ".keystore"}
_CREDENTIAL_NAME = re.compile(
    r"(?:^|[._-])(?:secret|secrets|token|tokens|credential|credentials|private_key|privatekey)(?:[._-]|$)",
    re.IGNORECASE,
)
_PRIVATE_KEY_NAMES = {
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    "id_ed25519_sk", "id_ecdsa_sk",
    "service_account.json", "service-account.json",
    "application_default_credentials.json",
}


def repo_path_denial(path: str | Path, root: str | Path) -> str | None:
    """Deny known credential/key files without reinstating a workspace boundary."""
    raw = os.path.expandvars(str(path or "")).strip()
    if not raw:
        return None
    try:
        # Resolve existing symlinks so a harmless-looking filename cannot
        # bypass the rule by pointing at a protected credential file.
        candidate = Path(raw).resolve(strict=False)
    except (OSError, RuntimeError):
        candidate = Path(raw)
    name = candidate.name.casefold()
    suffix = candidate.suffix.casefold()

    if name in _SAFE_ENV_EXAMPLES:
        return None
    if name == ".env" or (name.startswith(".env.") and name not in _SAFE_ENV_EXAMPLES):
        return "Access denied: environment files may contain credentials or private configuration."
    if suffix in _PRIVATE_KEY_SUFFIXES:
        return "Access denied: private-key and certificate files are protected."
    if name in _PRIVATE_KEY_NAMES:
        return "Access denied: private-key files are protected."
    if _CREDENTIAL_NAME.search(name):
        return "Access denied: files with credential, secret or token names are protected."

    protected_directories = {".ssh", ".aws", ".azure", ".gnupg", "secrets", "credentials"}
    if any(part.casefold() in protected_directories for part in candidate.parts[:-1]):
        return "Access denied: credential-store directories are protected."
    return None


def is_repo_source_path(path: str | Path, root: str | Path) -> bool:
    """Return whether a path is not a protected credential/key path."""
    return repo_path_denial(path, root) is None


def is_repo_readable_path(path: str | Path, root: str | Path) -> bool:
    """Return whether a path is not a protected credential/key path."""
    return repo_path_denial(path, root) is None


__all__ = [
    "EDITABLE_SUFFIXES",
    "repo_path_denial",
    "is_repo_source_path",
    "is_repo_readable_path",
]
