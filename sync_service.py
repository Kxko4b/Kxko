#!/usr/bin/env python3
"""Safe GitHub-to-Windows sync for the Kxko workspace.

Phase 1 intentionally never commits or pushes local edits automatically.
Remote updates are applied only when the working tree is clean and Git can
fast-forward. A Git bundle backup is created before every update.
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BRANCH = "main"
REMOTE = "origin"
INTERVAL_SECONDS = 30
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoSync"
BACKUP_DIR = STATE_DIR / "backups"
LOG_FILE = STATE_DIR / "sync_service.log"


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


def short_status() -> str:
    result = git("status", "--short")
    return result.stdout.strip()


def make_backup() -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    BACKUP_DIR.mkdir(exist_ok=True)
    bundle = BACKUP_DIR / f"kxko-{stamp}.bundle"
    git("bundle", "create", str(bundle), "--all")
    return bundle


def sync_once() -> None:
    if not (ROOT / ".git").exists():
        raise RuntimeError(f"No Git repository found at {ROOT}")

    status = short_status()
    if status:
        logging.warning("Local changes detected; refusing to overwrite or auto-commit them.")
        logging.warning("Commit/push them manually, or resolve them before remote sync:")
        for line in status.splitlines():
            logging.warning("  %s", line)
        return

    logging.info("Checking %s/%s...", REMOTE, BRANCH)
    git("fetch", REMOTE, BRANCH)

    counts = git("rev-list", "--left-right", "--count",
                 f"HEAD...{REMOTE}/{BRANCH}").stdout.strip()
    ahead, behind = (int(x) for x in counts.split())

    if ahead and behind:
        logging.error("Branches have diverged (local ahead %s, remote ahead %s). "
                      "No changes applied; manual merge required.", ahead, behind)
        return
    if ahead:
        logging.warning("Local branch is ahead by %s commit(s). "
                        "Nothing pushed automatically.", ahead)
        return
    if behind == 0:
        logging.info("Already up to date.")
        return

    backup = make_backup()
    logging.info("Created backup: %s", backup)
    result = git("merge", "--ff-only", f"{REMOTE}/{BRANCH}", check=False)
    if result.returncode:
        logging.error("Fast-forward failed; no automatic conflict resolution attempted: %s",
                      result.stderr.strip())
        return

    logging.info("Updated local project by %s commit(s).", behind)


def main() -> int:
    parser = argparse.ArgumentParser(description="Safe Kxko GitHub sync service")
    parser.add_argument("--once", action="store_true", help="Run one sync check and exit")
    parser.add_argument("--interval", type=int, default=INTERVAL_SECONDS,
                        help="Polling interval in seconds (default: 30)")
    args = parser.parse_args()
    if args.interval < 10:
        parser.error("--interval must be at least 10 seconds")

    setup_logging()
    logging.info("Kxko sync service started. Project: %s", ROOT)
    logging.info("Mode: safe remote fast-forward; local edits are never auto-committed.")
    try:
        while True:
            try:
                sync_once()
            except Exception:
                logging.exception("Sync check failed; will retry.")
            if args.once:
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        logging.info("Stopped by user.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
