#!/usr/bin/env python3
"""Safe two-way GitHub sync for the Kxko Windows workspace.

Remote updates are fast-forward only and backed up first. Local changes are
committed/pushed only when --push-local is supplied. The service refuses
staged changes, unsupported file types, secrets/config files, and divergence.
"""
from __future__ import annotations

import argparse
import json
import datetime as dt
import logging
import os
import subprocess
import sys
import time
import signal
import re
import uuid
import shutil
import urllib.request
import urllib.error
from pathlib import Path
from phone_bridge import PhoneBridge

ROOT = Path(__file__).resolve().parent
BRANCH = "main"
REMOTE = "origin"
INTERVAL_SECONDS = 60
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoSync"
BACKUP_DIR = STATE_DIR / "backups"
LOG_FILE = STATE_DIR / "sync_service.log"
AGENT_LOG_FILE = STATE_DIR / "kxko_console.log"
SUPERVISOR_LOG_FILE = STATE_DIR / "recovery_supervisor.log"
MAX_LOG_FILE_BYTES = 5 * 1024 * 1024
CONTROL_FILE = STATE_DIR / "desktop_command.json"
STATUS_FILE = STATE_DIR / "desktop_status.json"

# Keep one sync manager per Windows logon session. The handle must remain open
# for the entire lifetime of the manager; Windows releases the mutex on exit.
_SYNC_MUTEX_HANDLE = None


def acquire_single_instance() -> bool:
    """Acquire a per-user Windows mutex; return False if another manager owns it."""
    global _SYNC_MUTEX_HANDLE
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes

    identity = str(ROOT).casefold().encode("utf-8")
    import hashlib
    suffix = hashlib.sha256(identity).hexdigest()[:16]
    name = f"Local\\KxkoSyncService-{suffix}"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel32.CreateMutexW
    create_mutex.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    create_mutex.restype = wintypes.HANDLE
    # Create without taking ownership, then explicitly wait. ERROR_ALREADY_EXISTS
    # only means the named mutex object exists; it does NOT prove another manager
    # owns it. This matters after a Windows restart/re-exec.
    handle = create_mutex(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    wait_for = kernel32.WaitForSingleObject
    wait_for.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait_for.restype = wintypes.DWORD
    WAIT_OBJECT_0 = 0x00000000
    WAIT_ABANDONED = 0x00000080
    WAIT_TIMEOUT = 0x00000102
    result = wait_for(handle, 0)
    if result in (WAIT_OBJECT_0, WAIT_ABANDONED):
        _SYNC_MUTEX_HANDLE = handle
        return True
    kernel32.CloseHandle(handle)
    if result == WAIT_TIMEOUT:
        logging.error("Another Kxko sync manager currently owns the single-instance lock; exiting.")
        return False
    raise ctypes.WinError(ctypes.get_last_error())


def release_single_instance() -> None:
    """Release the manager mutex during normal shutdown."""
    global _SYNC_MUTEX_HANDLE
    if _SYNC_MUTEX_HANDLE:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            kernel32.ReleaseMutex(_SYNC_MUTEX_HANDLE)
        finally:
            kernel32.CloseHandle(_SYNC_MUTEX_HANDLE)
            _SYNC_MUTEX_HANDLE = None

# Only ordinary source/documentation files may be auto-pushed.
ALLOWED_EXTENSIONS = {
    ".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".html", ".htm", ".css", ".scss", ".md", ".txt", ".json",
    ".yml", ".yaml", ".toml", ".ini", ".cfg", ".ps1", ".bat",
    ".cmd", ".sh", ".sql", ".xml", ".svg",
}
BLOCKED_NAMES = {
    ".env", "credentials", "secrets", "secret", "id_rsa",
    "id_ed25519", "known_hosts", "config.json",
}
BLOCKED_PARTS = {
    ".git", "__pycache__", "memory", "workspace", ".sync_backups",
    "backup", "backups", "quarantine", "node_modules",
}
BLOCKED_SUFFIXES = {
    ".pem", ".key", ".p12", ".pfx", ".db", ".sqlite", ".sqlite3",
    ".log", ".bak", ".tmp",
}


def load_bridge_environment() -> None:
    """Load only the phone-bridge secret from local ignored env files if absent."""
    if os.environ.get("KXKO_AGENT_SECRET", "").strip():
        return
    for env_path in (ROOT / ".env", ROOT / ".env.local"):
        try:
            if not env_path.is_file():
                continue
            for line in env_path.read_text(encoding="utf-8-sig").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                if key.strip() != "KXKO_AGENT_SECRET":
                    continue
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if value:
                    os.environ["KXKO_AGENT_SECRET"] = value
                    return
        except OSError:
            continue


def setup_logging() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(LOG_FILE, encoding="utf-8")],
    )


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args], cwd=ROOT, text=True, encoding="utf-8",
        errors="replace", capture_output=True,
    )
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip()
                           or f"git {' '.join(args)} failed")
    return result


def make_backup() -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    bundle = BACKUP_DIR / f"kxko-{stamp}.bundle"
    git("bundle", "create", str(bundle), "--all")
    return bundle


def is_generated_environment_path(path: str) -> bool:
    """Ignore local virtual environments and tool caches during source sync."""
    parts = [part.casefold() for part in Path(path).parts]
    return any(
        part.startswith(".venv")
        or part in {
            "venv", "env", "__pycache__", ".pytest_cache",
            ".mypy_cache", ".ruff_cache", ".cache",
        }
        for part in parts
    )


def changed_paths() -> list[str]:
    raw = git("status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    entries = raw.split("\0")
    paths: list[str] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        path = entry[3:]
        if not is_generated_environment_path(path):
            paths.append(path)
        # In porcelain -z rename/copy entries have a second NUL-delimited path.
        if entry[:2].strip() in {"R", "C"} and i < len(entries):
            second_path = entries[i]
            i += 1
            if not is_generated_environment_path(second_path):
                paths.append(second_path)
    return paths


def is_safe_path(path: str) -> bool:
    p = Path(path)
    name = p.name.lower()
    parts = {part.lower() for part in p.parts}
    if name in BLOCKED_NAMES or name.startswith(".env"):
        return False
    if p.suffix.lower() in BLOCKED_SUFFIXES:
        return False
    if any(part in BLOCKED_PARTS or part.startswith(".venv") for part in parts):
        return False
    if name.startswith("config.") and p.suffix.lower() == ".json":
        return False
    if p.suffix.lower() not in ALLOWED_EXTENSIONS:
        return False
    return True


def branch_counts() -> tuple[int, int]:
    counts = git("rev-list", "--left-right", "--count",
                 f"HEAD...{REMOTE}/{BRANCH}").stdout.strip()
    ahead, behind = (int(x) for x in counts.split())
    return ahead, behind


def has_staged_changes() -> bool:
    return git("diff", "--cached", "--quiet", check=False).returncode != 0


def push_local_changes() -> bool:
    paths = changed_paths()
    if not paths:
        return True

    unsafe = [p for p in paths if not is_safe_path(p)]
    if unsafe:
        logging.error("Local changes include files excluded from automatic upload:")
        for path in unsafe:
            logging.error("  %s", path)
        logging.error("Nothing was staged or uploaded. Review these files manually.")
        return False

    # Stage only explicitly enumerated safe paths; never use git add -A here.
    git("add", "--", *paths)
    staged = git("diff", "--cached", "--name-only", "-z").stdout.split("\0")
    staged = [p for p in staged if p]
    unsafe_staged = [p for p in staged if not is_safe_path(p)]
    if unsafe_staged:
        logging.error("Safety check rejected staged paths: %s", ", ".join(unsafe_staged))
        git("reset", check=False)
        return False

    if not staged:
        logging.info("No eligible local changes to upload.")
        return True

    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    message = f"Kxko sync: local changes {stamp}"
    git("commit", "-m", message)
    logging.info("Committed %s local file change(s).", len(staged))
    result = git("push", REMOTE, BRANCH, check=False)
    if result.returncode:
        logging.error("Push failed; local commit is preserved. Fetch and resolve before retrying: %s",
                      result.stderr.strip())
        return False
    logging.info("Local changes pushed to GitHub.")
    return True


def managed_agent_needs_start(agent: subprocess.Popen | None) -> bool:
    """Return whether the manager must launch or relaunch its child agent."""
    return agent is None or agent.poll() is not None


def sync_once(push_local: bool = False) -> bool:
    if not (ROOT / ".git").exists():
        raise RuntimeError(f"No Git repository found at {ROOT}")

    logging.info("Checking %s/%s...", REMOTE, BRANCH)
    git("fetch", REMOTE, BRANCH)

    ahead, behind = branch_counts()
    dirty_paths = changed_paths()
    staged = has_staged_changes()

    if ahead and behind:
        logging.error("Branches diverged (local ahead %s, remote ahead %s). "
                      "No changes applied; manual merge required.", ahead, behind)
        return False

    if dirty_paths:
        if not push_local:
            logging.warning("Local changes detected; auto-upload is disabled.")
            for path in dirty_paths:
                logging.warning("  %s", path)
            return False
        if staged:
            logging.warning("Staged changes already exist. Refusing to alter the index; "
                            "commit or unstage them manually.")
            return False
        if behind:
            logging.warning("GitHub is ahead by %s commit(s). Pull those changes first; "
                            "local edits were left untouched.", behind)
            return False
        if push_local:
            if not push_local_changes():
                return False
            ahead, behind = branch_counts()

    if behind:
        if ahead:
            logging.error("Cannot fast-forward while local commits are ahead.")
            return False
        backup = make_backup()
        logging.info("Created backup: %s", backup)
        result = git("merge", "--ff-only", f"{REMOTE}/{BRANCH}", check=False)
        if result.returncode:
            logging.error("Fast-forward failed; no automatic conflict resolution attempted: %s",
                          result.stderr.strip())
            return False
        logging.info("Updated local project by %s remote commit(s).", behind)
        return True

    if ahead:
        if not push_local:
            logging.warning("Local branch is ahead by %s commit(s); auto-push is disabled.", ahead)
            return False
        result = git("push", REMOTE, BRANCH, check=False)
        if result.returncode:
            logging.error("Push failed; local commits are preserved: %s", result.stderr.strip())
            return False
        logging.info("Pushed %s local commit(s) to GitHub.", ahead)
        return False

    logging.info("Already up to date.")
    return False



# Only repositories explicitly retained by the owner are synced into the workspace.
# V2 was permanently removed by the owner and must never be cloned or recreated.
SECONDARY_REPOSITORIES = (
    ("Kxko-brief", ROOT / "workspace" / "repos" / "Kxko-brief", "master",
     "git@github.com:Kxko4b/Kxko-brief.git"),
)


def repo_git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args], cwd=repo, text=True, encoding="utf-8",
        errors="replace", capture_output=True,
    )
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip()
                           or f"git {' '.join(args)} failed in {repo}")
    return result


def repo_changed_paths(repo: Path) -> list[str]:
    raw = repo_git(repo, "status", "--porcelain=v1", "-z",
                   "--untracked-files=all").stdout
    entries = raw.split("\0")
    paths: list[str] = []
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if not entry:
            continue
        paths.append(entry[3:])
        if entry[:2].strip() in {"R", "C"} and i < len(entries):
            paths.append(entries[i])
            i += 1
    return paths


def repo_backup(repo: Path, name: str) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    bundle = BACKUP_DIR / f"{name}-{stamp}.bundle"
    repo_git(repo, "bundle", "create", str(bundle), "--all")
    return bundle


def _quarantine_secondary_path(repo: Path, name: str, reason: str) -> Path:
    """Preserve a non-repository workspace path outside the live checkout."""
    quarantine_dir = STATE_DIR / "secondary_repo_quarantine"
    quarantine_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    destination = quarantine_dir / f"{name}-{reason}-{stamp}-{uuid.uuid4().hex[:8]}"
    os.replace(str(repo), str(destination))
    logging.warning("%s existing workspace path was preserved at %s.", name, destination)
    return destination


def clone_secondary_repository(name: str, repo: Path, branch: str, url: str) -> bool:
    """Clone to a temporary sibling, trying SSH then HTTPS, and publish atomically."""
    repo.parent.mkdir(parents=True, exist_ok=True)
    temporary = repo.with_name(repo.name + ".clone-" + uuid.uuid4().hex[:8])
    urls = [url]
    if url.startswith("git@github.com:"):
        urls.append("https://github.com/" + url.split(":", 1)[1])
    elif url.startswith("https://github.com/"):
        urls.append("git@github.com:" + url.removeprefix("https://github.com/"))
    errors = []
    try:
        for candidate in urls:
            result = subprocess.run(
                ["git", "clone", "--origin", REMOTE, "--branch", branch, candidate, str(temporary)],
                cwd=ROOT, text=True, encoding="utf-8", errors="replace", capture_output=True,
            )
            if result.returncode == 0:
                if repo.exists() or repo.is_symlink():
                    raise RuntimeError(f"{name} destination unexpectedly exists; refusing to replace it.")
                os.replace(str(temporary), str(repo))
                logging.info("Successfully cloned %s (%s) into %s using %s transport.",
                             name, branch, repo, "HTTPS" if candidate.startswith("https://") else "SSH")
                return True
            errors.append(f"{candidate}: {result.stderr.strip() or result.stdout.strip()}")
            if temporary.exists():
                shutil.rmtree(temporary, ignore_errors=True)
        logging.error("Could not clone %s using SSH or HTTPS: %s", name, " | ".join(errors))
        return False
    finally:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)


def sync_secondary_repository(name: str, repo: Path, branch: str, url: str) -> bool:
    repo.parent.mkdir(parents=True, exist_ok=True)
    logging.info("Ensuring workspace repository %s at %s (branch %s).", name, repo, branch)

    # A directory can exist without being a checkout (for example, if the
    # agent created placeholder files there). Preserve it, then clone the
    # canonical repository into the exact workspace path.
    is_checkout = False
    if repo.exists() or repo.is_symlink():
        probe = repo_git(repo, "rev-parse", "--show-toplevel", check=False) if repo.is_dir() else None
        if probe is not None and probe.returncode == 0:
            try:
                checkout_root = Path(probe.stdout.strip()).resolve()
                is_checkout = checkout_root == repo.resolve()
            except (OSError, RuntimeError):
                is_checkout = False

        if not is_checkout:
            preserved = _quarantine_secondary_path(repo, name, "non_git_workspace")
            logging.info("%s was not a Git checkout; preserved its contents before recloning.", name)
            if not clone_secondary_repository(name, repo, branch, url):
                if not repo.exists() and not repo.is_symlink():
                    os.replace(str(preserved), str(repo))
                    logging.warning("Restored the original %s workspace path after clone failure.", name)
                return False
            return True

    if not is_checkout:
        # The path did not exist before this cycle; create the canonical clone.
        return clone_secondary_repository(name, repo, branch, url)

    configured_url = repo_git(repo, "remote", "get-url", REMOTE, check=False)
    actual_url = configured_url.stdout.strip() if configured_url.returncode == 0 else ""
    normalized = lambda value: value.lower().removesuffix(".git").replace("https://github.com/", "").replace("git@github.com:", "")
    if not actual_url or normalized(actual_url) != normalized(url):
        logging.error("%s checkout remote mismatch (expected %s, found %s); refusing to sync the wrong repository.",
                      name, url, actual_url or "<missing>")
        return False

    logging.info("Checking secondary repository %s (%s/%s).", name, REMOTE, branch)
    repo_git(repo, "fetch", REMOTE, branch)
    counts = repo_git(
        repo, "rev-list", "--left-right", "--count", f"HEAD...{REMOTE}/{branch}"
    ).stdout.strip()
    ahead, behind = (int(value) for value in counts.split())
    dirty = repo_changed_paths(repo)
    staged = repo_git(repo, "diff", "--cached", "--quiet", check=False).returncode != 0

    if ahead and behind:
        logging.error("%s has diverged (local ahead %s, remote ahead %s); no changes applied.",
                      name, ahead, behind)
        return False

    if dirty:
        if staged:
            logging.error("%s has staged changes; refusing to alter its index.", name)
            return False
        if behind:
            logging.warning("%s has uncommitted changes while GitHub is ahead; "
                            "leaving both sides untouched.", name)
            return False
        unsafe = [path for path in dirty if not is_safe_path(path)]
        if unsafe:
            logging.error("%s contains files excluded from auto-upload: %s",
                          name, ", ".join(unsafe[:20]))
            return False
        repo_git(repo, "add", "--", *dirty)
        staged_paths = [
            path for path in repo_git(repo, "diff", "--cached", "--name-only", "-z").stdout.split("\0")
            if path
        ]
        if not staged_paths or any(not is_safe_path(path) for path in staged_paths):
            repo_git(repo, "reset", check=False)
            logging.error("%s staged-file safety check failed; nothing pushed.", name)
            return False
        stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        repo_git(repo, "commit", "-m", f"Kxko sync: {name} local changes {stamp}")
        logging.info("%s committed %s safe local file(s).", name, len(staged_paths))
        pushed = repo_git(repo, "push", REMOTE, branch, check=False)
        if pushed.returncode:
            logging.error("%s push failed; local commit is preserved: %s",
                          name, pushed.stderr.strip())
            return False
        logging.info("%s local changes pushed to GitHub.", name)
        return False

    if ahead:
        changed = repo_git(
            repo, "diff", "--name-only", f"{REMOTE}/{branch}..HEAD"
        ).stdout.splitlines()
        unsafe = [path for path in changed if not is_safe_path(path)]
        if unsafe:
            logging.error("%s has local commits containing excluded files: %s",
                          name, ", ".join(unsafe[:20]))
            return False
        pushed = repo_git(repo, "push", REMOTE, branch, check=False)
        if pushed.returncode:
            logging.error("%s push failed; local commits are preserved: %s",
                          name, pushed.stderr.strip())
            return False
        logging.info("%s pushed %s local commit(s).", name, ahead)
        return False

    if behind:
        backup = repo_backup(repo, name.lower().replace("-", "_"))
        logging.info("Backed up %s before pull: %s", name, backup)
        pulled = repo_git(repo, "merge", "--ff-only", f"{REMOTE}/{branch}", check=False)
        if pulled.returncode:
            logging.error("%s fast-forward failed; no automatic conflict resolution: %s",
                          name, pulled.stderr.strip())
            return False
        logging.info("%s pulled %s remote commit(s).", name, behind)
        return True

    logging.info("%s is up to date.", name)
    return False


def sync_secondary_repositories() -> bool:
    updated = False
    for name, repo, branch, url in SECONDARY_REPOSITORIES:
        try:
            updated = sync_secondary_repository(name, repo, branch, url) or updated
        except Exception:
            logging.exception("Secondary repository sync failed for %s.", name)
    return updated

def _rotate_agent_log() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if AGENT_LOG_FILE.exists() and AGENT_LOG_FILE.stat().st_size >= MAX_LOG_FILE_BYTES:
        previous = AGENT_LOG_FILE.with_suffix(".log.1")
        try:
            previous.unlink(missing_ok=True)
            AGENT_LOG_FILE.replace(previous)
        except OSError:
            logging.warning("Could not rotate Kxko console log; keeping current file.")



def unload_ollama_models():
    """Unload models currently resident in the local Ollama server."""
    endpoint = "http://127.0.0.1:11434"
    try:
        request = urllib.request.Request(
            endpoint + "/api/ps",
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            payload = json.loads(response.read().decode("utf-8"))
        models = payload.get("models", []) if isinstance(payload, dict) else []
    except Exception as exc:
        logging.info("Efficient mode: Ollama model inventory unavailable (%s).", exc)
        return "Ollama unavailable"

    unloaded = []
    failed = []
    for item in models:
        name = str(item.get("name") or item.get("model") or "").strip()
        if not name:
            continue
        body = json.dumps({
            "model": name,
            "prompt": "",
            "keep_alive": 0,
            "stream": False,
        }).encode("utf-8")
        request = urllib.request.Request(
            endpoint + "/api/generate",
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                response.read()
            unloaded.append(name)
        except Exception as exc:
            failed.append(name)
            logging.warning("Efficient mode: could not unload Ollama model %s (%s).", name, exc)

    if unloaded:
        logging.info("Efficient mode: requested unload of Ollama models: %s.", ", ".join(unloaded))
    if failed:
        logging.warning("Efficient mode: Ollama models not unloaded: %s.", ", ".join(failed))
    if not models:
        return "No Ollama models loaded"
    return "Unloaded " + str(len(unloaded)) + " Ollama model(s)" + (
        "; " + str(len(failed)) + " failed" if failed else ""
    )


def apply_agent_mode(process, mode):
    """Apply CPU and memory limits to the managed Kxko process tree."""
    if os.name != "nt" or process is None or process.poll() is not None:
        return "pending"
    import ctypes
    from ctypes import wintypes
    class CpuRate(ctypes.Structure):
        _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]
    class IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]
    class BasicLimitInformation(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]
    class ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimitInformation),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.SetPriorityClass.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    job = getattr(process, "_kxko_job", None)
    if mode == "efficient":
        if not job:
            kernel.CreateJobObjectW.restype = wintypes.HANDLE
            job = kernel.CreateJobObjectW(None, None)
            assigned = False
            if job:
                h = kernel.OpenProcess(0x0100 | 0x0200 | 0x1000, False, process.pid)
                if h:
                    try:
                        assigned = bool(kernel.AssignProcessToJobObject(job, h))
                    finally:
                        kernel.CloseHandle(h)
            if assigned:
                process._kxko_job = job
            else:
                if job: kernel.CloseHandle(job)
                job = None
        if job:
            info = CpuRate(0x1 | 0x4, 2500)  # hard cap at 25%
            kernel.SetInformationJobObject(job, 15, ctypes.byref(info), ctypes.sizeof(info))
            # Cap the combined memory of the Kxko job (agent + its children).
            memory = ExtendedLimitInformation()
            memory.BasicLimitInformation.LimitFlags = 0x100 | 0x200
            memory.ProcessMemoryLimit = 2 * 1024 * 1024 * 1024
            memory.JobMemoryLimit = 2 * 1024 * 1024 * 1024
            memory_ok = bool(kernel.SetInformationJobObject(
                job, 9, ctypes.byref(memory), ctypes.sizeof(memory)
            ))
        else:
            memory_ok = False
        h = kernel.OpenProcess(0x0200 | 0x1000, False, process.pid)
        if h:
            try: kernel.SetPriorityClass(h, 0x00004000)
            finally: kernel.CloseHandle(h)
        if job:
            return "25% CPU hard cap · " + ("2GB RAM job cap" if memory_ok else "RAM cap unavailable")
        return "below-normal priority · RAM cap unavailable"
    if job:
        # Clear both memory limits when returning to Full mode.
        memory = ExtendedLimitInformation()
        memory.BasicLimitInformation.LimitFlags = 0
        kernel.SetInformationJobObject(job, 9, ctypes.byref(memory), ctypes.sizeof(memory))
        info = CpuRate(0x1, 10000)
        kernel.SetInformationJobObject(job, 15, ctypes.byref(info), ctypes.sizeof(info))
    h = kernel.OpenProcess(0x0200 | 0x1000, False, process.pid)
    if h:
        try: kernel.SetPriorityClass(h, 0x00000020)
        finally: kernel.CloseHandle(h)
    return "unlimited"


def write_desktop_status(agent, mode, paused, sync_label, last_action):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    running = agent is not None and agent.poll() is None
    data = {
        "agent": "running" if running else ("stopped" if paused else "starting"),
        "pid": agent.pid if running else None,
        "mode": mode,
        "cpu_cap": getattr(agent, "_kxko_cpu_policy", "pending") if running else ("25% hard cap (next start)" if mode == "efficient" else "unlimited"),
        "memory_cap": (("2GB job limit" if "2GB RAM job cap" in getattr(agent, "_kxko_cpu_policy", "") else "unavailable") if mode == "efficient" else "unlimited") if running else ("2GB job limit (next start)" if mode == "efficient" else "unlimited"),
        "project": str(ROOT),
        "sync": sync_label,
        "last_action": last_action,
        "updated_at": dt.datetime.now().astimezone().isoformat(),
    }
    # Use a unique temporary file so a GUI/read operation cannot collide
    # with another status write. Windows may deny replacement briefly while
    # the Control Center has the previous JSON open; retry without killing
    # the supervisor if that happens.
    tmp = STATE_DIR / f"desktop_status.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_text(json.dumps(data), encoding="utf-8")
        for attempt in range(10):
            try:
                os.replace(tmp, STATUS_FILE)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.2)
    except PermissionError:
        logging.warning(
            "Could not update desktop status because the status file is locked; "
            "keeping the previous status and continuing supervision."
        )
    except OSError:
        logging.exception("Could not write desktop status; continuing supervision.")
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def handle_desktop_command(agent, mode, paused):
    if not CONTROL_FILE.exists():
        return agent, mode, paused, "none"
    try:
        data = json.loads(CONTROL_FILE.read_text(encoding="utf-8"))
        CONTROL_FILE.unlink(missing_ok=True)
    except (OSError, ValueError):
        return agent, mode, paused, "invalid command"
    action = str(data.get("action", "")).casefold()
    if action == "stop":
        if agent is not None: stop_agent(agent)
        logging.info("Desktop control: agent stopped; GitHub sync remains active.")
        return None, mode, True, "turned off"
    if action == "start":
        paused = False
        if managed_agent_needs_start(agent): agent = start_agent(mode)
        logging.info("Desktop control: agent started.")
        return agent, mode, paused, "started"
    if action == "restart":
        if agent is not None: stop_agent(agent)
        agent = start_agent(mode)
        logging.info("Desktop control: agent restarted.")
        return agent, mode, False, "restarted"
    if action == "mode":
        requested = str(data.get("mode", "full")).casefold()
        if requested in {"efficient", "full"}:
            mode = requested
            policy = apply_agent_mode(agent, mode) if agent is not None else "applied on next start"
            if agent is not None: agent._kxko_cpu_policy = policy
            if requested == "efficient":
                ollama_result = unload_ollama_models()
                logging.info("Desktop control: Efficient mode Ollama policy: %s.", ollama_result)
            logging.info("Desktop control: %s mode (%s).", mode, policy)
            return agent, mode, paused, mode + " mode"
    logging.warning("Desktop control: ignored unknown command %r.", action)
    return agent, mode, paused, "ignored command"


def start_recovery_supervisor() -> subprocess.Popen:
    """Launch the independent NVIDIA incident monitor and bounded repair worker."""
    command = [sys.executable, "-X", "faulthandler", str(ROOT / "kxko_recovery_supervisor.py")]
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    log_handle = open(SUPERVISOR_LOG_FILE, "a", encoding="utf-8", buffering=1)
    child_env = os.environ.copy()
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["PYTHONFAULTHANDLER"] = "1"
    process = subprocess.Popen(
        command, cwd=ROOT, creationflags=flags, env=child_env,
        stdout=log_handle, stderr=subprocess.STDOUT,
    )
    process._kxko_log_handle = log_handle
    logging.info("Started independent NVIDIA recovery supervisor (PID %s).", process.pid)
    return process


def stop_managed_process(process: subprocess.Popen | None, label: str) -> None:
    if process is None:
        return
    if process.poll() is None:
        logging.info("Stopping %s (PID %s).", label, process.pid)
        try:
            if os.name == "nt":
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                process.send_signal(signal.SIGINT)
            process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    handle = getattr(process, "_kxko_log_handle", None)
    if handle:
        handle.close()


def should_reload_recovery_supervisor_after_sync(updated: bool, paused: bool) -> bool:
    """Reload supervisor code after pulls without unpausing/restarting the owner agent."""
    return bool(updated and paused)


def recovery_supervisor_is_stale(
    process: subprocess.Popen | None,
    log_path: Path,
    started_at: float,
    *,
    now_monotonic: float | None = None,
    now_wall: float | None = None,
    stale_after: float = 900.0,
) -> bool:
    """Detect a live-but-stalled supervisor from its flushed log activity."""
    if process is None or process.poll() is not None:
        return False
    monotonic_now = time.monotonic() if now_monotonic is None else now_monotonic
    wall_now = time.time() if now_wall is None else now_wall
    try:
        last_activity = log_path.stat().st_mtime
    except OSError:
        return monotonic_now - started_at >= stale_after
    return wall_now - last_activity >= stale_after


def start_agent(mode: str = "full") -> subprocess.Popen:
    """Start Kxko and persist its stdout/stderr for remote diagnostics."""
    _rotate_agent_log()
    command = [sys.executable, str(ROOT / "kxko.py"), "--loop"]
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    log_handle = open(AGENT_LOG_FILE, "a", encoding="utf-8", buffering=1)
    child_env = os.environ.copy()
    # Flush every child print promptly so the log tailer can forward it
    # during the next sync interval instead of waiting for a full buffer.
    child_env["PYTHONUNBUFFERED"] = "1"
    process = subprocess.Popen(
        command, cwd=ROOT, creationflags=flags, env=child_env,
        stdout=log_handle, stderr=subprocess.STDOUT,
    )
    process._kxko_log_handle = log_handle
    policy = apply_agent_mode(process, mode)
    process._kxko_cpu_policy = policy
    logging.info("Started Kxko agent (PID %s, mode %s, %s); console output: %s.", process.pid, mode, policy, AGENT_LOG_FILE)
    return process


def _redact_console_text(value: str) -> str:
    """Redact common credential formats before console text leaves this PC."""
    patterns = [
        (r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+", r"\1[REDACTED]"),
        (r"(?i)((?:api[_-]?key|secret|password|access[_-]?token)\s*[:=]\s*)[^\s,;]+", r"\1[REDACTED]"),
        (r"(?i)\b(?:gsk_|sk-)[A-Za-z0-9_-]{12,}\b", "[REDACTED_API_KEY]"),
        (r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b", "[REDACTED_JWT]"),
    ]
    text = value
    for pattern, replacement in patterns:
        text = re.sub(pattern, replacement, text)
    return text

def forward_console_logs(bridge: PhoneBridge, offsets: dict[str, int]) -> None:
    """Forward bounded, redacted Kxko/sync output into the private activity feed."""
    if not bridge.enabled:
        return
    for label, path in (
        ("kxko_stdout_stderr", AGENT_LOG_FILE),
        ("sync_service", LOG_FILE),
        ("nvidia_recovery_supervisor", SUPERVISOR_LOG_FILE),
    ):
        try:
            if not path.exists():
                continue
            size = path.stat().st_size
            # On first observation, begin at the most recent bounded tail rather
            # than replaying days of old log data into the activity board.
            previous_offset = offsets.get(label, max(0, size - 12000))
            offset = 0 if size < previous_offset else previous_offset
            with path.open("rb") as stream:
                stream.seek(offset)
                raw = stream.read(12000)
                new_offset = stream.tell()
            if not raw:
                offsets[label] = new_offset
                continue
            message = _redact_console_text(raw.decode("utf-8", errors="replace"))
            if not message.strip():
                offsets[label] = new_offset
                continue
            bridge.add_activity(
                str(uuid.uuid4()),
                "powershell_console",
                f"Console log update: {label} ({len(message)} characters)",
                "info",
                {"source": label, "text": message, "redacted": True},
            )
            offsets[label] = new_offset
        except Exception as error:
            logging.warning("Console log forwarding failed for %s: %s", label, error)


def stop_agent(process: subprocess.Popen) -> None:
    """Ask the agent to stop cleanly before falling back to termination."""
    if process.poll() is not None:
        handle = getattr(process, "_kxko_log_handle", None)
        if handle:
            handle.close()
        return
    logging.info("Requesting a clean Kxko restart for the GitHub update.")
    try:
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGINT)
        process.wait(timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        logging.warning("Kxko did not stop cleanly; terminating its managed process.")
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    handle = getattr(process, "_kxko_log_handle", None)
    if handle:
        handle.close()
    job = getattr(process, "_kxko_job", None)
    if job:
        try:
            import ctypes
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(job)
        except Exception:
            pass
        process._kxko_job = None


def main() -> int:
    parser = argparse.ArgumentParser(description="Safe Kxko GitHub sync service")
    parser.add_argument("--once", action="store_true", help="Run one sync check and exit")
    parser.add_argument("--push-local", action="store_true",
                        help="Allow safe source/documentation changes to be committed and pushed")
    parser.add_argument("--manage-agent", action="store_true",
                        help="Launch Kxko and restart it after successfully pulling GitHub updates")
    parser.add_argument("--start-paused", action="store_true",
                        help="Start the manager and recovery supervisor without resuming the primary agent")
    parser.add_argument("--interval", type=int, default=INTERVAL_SECONDS,
                        help="Polling interval in seconds (default: 60)")
    args = parser.parse_args()
    if args.interval < 10:
        parser.error("--interval must be at least 10 seconds")

    setup_logging()
    if not acquire_single_instance():
        return 0
    load_bridge_environment()
    logging.info("Kxko sync service started. Project: %s", ROOT)
    logging.info("Local upload: %s", "ENABLED (filtered)" if args.push_local else "disabled")
    # Sync every configured repository before starting Kxko so the first workspace
    # listing already contains the connected owner repositories.
    agent = None
    recovery_supervisor = None
    bridge = PhoneBridge()
    logging.info("Phone bridge console forwarding: %s", "enabled" if bridge.enabled else "DISABLED (KXKO_AGENT_SECRET missing)")
    logging.info("Console sources: %s | %s | %s", AGENT_LOG_FILE, LOG_FILE, SUPERVISOR_LOG_FILE)
    recovery_supervisor_restart_delay = 10
    recovery_supervisor_next_start = 0.0
    recovery_supervisor_started_at = 0.0

    def ensure_recovery_supervisor() -> None:
        nonlocal recovery_supervisor
        nonlocal recovery_supervisor_restart_delay
        nonlocal recovery_supervisor_next_start
        nonlocal recovery_supervisor_started_at

        now = time.monotonic()
        if recovery_supervisor is not None and recovery_supervisor.poll() is None:
            if recovery_supervisor_is_stale(
                recovery_supervisor,
                SUPERVISOR_LOG_FILE,
                recovery_supervisor_started_at,
            ):
                logging.error(
                    "NVIDIA recovery supervisor is alive but has produced no log activity "
                    "for at least 900 seconds; restarting it. Diagnostics: %s.",
                    SUPERVISOR_LOG_FILE,
                )
                stop_managed_process(recovery_supervisor, "stalled NVIDIA recovery supervisor")
                recovery_supervisor = None
                recovery_supervisor_next_start = now + recovery_supervisor_restart_delay
                recovery_supervisor_restart_delay = min(
                    recovery_supervisor_restart_delay * 2, 300
                )
            else:
                # A supervisor that has remained healthy for a minute resets the
                # crash-loop backoff for any later, unrelated failure.
                if now - recovery_supervisor_started_at >= 60:
                    recovery_supervisor_restart_delay = 10
                return

        if recovery_supervisor is not None:
            exit_code = recovery_supervisor.poll()
            logging.error(
                "NVIDIA recovery supervisor exited (exit code %s). "
                "Diagnostics: %s. Restart backoff: %s seconds.",
                exit_code, SUPERVISOR_LOG_FILE, recovery_supervisor_restart_delay,
            )
            stop_managed_process(recovery_supervisor, "NVIDIA recovery supervisor")
            recovery_supervisor = None
            recovery_supervisor_next_start = now + recovery_supervisor_restart_delay
            recovery_supervisor_restart_delay = min(
                recovery_supervisor_restart_delay * 2, 300
            )

        if now < recovery_supervisor_next_start:
            return

        recovery_supervisor = start_recovery_supervisor()
        recovery_supervisor_started_at = now
        recovery_supervisor_next_start = 0.0

    if args.manage_agent:
        ensure_recovery_supervisor()
    log_offsets: dict[str, int] = {}
    mode, paused = "full", bool(args.start_paused)
    last_action = "manager started paused" if paused else "manager started"
    sync_label = "waiting for first check"
    try:
        while True:
            agent, mode, paused, last_action = handle_desktop_command(agent, mode, paused)
            write_desktop_status(agent, mode, paused, sync_label, last_action)
            updated = False
            # Keep the primary Kxko repository and secondary workspace repositories
            # independent: a failure syncing the main repo must never skip retained secondary repositories.
            try:
                updated = sync_once(push_local=args.push_local) or updated
                sync_label = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                logging.exception("Primary Kxko repository sync failed; continuing with secondary repositories.")

            try:
                updated = sync_secondary_repositories() or updated
            except Exception:
                logging.exception("Secondary repository sync pass failed; will retry.")
            finally:
                # Forward diagnostics even when GitHub fetch/sync fails.
                # Flush handlers first so the latest manager output is readable.
                for handler in logging.getLogger().handlers:
                    try:
                        handler.flush()
                    except Exception:
                        pass
                forward_console_logs(bridge, log_offsets)
            try:
                if args.manage_agent:
                    ensure_recovery_supervisor()
                    if should_reload_recovery_supervisor_after_sync(updated, paused):
                        # A paused primary agent must stay paused, but the
                        # independent supervisor still needs the freshly pulled
                        # repair code. Reload only that child process.
                        stop_managed_process(recovery_supervisor, "NVIDIA recovery supervisor")
                        recovery_supervisor = None
                        logging.info(
                            "GitHub update pulled while Kxko is paused; reloading "
                            "the recovery supervisor without resuming the primary agent."
                        )
                        ensure_recovery_supervisor()
                    if updated:
                        if agent is not None:
                            stop_agent(agent)
                            agent = None
                        stop_managed_process(recovery_supervisor, "NVIDIA recovery supervisor")
                        recovery_supervisor = None
                        logging.info(
                            "GitHub update pulled; restarting the sync manager%s.",
                            " while preserving the paused primary agent" if paused else "",
                        )
                        # Restart the manager itself so updates to its watchdog
                        # and lifecycle code take effect. Preserve pause explicitly:
                        # the new manager starts the recovery supervisor but must
                        # not launch/resume the primary agent.
                        release_single_instance()
                        restart_command = [
                            sys.executable,
                            str(ROOT / "sync_service.py"),
                            *sys.argv[1:],
                        ]
                        if paused and "--start-paused" not in restart_command:
                            restart_command.append("--start-paused")
                        subprocess.Popen(
                            restart_command,
                            cwd=str(ROOT),
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            close_fds=True,
                            creationflags=getattr(
                                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
                            ),
                        )
                        logging.info("Replacement sync manager process launched.")
                        return 0
                    elif not paused and managed_agent_needs_start(agent):
                        # Recover if Kxko exited before a later GitHub update arrived.
                        if agent is not None:
                            logging.error("Managed Kxko exited unexpectedly (exit code %s). Last output is in %s.", agent.poll(), AGENT_LOG_FILE)
                            last_action = f"crashed (exit {agent.poll()})"
                        logging.warning("Managed Kxko process is not running; starting it again.")
                        agent = start_agent(mode)
            except Exception:
                logging.exception("Agent supervision failed; will retry.")
            agent, mode, paused, cmd_action = handle_desktop_command(agent, mode, paused)
            if cmd_action != "none": last_action = cmd_action
            write_desktop_status(agent, mode, paused, sync_label, last_action)
            if args.once: break
            for _ in range(args.interval):
                time.sleep(1)
                agent, mode, paused, cmd_action = handle_desktop_command(agent, mode, paused)
                if cmd_action != "none": last_action = cmd_action
                if args.manage_agent:
                    ensure_recovery_supervisor()
                if args.manage_agent and not paused and managed_agent_needs_start(agent):
                    if agent is not None:
                        logging.error("Managed Kxko exited unexpectedly (exit code %s). Last output is in %s.", agent.poll(), AGENT_LOG_FILE)
                        last_action = f"crashed (exit {agent.poll()})"
                    logging.warning("Managed Kxko process is not running; starting it again.")
                    agent = start_agent(mode)
                write_desktop_status(agent, mode, paused, sync_label, last_action)
    except KeyboardInterrupt:
        logging.info("Stopped by user.")
    finally:
        if agent is not None and agent.poll() is None:
            stop_agent(agent)
        stop_managed_process(recovery_supervisor, "NVIDIA recovery supervisor")
        release_single_instance()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
