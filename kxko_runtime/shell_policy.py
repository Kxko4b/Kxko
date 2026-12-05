"""Conservative approval policy for the Windows shell tool."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any


def _expand_environment(value: str) -> str:
    """Expand both POSIX and Windows environment-variable spellings."""
    expanded = os.path.expandvars(value)
    env = {key.casefold(): item for key, item in os.environ.items()}
    return re.sub(
        r"%([^%]+)%",
        lambda match: env.get(match.group(1).casefold(), match.group(0)),
        expanded,
    )


def references_retired_v2_path(command: str) -> bool:
    """Detect an exact path segment naming the permanently retired repos/V2 project."""
    normalized = str(command or "").replace("\\", "/").casefold()
    return re.search(
        r"(?:^|/)repos/v2(?=$|[/\\s\\\"'=:])",
        normalized,
    ) is not None


def shell_approval_reason(
    action: dict[str, Any],
    *,
    allowed_root: str | Path,
    base_directory: str | Path | None = None,
) -> str | None:
    """Return a human-readable reason when a command needs exact owner approval.

    Relative working directories are resolved from the same directory the
    executor uses, then checked against the broader permitted installation root.
    """
    if action.get("type") != "run_shell":
        return None

    raw_cwd = _expand_environment(str(action.get("cwd") or "."))
    cwd = Path(raw_cwd).expanduser()
    if not cwd.is_absolute():
        cwd = Path(base_directory or allowed_root) / cwd
    try:
        cwd.resolve().relative_to(Path(allowed_root).resolve())
    except ValueError:
        return "The command working directory is outside the Kxko installation and workspace."

    command = str(action.get("command") or "").strip()
    if not command:
        return "The shell command is empty."
    if len(command) > 5000:
        return "The shell command is unusually long and needs review."

    # Chaining, redirection and dynamic evaluation defeat simple command checks.
    if any(token in command for token in (";", "&&", "||", "&", "|", ">", "<", "`", "$(", "\n", "\r")):
        return "The command uses chaining, redirection or dynamic evaluation."

    risky = (
        r"\b(?:remove-item|del(?:ete)?|erase|rmdir|rd|format|clear-content|set-content|out-file|add-content|move-item|copy-item|rename-item)\b",
        r"\b(?:reg(?:\.exe)?)\s+(?:add|delete|import|load|unload)\b",
        r"\b(?:net\s+(?:user|localgroup)|net1\s+(?:user|localgroup))\b",
        r"\b(?:schtasks|sc\.exe|taskkill|stop-process|stop-service|restart-service|set-service)\b",
        r"\b(?:shutdown|restart-computer|stop-computer|set-executionpolicy|set-mppreference)\b",
        r"\b(?:invoke-webrequest|invoke-restmethod|start-bitstransfer|curl(?:\.exe)?|wget(?:\.exe)?|iwr|irm)\b",
        r"\b(?:invoke-expression|iex|start-process|winget\s+install|choco\s+install|scoop\s+install)\b",
        r"\b(?:pip|pip3|python\s+-m\s+pip|py\s+-m\s+pip)\s+install\b",
        r"\b(?:git\s+(?:push|commit|reset|clean|checkout|switch|merge|rebase|cherry-pick|tag))\b",
        r"\bgit\s+branch\s+(?:-[dD]|--delete)\b",
        r"\b(?:npm|pnpm|yarn)\s+(?:install|add|remove|uninstall|update|publish)\b",
        r"\b(?:docker|podman)\s+(?:run|rm|rmi|system\s+prune|compose\s+up|compose\s+down)\b",
    )
    lowered = command.casefold()
    external_path_markers = (
        r"[a-z]:\\",
        r"\\\\",
        r"%[a-z_][a-z0-9_]*%",
        r"\$env:[a-z_][a-z0-9_]*",
        r"\$[a-z_][a-z0-9_]*",
        r"(?:^|[\s/\\])\.\.(?:[\s/\\]|$)",
    )
    if any(re.search(pattern, lowered, re.IGNORECASE) for pattern in external_path_markers):
        return "The command references a path outside the checked working directory."

    if any(re.search(pattern, lowered, re.IGNORECASE) for pattern in risky):
        return "The command can modify, install, delete, publish or control system resources."

    safe = (
        r"^(?:python|python3|py)\s+(?:--version|-v|-m\s+(?:unittest|pytest|compileall|py_compile|ruff|mypy|pip\s+(?:show|list|check)))(?:\s|$)",
        r"^git\s+(?:status|diff|log|branch|rev-parse|show|ls-files)(?:\s|$)",
        r"^npm\s+(?:test|run\s+(?:build|test|lint|typecheck))(?::[a-z0-9:_-]+)?(?:\s|$)",
        r"^pnpm\s+(?:test|run\s+(?:build|test|lint|typecheck))(?::[a-z0-9:_-]+)?(?:\s|$)",
        r"^yarn\s+(?:test|build|lint|typecheck)(?:\s|$)",
        r"^deno\s+(?:check|test)(?:\s|$)",
        r"^node\s+(?:--version|--check)(?:\s|$)",
        r"^ollama\s+(?:list|ps)(?:\s|$)",
        r"^(?:get-command|get-childitem|gci|dir|ls|get-location|pwd|get-process|get-service|where\.exe)(?:\s|$)",
        r"^(?:cmd\s+/c\s+ver|echo\s+.+)$",
    )
    if any(re.match(pattern, lowered, re.IGNORECASE) for pattern in safe):
        return None
    return "This command is not in the autonomous safe-development allowlist and needs one-time owner approval."
