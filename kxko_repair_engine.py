"""Bounded NVIDIA-authored code repair: isolated worktree, fixed validation, push-only PR handoff.

NVIDIA supplies a unified diff, never shell commands. This module owns every local
operation and only publishes a branch after path checks and tests pass.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MAX_PATCH_BYTES = 100_000
MAX_CHANGED_FILES = 12
ALLOWED_SUFFIXES = {".py", ".ts", ".js", ".md"}
ALLOWED_ROOT_FILES = {
    "kxko.py", "sync_service.py", "kxko_recovery_supervisor.py",
    "roblox_studio_bridge.py", "roblox_visual_loop.py", "kxko_repair_engine.py",
}
ALLOWED_PREFIXES = (
    "kxko_runtime/", "tests/",
    "supabase/functions/kxko-agent-v2/",
    "supabase/functions/kxko-ai-assist/",
)
DENIED_PARTS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    "migrations", "secrets", "credentials",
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


def _changed_paths(diff: str) -> list[str]:
    paths = []
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            path = line[6:].strip()
            if path != "/dev/null":
                paths.append(path)
    if not paths or len(set(paths)) > MAX_CHANGED_FILES:
        raise RepairRejected("Patch has no supported files or changes too many files.")
    for raw in paths:
        path = Path(raw)
        normalized = path.as_posix()
        if path.is_absolute() or ".." in path.parts or "\\" in raw:
            raise RepairRejected(f"Unsafe patch path: {raw}")
        if path.name in DENIED_NAMES or any(part.lower() in DENIED_PARTS for part in path.parts):
            raise RepairRejected(f"Protected path cannot be changed: {raw}")
        if path.suffix.lower() not in ALLOWED_SUFFIXES and normalized not in ALLOWED_ROOT_FILES:
            raise RepairRejected(f"File type/path is outside the repair allowlist: {raw}")
        if normalized not in ALLOWED_ROOT_FILES and not normalized.startswith(ALLOWED_PREFIXES):
            raise RepairRejected(f"Path is outside the repair allowlist: {raw}")
    return sorted(set(paths))


def _extract_diff(payload: dict[str, Any]) -> str:
    raw = payload.get("text", "")
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        data = {}
    diff = data.get("unified_diff") if isinstance(data, dict) else None
    if not isinstance(diff, str):
        raise RepairRejected("NVIDIA did not return JSON containing unified_diff.")
    diff = diff.strip()
    if not diff or len(diff.encode("utf-8")) > MAX_PATCH_BYTES:
        raise RepairRejected("NVIDIA patch is empty or exceeds the size limit.")
    if not diff.startswith("diff --git "):
        raise RepairRejected("NVIDIA patch is not a standard unified git diff.")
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
    return "syntax checks and focused regression tests passed"


def apply_nvidia_repair(
    repo_root: Path,
    task_id: str,
    diagnosis: dict[str, Any],
    request_patch: Any,
) -> dict[str, Any]:
    """Request, validate, test, and push one NVIDIA patch. Never merge or deploy."""
    analysis = diagnosis.get("analysis", {})
    if not isinstance(analysis, dict):
        raise RepairRejected("Diagnosis is not structured JSON.")
    if analysis.get("confidence") != "high" or analysis.get("requires_owner_approval") is not False:
        raise RepairRejected("Diagnosis does not meet the high-confidence, no-approval gate.")
    patch_payload = request_patch(diagnosis)
    diff = _extract_diff(patch_payload)
    paths = _changed_paths(diff)

    safe_task = re.sub(r"[^a-zA-Z0-9-]", "-", task_id)[:32]
    branch = f"nvidia/repair-{safe_task}-{int(time.time())}"
    worktree = Path(tempfile.mkdtemp(prefix="kxko-nvidia-repair-"))
    try:
        _run(["git", "worktree", "add", "-b", branch, str(worktree), "HEAD"], repo_root, 60)
        _run(["git", "apply", "--check", "-"], worktree, 30) if False else None
        check = subprocess.run(
            ["git", "apply", "--check", "-"], cwd=worktree, input=diff,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if check.returncode:
            raise RepairRejected("NVIDIA patch failed git apply --check: " + check.stdout[-4000:])
        applied = subprocess.run(
            ["git", "apply", "--"], cwd=worktree, input=diff,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if applied.returncode:
            raise RepairRejected("NVIDIA patch failed to apply: " + applied.stdout[-4000:])
        status = _run(["git", "status", "--short"], worktree, 20)
        actual = sorted(line[3:] for line in status.splitlines() if len(line) > 3)
        if actual != paths:
            raise RepairRejected(f"Patch changed unexpected paths. Expected {paths}; got {actual}")
        verification = _validate_and_test(worktree, paths)
        _run(["git", "add", "--", *paths], worktree, 30)
        _run(["git", "commit", "-m", f"Apply NVIDIA-verified repair for {safe_task}"], worktree, 60)
        _run(["git", "push", "-u", "origin", branch], worktree, 120)
        return {
            "status": "verified_branch_pushed",
            "branch": branch,
            "changed_files": paths,
            "verification": verification,
            "merged": False,
            "deployed": False,
        }
    finally:
        try:
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(worktree)],
                cwd=repo_root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", timeout=30,
            )
        except Exception:
            pass
