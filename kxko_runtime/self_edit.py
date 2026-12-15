"""Verified self-modification of Kxko's own source tree.

Kxko is allowed to maintain its own code. Editing ``kxko.py`` or a runtime
module is ordinary, reversible work, so it should not require the external-file
approval flow. It does need a safety net: every change is backed up, checked with
a real Python compile, optionally exercised with a focused unit test, and rolled
back automatically when a check fails. That turns "Kxko can change his own code"
into a reliable operation instead of a blind text replacement.

This is not an escape hatch: paths must stay inside the repository, the shared
file policy still blocks credentials, databases, VCS internals and dependency
trees, and only source-like files are editable.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

from .file_policy import EDITABLE_SUFFIXES, repo_path_denial

_MAX_SOURCE_BYTES = 2_000_000
_MAX_TEST_SECONDS = 300
_TEST_MODULE_RE = re.compile(r"^tests\.[A-Za-z0-9_]{1,120}$")
_SELF_EDITABLE_SUFFIXES = set(EDITABLE_SUFFIXES) | {".py"}


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


class SelfEditTool:
    """Apply, verify and (on failure) revert edits to Kxko's own repository."""

    def __init__(self, repo_root: Path, backup_root: Path):
        self.repo_root = Path(repo_root).resolve()
        self.backup_root = Path(backup_root).resolve()

    # ------------------------------------------------------------------
    # Path handling
    # ------------------------------------------------------------------
    def _target(self, path: str) -> Path:
        raw = str(path or "").strip()
        if not raw:
            raise ValueError("path is required.")
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.repo_root / candidate
        try:
            target = candidate.resolve()
        except OSError as error:
            raise ValueError("path could not be resolved: " + str(error)) from error
        try:
            relative = target.relative_to(self.repo_root)
        except ValueError as error:
            raise ValueError(
                "self-edit is limited to the Kxko repository; use the normal "
                "file or shell tools for other locations."
            ) from error
        denial = repo_path_denial(target, self.repo_root)
        if denial is not None:
            raise ValueError("this file cannot be self-edited: " + denial)
        if relative.suffix.casefold() not in _SELF_EDITABLE_SUFFIXES:
            raise ValueError(
                "only source and text files can be self-edited (got '"
                + (relative.suffix or "<none>") + "')."
            )
        return target

    def _backup(self, target: Path, original: bytes | None) -> Path | None:
        if original is None:
            return None
        relative = target.relative_to(self.repo_root)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        digest = hashlib.sha256(
            str(relative).encode("utf-8", "surrogatepass") + original
        ).hexdigest()[:8]
        directory = self.backup_root / (stamp + "-" + digest)
        destination = directory / relative
        _atomic_write_bytes(destination, original)
        return destination

    # ------------------------------------------------------------------
    # Verification
    # ------------------------------------------------------------------
    def _compile(self, target: Path) -> dict[str, Any]:
        if target.suffix.casefold() != ".py":
            return {"checked": False, "reason": "not a Python file"}
        completed = subprocess.run(
            [sys.executable, "-m", "py_compile", str(target)],
            cwd=str(self.repo_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )
        return {
            "checked": True,
            "success": completed.returncode == 0,
            "exit_code": completed.returncode,
            "output": (completed.stderr or completed.stdout or "").strip()[-4000:],
        }

    def _run_test(self, module: str) -> dict[str, Any]:
        wanted = str(module or "").strip()
        if not _TEST_MODULE_RE.fullmatch(wanted):
            raise ValueError(
                "test_module must be an existing module under tests/, for example "
                "'tests.test_self_edit_tool'."
            )
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "unittest", "-v", wanted],
                cwd=str(self.repo_root),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_MAX_TEST_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "module": wanted,
                "success": False,
                "error": "the focused test did not finish within "
                         + str(_MAX_TEST_SECONDS) + " seconds.",
            }
        return {
            "module": wanted,
            "success": completed.returncode == 0,
            "exit_code": completed.returncode,
            "output": (completed.stderr or completed.stdout or "").strip()[-8000:],
        }

    def _verify(
        self,
        target: Path,
        *,
        run_compile: bool,
        test_module: str | None,
    ) -> dict[str, Any]:
        report: dict[str, Any] = {}
        if run_compile:
            report["compile"] = self._compile(target)
            if report["compile"].get("checked") and not report["compile"].get("success"):
                return report
        if test_module:
            report["test"] = self._run_test(test_module)
        return report

    @staticmethod
    def _verification_failed(report: Mapping[str, Any]) -> bool:
        compile_result = report.get("compile")
        if isinstance(compile_result, Mapping) and compile_result.get("checked"):
            if not compile_result.get("success"):
                return True
        test_result = report.get("test")
        if isinstance(test_result, Mapping) and test_result.get("success") is not True:
            return True
        return False

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------
    def patch(
        self,
        path: str,
        old_text: str,
        new_text: str,
        *,
        replace_all: bool = False,
        run_compile: bool = True,
        test_module: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(old_text, str) or not old_text:
            raise ValueError("old_text is required for a patch.")
        if not isinstance(new_text, str):
            raise ValueError("new_text must be a string.")
        target = self._target(path)
        if not target.is_file():
            raise ValueError("the file does not exist yet; use operation='write' for a new file.")
        original = target.read_bytes()
        if len(original) > _MAX_SOURCE_BYTES:
            raise ValueError("file is larger than the 2 MB self-edit limit.")
        text = original.decode("utf-8")
        occurrences = text.count(old_text)
        if occurrences == 0:
            return {
                "success": False,
                "error_type": "old_text_not_found",
                "error": "old_text was not found in " + str(target) + ".",
                "path": str(target),
            }
        if occurrences > 1 and not replace_all:
            return {
                "success": False,
                "error_type": "ambiguous_patch",
                "error": "old_text occurs " + str(occurrences) + " times; "
                         "add more context or set replace_all=true.",
                "occurrences": occurrences,
                "path": str(target),
            }
        updated = text.replace(old_text, new_text, -1 if replace_all else 1)
        if updated == text:
            return {
                "success": False,
                "error_type": "unchanged_file_edit",
                "error": "the patch produced no change.",
                "path": str(target),
            }
        backup = self._backup(target, original)
        _atomic_write_bytes(target, updated.encode("utf-8"))
        try:
            report = self._verify(
                target, run_compile=run_compile, test_module=test_module
            )
        except Exception as error:  # launch/timeout failures still roll back
            report = {"verification_error": type(error).__name__ + ": " + str(error)}
        if self._verification_failed(report):
            _atomic_write_bytes(target, original)
            return {
                "success": False,
                "error_type": "self_edit_verification_failed",
                "error": "the change was rolled back because verification failed.",
                "path": str(target),
                "backup": str(backup) if backup else None,
                "rolled_back": True,
                "verification": report,
            }
        return {
            "success": True,
            "path": str(target),
            "relative_path": str(target.relative_to(self.repo_root)),
            "backup": str(backup) if backup else None,
            "replacements": occurrences if replace_all else 1,
            "verification": report,
            "next_step": (
                "Run the focused tests and then a broader suite before restarting Kxko. "
                "A running process keeps the old code until it is restarted."
                if target.suffix.casefold() == ".py"
                else "The edit is saved and verified."
            ),
        }

    def write(
        self,
        path: str,
        content: str,
        *,
        run_compile: bool = True,
        test_module: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content is required for a write.")
        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_SOURCE_BYTES:
            raise ValueError("content is larger than the 2 MB self-edit limit.")
        target = self._target(path)
        original = target.read_bytes() if target.is_file() else None
        if original is not None and len(original) > _MAX_SOURCE_BYTES:
            raise ValueError("existing file is larger than the 2 MB self-edit limit.")
        if original == encoded:
            return {
                "success": False,
                "error_type": "unchanged_file_edit",
                "error": "the content is identical to the current file.",
                "path": str(target),
            }
        backup = self._backup(target, original)
        _atomic_write_bytes(target, encoded)
        try:
            report = self._verify(
                target, run_compile=run_compile, test_module=test_module
            )
        except Exception as error:
            report = {"verification_error": type(error).__name__ + ": " + str(error)}
        if self._verification_failed(report):
            if original is None:
                try:
                    target.unlink()
                except OSError:
                    pass
            else:
                _atomic_write_bytes(target, original)
            return {
                "success": False,
                "error_type": "self_edit_verification_failed",
                "error": "the write was rolled back because verification failed.",
                "path": str(target),
                "backup": str(backup) if backup else None,
                "rolled_back": True,
                "verification": report,
            }
        return {
            "success": True,
            "path": str(target),
            "relative_path": str(target.relative_to(self.repo_root)),
            "created": original is None,
            "backup": str(backup) if backup else None,
            "verification": report,
        }

    def list_backups(self, path: str | None = None) -> dict[str, Any]:
        relative_filter = None
        if path:
            relative_filter = str(self._target(path).relative_to(self.repo_root))
        rows: list[dict[str, Any]] = []
        if self.backup_root.is_dir():
            for candidate in sorted(
                (item for item in self.backup_root.rglob("*") if item.is_file()),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            ):
                relative = candidate.relative_to(self.backup_root).parts[1:]
                relative_path = str(Path(*relative))
                if relative_filter and relative_path != relative_filter:
                    continue
                rows.append({
                    "path": relative_path,
                    "backup": str(candidate),
                    "size": candidate.stat().st_size,
                    "created_at": time.strftime(
                        "%Y-%m-%dT%H:%M:%S", time.localtime(candidate.stat().st_mtime)
                    ),
                })
                if len(rows) >= 50:
                    break
        return {"success": True, "backups": rows}

    def revert(self, path: str, backup: str | None = None) -> dict[str, Any]:
        target = self._target(path)
        relative_path = str(target.relative_to(self.repo_root))
        if backup:
            candidate = Path(backup).resolve()
            try:
                candidate.relative_to(self.backup_root)
            except ValueError as error:
                raise ValueError("the backup path is outside the self-edit backup directory.") from error
            if not candidate.is_file():
                raise ValueError("the requested backup does not exist.")
        else:
            rows = self.list_backups(str(target)).get("backups") or []
            if not rows:
                return {
                    "success": False,
                    "error_type": "no_backup",
                    "error": "no self-edit backup exists for " + relative_path + ".",
                    "path": str(target),
                }
            candidate = Path(rows[0]["backup"])
        data = candidate.read_bytes()
        _atomic_write_bytes(target, data)
        return {
            "success": True,
            "path": str(target),
            "relative_path": relative_path,
            "restored_from": str(candidate),
            "verification": self._verify(target, run_compile=True, test_module=None),
        }


__all__ = ["SelfEditTool"]
