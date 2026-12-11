"""Persistent task-level action deduplication.

While :class:`ExecutionLease` blocks repeats within a single cycle, task
deduplication persists across cycles and restarts: if a task has already tried
an identical action and it failed, the dedup layer prevents re-execution on the
next cycle until the task's context changes (a new owner message, a repair, or
a successful different action).

The fingerprint combines the task id with a content hash of the action, so two
different tasks can legitimately try the same action, and the same task can
retry an action after its parameters change.
"""
from __future__ import annotations

import hashlib
import json
import threading
from typing import Any

from .execution_lease import _action_signature


def task_action_fingerprint(task_id: str, action: Any) -> str:
    """Stable fingerprint for ``(task_id, action)``."""
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id is required for deduplication")
    canonical = json.dumps(action, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]
    return "task:" + task_id + ":" + digest


class TaskDedup:
    """Remember which actions each task has already tried and failed.

    Entries are keyed by fingerprint and stored in memory for the current
    process, seeded from the persistent ``action_failure`` event store on
    construction.  A task can escape deduplication by changing its action
    parameters or by completing a different action successfully.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # fingerprint -> {"task_id": str, "signature": str, "failures": int}
        self._failed_fingerprints: dict[str, dict[str, Any]] = {}

    def seed_from_signatures(self, signatures) -> None:
        """Populate from a collection of signature hashes (best-effort).

        Persisted failures carry no task_id in the legacy event store, so they
        are recorded as task-agnostic legacy entries.  Task-specific dedup is
        populated as actions fail during this process lifetime.
        """
        with self._lock:
            for signature in signatures:
                if isinstance(signature, str):
                    self._failed_fingerprints.setdefault(
                        "legacy:" + signature,
                        {"task_id": None, "signature": signature, "failures": 1},
                    )

    def is_duplicate(self, task_id: str, action: Any) -> bool:
        fingerprint = task_action_fingerprint(task_id, action)
        with self._lock:
            return fingerprint in self._failed_fingerprints

    def record_failure(self, task_id: str, action: Any) -> None:
        fingerprint = task_action_fingerprint(task_id, action)
        signature = _action_signature(action)
        with self._lock:
            entry = self._failed_fingerprints.get(fingerprint)
            if entry is None:
                entry = {
                    "task_id": task_id,
                    "signature": signature,
                    "failures": 0,
                }
                self._failed_fingerprints[fingerprint] = entry
            entry["failures"] = int(entry.get("failures", 0)) + 1

    def clear_task(self, task_id: str) -> None:
        with self._lock:
            keys = [
                key
                for key, entry in self._failed_fingerprints.items()
                if entry.get("task_id") == task_id
            ]
            for key in keys:
                del self._failed_fingerprints[key]

    def failure_count(self, task_id: str, action: Any) -> int:
        fingerprint = task_action_fingerprint(task_id, action)
        with self._lock:
            return int(self._failed_fingerprints.get(fingerprint, {}).get("failures", 0))


# One dedup table per process, shared with the sync manager.
TASK_DEDUP = TaskDedup()

__all__ = [
    "TaskDedup",
    "TASK_DEDUP",
    "task_action_fingerprint",
]
