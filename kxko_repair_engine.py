"""Bounded NVIDIA-authored code repair: isolated clone, fixed validation, direct-main push.

NVIDIA supplies a unified diff, never shell commands. This module validates paths,
tests changes in a temporary clone, then makes a normal fast-forward-only push to main.
It never force-pushes, merges, deploys, or bypasses the high-confidence/no-approval gate.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any

MAX_PATCH_BYTES = 100_000
MAX_CHANGED_FILES = 12
ALLOWED_SUFFIXES = {".py", ".ts", ".js", ".md", ".sql"}
ALLOWED_ROOT_FILES = {
    "kxko.py", "sync_service.py", "kxko_recovery_supervisor.py",
    "roblox_studio_bridge.py", "roblox_visual_loop.py", "kxko_repair_engine.py",
}
ALLOWED_PREFIXES = (
    "kxko_runtime/", "tests/",
    "supabase/functions/kxko-agent-v2/",
    "supabase/functions/kxko-ai-assist/",
    "supabase/migrations/",
)
DENIED_PARTS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    "secrets", "credentials",
}
DENIED_NAMES = {
    ".env", ".env.local", "config.json", "package-lock.json",
    "pnpm-lock.yaml", "yarn.lock", "deno.lock",
}


class RepairRejected(RuntimeError):
    pass


def _run(args: list[str], cwd: Path, timeout: int = 120) -> str:
    result = subprocess.run(
        args, cwd=cwd, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
    )
    output = result.stdout[-12000:]
    if result.returncode:
        raise RepairRejected(f"Command failed ({result.returncode}): {args[0]}\n{output}")
    return output


def _configure_git_identity(repo: Path) -> None:
    """Ensure isolated repair clones can create commits even without global Git identity."""
    def configured(key: str) -> str:
        result = subprocess.run(
            ["git", "config", "--get", key], cwd=repo,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", timeout=10,
        )
        return result.stdout.strip() if result.returncode == 0 else ""

    if not configured("user.name"):
        _run(["git", "config", "user.name", "Kxko Recovery Supervisor"], repo, 10)
    if not configured("user.email"):
        _run(["git", "config", "user.email", "kxko-recovery@users.noreply.github.com"], repo, 10)


def _verify_remote_main(repo: Path) -> str:
    """Confirm GitHub main points at the exact commit just pushed."""
    local_sha = _run(["git", "rev-parse", "HEAD"], repo, 10).strip()
    remote_lines = _run(["git", "ls-remote", "origin", "refs/heads/main"], repo, 30).splitlines()
    remote_sha = remote_lines[0].split()[0] if remote_lines and remote_lines[0].split() else ""
    if not remote_sha or remote_sha != local_sha:
        raise RepairRejected(
            "Push could not be verified on origin/main "
            f"(local={local_sha[:12]}, remote={remote_sha[:12] or 'missing'})."
        )
    return remote_sha


def _validate_repair_path(raw: str) -> str:
    if (
        not raw
        or raw.startswith("/")
        or "\\" in raw
        or any(char.isspace() for char in raw)
        or '"' in raw
    ):
        raise RepairRejected(f"Unsupported or unsafe patch path: {raw!r}")
    path = PurePosixPath(raw)
    normalized = path.as_posix()
    if normalized != raw or ".." in path.parts or "." in path.parts:
        raise RepairRejected(f"Unsafe patch path: {raw}")
    if path.name in DENIED_NAMES or any(part.lower() in DENIED_PARTS for part in path.parts):
        raise RepairRejected(f"Protected path cannot be changed: {raw}")
    if path.suffix.lower() not in ALLOWED_SUFFIXES and normalized not in ALLOWED_ROOT_FILES:
        raise RepairRejected(f"File type/path is outside the repair allowlist: {raw}")
    if normalized not in ALLOWED_ROOT_FILES and not normalized.startswith(ALLOWED_PREFIXES):
        raise RepairRejected(f"Path is outside the repair allowlist: {raw}")
    if normalized.startswith("supabase/migrations/") and not re.fullmatch(
        r"supabase/migrations/\d{14}_[a-z0-9_]+\.sql", normalized
    ):
        raise RepairRejected("Supabase migration filenames must use a 14-digit timestamp and a lowercase slug.")
    return normalized


def _changed_paths(diff: str) -> list[str]:
    """Accept simple regular-file edits/additions only; reject renames and metadata tricks."""
    if not diff.startswith("diff --git "):
        raise RepairRejected("Patch is not a standard git diff.")
    if any(marker in diff for marker in (
        "GIT binary patch", "Binary files ", "rename from ", "rename to ",
        "copy from ", "copy to ", "old mode ", "new mode ",
        "deleted file mode ", "Subproject commit ",
    )):
        raise RepairRejected("Binary, rename/copy, mode, deletion, or submodule patches are not supported.")

    blocks = re.split(r"(?m)^diff --git ", diff)
    paths: list[str] = []
    for block in blocks:
        if not block.strip():
            continue
        lines = block.splitlines()
        if not lines:
            continue
        header = "diff --git " + lines[0]
        match = re.fullmatch(r"diff --git a/([^ \t\r\n]+) b/([^ \t\r\n]+)", header)
        if not match:
            raise RepairRejected("Malformed or quoted git diff path header.")
        old_header, new_header = match.groups()
        if old_header != new_header:
            raise RepairRejected("Renaming files is not supported.")

        hunk_start = next(
            (index for index, line in enumerate(lines) if line.startswith("@@")),
            len(lines),
        )
        file_headers = lines[:hunk_start]
        old_markers = [line[4:] for line in file_headers if line.startswith("--- ")]
        new_markers = [line[4:] for line in file_headers if line.startswith("+++ ")]
        if len(old_markers) != 1 or len(new_markers) != 1:
            raise RepairRejected("Each diff block must contain exactly one old/new file marker.")

        is_new_file = old_markers[0] == "/dev/null"
        if new_markers[0] == "/dev/null":
            raise RepairRejected("Deleting files is not supported.")
        if new_markers[0] != "b/" + new_header:
            raise RepairRejected("The new-file marker does not match the git diff header.")
        if is_new_file:
            if "new file mode 100644" not in lines:
                raise RepairRejected("New files must use regular non-executable mode 100644.")
        elif old_markers[0] != "a/" + old_header:
            raise RepairRejected("The old-file marker does not match the git diff header.")

        paths.append(_validate_repair_path(new_header))

    if not paths or len(paths) > MAX_CHANGED_FILES or len(set(paths)) != len(paths):
        raise RepairRejected("Patch has no supported files, duplicate paths, or changes too many files.")
    return sorted(paths)


def _normalize_git_diff_path_prefixes(diff: str) -> str:
    """Normalize safe unprefixed git headers/markers to standard a/ and b/ paths."""
    lines = diff.splitlines()
    for index, line in enumerate(lines):
        if not line.startswith("diff --git "):
            continue
        match = re.fullmatch(r"diff --git ([^ \t]+) ([^ \t]+)", line)
        if not match:
            continue  # The strict validator below will reject malformed headers.
        old_token, new_token = match.groups()
        old_path = old_token[2:] if old_token.startswith("a/") else old_token
        new_path = new_token[2:] if new_token.startswith("b/") else new_token
        if (
            old_token.startswith("b/") or new_token.startswith("a/")
            or old_path != new_path or not old_path
            or old_path.startswith("/") or chr(92) in old_path
            or any(part in {"", ".", ".."} for part in old_path.split("/"))
            or any(char.isspace() for char in old_path) or '"' in old_path
        ):
            continue  # Leave unsafe/inconsistent input for the strict validator to reject.
        lines[index] = f"diff --git a/{old_path} b/{new_path}"
        end = next(
            (j for j in range(index + 1, len(lines)) if lines[j].startswith("diff --git ")),
            len(lines),
        )
        for marker_index in range(index + 1, end):
            item = lines[marker_index]
            if item.startswith("--- "):
                raw = item[4:].split("\t", 1)[0]
                if raw == "/dev/null" or raw.startswith("a/"):
                    continue
                if raw == old_path:
                    lines[marker_index] = "--- a/" + raw + item[4 + len(raw):]
            elif item.startswith("+++ "):
                raw = item[4:].split("\t", 1)[0]
                if raw == "/dev/null" or raw.startswith("b/"):
                    continue
                if raw == new_path:
                    lines[marker_index] = "+++ b/" + raw + item[4 + len(raw):]
    return "\n".join(lines)


def _extract_diff(payload: dict[str, Any]) -> str:
    """Extract a model-produced patch while accepting common JSON/fence wrappers.

    The downstream path allowlist, git apply --check, isolated tests, and normal
    fast-forward push remain mandatory; normalization never skips validation.
    """
    raw = payload.get("text", "")
    if not isinstance(raw, str):
        raise RepairRejected("Repair provider returned no textual patch response.")
    raw = raw.strip().lstrip("\ufeff")

    data: Any = None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        # Some model gateways prepend a short sentence or wrap JSON in a fence.
        decoder = json.JSONDecoder()
        for index, char in enumerate(raw):
            if char != "{":
                continue
            try:
                data, _ = decoder.raw_decode(raw[index:])
                break
            except ValueError:
                continue

    diff = data.get("unified_diff") if isinstance(data, dict) else None
    if not isinstance(diff, str):
        raise RepairRejected("Repair provider did not return JSON containing unified_diff.")

    diff = diff.strip().lstrip("\ufeff")
    # Strip a single Markdown code fence around the diff, not arbitrary prose.
    if diff.startswith("```"):
        lines = diff.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            diff = "\n".join(lines[1:-1]).strip()

    if not diff or len(diff.encode("utf-8")) > MAX_PATCH_BYTES:
        raise RepairRejected("Repair patch is empty or exceeds the size limit.")

    # Models sometimes emit a valid unified patch (---/+++/@@) but omit the
    # Git-specific diff --git preamble. Add only that missing metadata for a
    # single regular-file patch. git apply --check and the path validator still
    # decide whether it is safe and applicable.
    if diff.startswith("--- "):
        lines = diff.splitlines()
        if len(lines) < 3 or not lines[0].startswith("--- ") or not lines[1].startswith("+++ "):
            raise RepairRejected("Unified patch is missing its old/new file headers.")
        old_path = lines[0][4:].split("\t", 1)[0]
        new_path = lines[1][4:].split("\t", 1)[0]
        if new_path == "/dev/null":
            raise RepairRejected("Deleting files is not supported.")
        if old_path == "/dev/null":
            path = new_path[2:] if new_path.startswith("b/") else new_path
            preamble = f"diff --git a/{path} b/{path}\nnew file mode 100644\n"
        else:
            # Some providers return ordinary unified headers without Git's
            # a/ and b/ prefixes. Normalize only an identical, unquoted path;
            # _changed_paths still applies the strict repository allowlist.
            if old_path.startswith("a/") and new_path.startswith("b/"):
                old_relative, new_relative = old_path[2:], new_path[2:]
            elif not old_path.startswith(("a/", "b/")) and not new_path.startswith(("a/", "b/")):
                old_relative, new_relative = old_path, new_path
            else:
                raise RepairRejected("Unified patch uses inconsistent old/new path prefixes.")
            if old_relative != new_relative:
                raise RepairRejected("Renaming files is not supported.")
            if (
                not old_relative or old_relative.startswith("/")
                or "\\\\" in old_relative or any(char.isspace() for char in old_relative)
                or '"' in old_relative or any(part in {"", ".", ".."} for part in old_relative.split("/"))
            ):
                raise RepairRejected("Unified patch contains an unsafe file path.")
            preamble = f"diff --git a/{old_relative} b/{old_relative}\n"
            lines[0] = f"--- a/{old_relative}"
            lines[1] = f"+++ b/{old_relative}"
        diff = preamble + "\n".join(lines)

    if diff.startswith("diff --git "):
        diff = _normalize_git_diff_path_prefixes(diff)
    if not diff.startswith("diff --git "):
        raise RepairRejected("Repair patch is not a standard unified git diff.")
    return diff + "\n"


def _validate_and_test(worktree: Path, paths: list[str]) -> str:
    python_files = [p for p in paths if p.endswith(".py")]
    ts_files = [p for p in paths if p.endswith(".ts")]
    js_files = [p for p in paths if p.endswith(".js")]
    test_files = [
        p for p in paths
        if p.startswith("tests/") and Path(p).name.startswith("test_")
    ]
    source_files = [p for p in paths if not p.startswith("tests/") and Path(p).suffix in {".py", ".ts", ".js"}]
    if source_files and not test_files:
        raise RepairRejected("Code changes must include at least one focused regression test.")
    for suffix, label in ((".py", "Python"), (".ts", "TypeScript"), (".js", "JavaScript")):
        changed_sources = [p for p in source_files if p.endswith(suffix)]
        matching_tests = [p for p in test_files if p.endswith(suffix)]
        if changed_sources and not matching_tests:
            raise RepairRejected(f"{label} changes require a focused {label} regression test.")
    for rel in paths:
        target = (worktree / rel).resolve()
        if worktree.resolve() not in target.parents:
            raise RepairRejected(f"Patch escaped worktree: {rel}")
        if target.exists() and not target.is_file():
            raise RepairRejected(f"Patch target is not a regular file: {rel}")
    if python_files:
        _run([sys.executable, "-m", "py_compile", *python_files], worktree, 120)
    if any(p.endswith(".py") for p in test_files):
        for test_file in test_files:
            if test_file.endswith(".py"):
                _run([
                    sys.executable, "-m", "unittest", "discover",
                    "-s", "tests", "-p", Path(test_file).name,
                ], worktree, 180)
    if ts_files:
        deno = _run(["where.exe", "deno"] if os.name == "nt" else ["which", "deno"], worktree, 10).splitlines()[0].strip()
        _run([deno, "check", *ts_files], worktree, 120)
        ts_tests = [p for p in test_files if p.endswith(".ts")]
        if ts_tests:
            _run([deno, "test", *ts_tests], worktree, 180)
        elif any(p not in test_files for p in ts_files):
            raise RepairRejected("TypeScript code changes require a focused Deno test.")
    if js_files:
        node = _run(["where.exe", "node"] if os.name == "nt" else ["which", "node"], worktree, 10).splitlines()[0].strip()
        for rel in js_files:
            _run([node, "--check", rel], worktree, 30)
        js_tests = [p for p in test_files if p.endswith(".js")]
        if js_files and not js_tests:
            raise RepairRejected("JavaScript code changes require a focused JavaScript test.")
        for rel in js_tests:
            _run([node, "--test", rel], worktree, 180)
    sql_files = [p for p in paths if p.startswith("supabase/migrations/") and p.endswith(".sql")]
    for rel in sql_files:
        sql = (worktree / rel).read_text(encoding="utf-8")
        sql = re.sub(r"(?m)^\s*--.*$", "", sql)
        sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.S).strip()
        if re.search(
            r"(?i)\b(DROP|TRUNCATE|DELETE|UPDATE|INSERT|GRANT|REVOKE|SECURITY\s+DEFINER|"
            r"CREATE\s+(OR\s+REPLACE\s+)?(FUNCTION|TRIGGER|EXTENSION|ROLE)|"
            r"ALTER\s+ROLE|COPY|EXECUTE)\b",
            sql,
        ):
            raise RepairRejected("Supabase migration contains a destructive, privileged, or executable SQL operation.")
        statements = [part.strip() for part in sql.split(";") if part.strip()]
        allowed = (
            r"(?is)^CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+[a-z0-9_.]+\s*\(",
            r"(?is)^ALTER\s+TABLE\s+[a-z0-9_.]+\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+[a-z0-9_]+\s+",
            r"(?is)^CREATE\s+(UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+[a-z0-9_]+\s+ON\s+[a-z0-9_.]+\s*\(",
            r"(?is)^ALTER\s+TABLE\s+[a-z0-9_.]+\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY$",
        )
        for statement in statements:
            if not any(re.match(pattern, statement) for pattern in allowed):
                raise RepairRejected("Supabase migration contains SQL outside the additive schema allowlist: " + statement[:180])
        if not statements:
            raise RepairRejected("Supabase migration is empty.")
    return "syntax checks, focused regression tests, and additive Supabase migration policy checks passed"


def apply_nvidia_repair(
    repo_root: Path,
    task_id: str,
    diagnosis: dict[str, Any],
    request_patch: Any,
    *,
    owner_approval_active: bool = False,
) -> dict[str, Any]:
    """Request, validate, test, and push one NVIDIA patch. Never merge or deploy."""
    analysis = diagnosis.get("analysis", {})
    if not isinstance(analysis, dict):
        raise RepairRejected("Diagnosis is not structured JSON.")
    if owner_approval_active:
        score = analysis.get("confidence_score")
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not 25 <= score <= 100:
            raise RepairRejected("Dashboard approval is active, but NVIDIA confidence is below 25% or missing.")
    elif analysis.get("confidence") != "high" or analysis.get("requires_owner_approval") is not False:
        raise RepairRejected("Diagnosis does not meet the high-confidence, no-approval gate.")
    patch_payload = request_patch(diagnosis)
    diff = _extract_diff(patch_payload)
    paths = _changed_paths(diff)

    safe_task = re.sub(r"[^a-zA-Z0-9-]", "-", task_id)[:32]
    temp_root = Path(tempfile.mkdtemp(prefix="kxko-nvidia-repair-"))
    repo = temp_root / "repo"
    try:
        # A separate clone avoids changing the live checkout or racing the
        # sync service's pull/restart loop while the repair is being tested.
        # Keep the clone on main: the owner explicitly requested verified fixes
        # be pushed directly, without opening a PR. The final push is ordinary
        # fast-forward-only Git behaviour; concurrent updates cause rejection.
        remote_url = _run(["git", "remote", "get-url", "origin"], repo_root, 20).strip()
        if not remote_url:
            raise RepairRejected("The repository has no origin remote.")
        _run(
            ["git", "clone", "--single-branch", "--branch", "main", remote_url, str(repo)],
            repo_root,
            300,
        )

        check = subprocess.run(
            ["git", "apply", "--check", "-"], cwd=repo, input=diff,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if check.returncode:
            raise RepairRejected("NVIDIA patch failed git apply --check: " + check.stdout[-4000:])
        applied = subprocess.run(
            ["git", "apply", "--"], cwd=repo, input=diff,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if applied.returncode:
            raise RepairRejected("NVIDIA patch failed to apply: " + applied.stdout[-4000:])

        _configure_git_identity(repo)
        status = _run(["git", "status", "--short", "--untracked-files=all"], repo, 20)
        actual = sorted(line[3:] for line in status.splitlines() if len(line) > 3)
        if actual != paths:
            raise RepairRejected(f"Patch changed unexpected paths. Expected {paths}; got {actual}")
        _run(["git", "diff", "--check"], repo, 30)
        verification = _validate_and_test(repo, paths)
        _run(["git", "diff", "--check"], repo, 30)
        _run(["git", "add", "--", *paths], repo, 30)
        _run(["git", "commit", "-m", f"Apply NVIDIA-verified repair for {safe_task}"], repo, 60)
        _run(["git", "push", "origin", "HEAD:main"], repo, 180)
        pushed_sha = _verify_remote_main(repo)
        return {
            "status": "verified_main_pushed",
            "branch": "main",
            "pushed_to_main": True,
            "pushed_commit": pushed_sha,
            "changed_files": paths,
            "verification": verification,
            "force_pushed": False,
            "deployed": False,
        }
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
