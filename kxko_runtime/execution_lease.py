"""Per-task execution leases that stop the agent repeating identical actions.

An *execution lease* records the action signatures a task has already attempted
within the current cycle. When the small model (or a fallback planner) keeps
choosing the same failing action, the lease blocks the repeat and forces a
strategy switch instead of an endless no-progress loop.

Leases are in-memory and short-lived: they are cleared when a task completes,
is paused, or when a genuinely different action succeeds.  They complement the
persistent ``action_failure`` event store, which survives across restarts.
"""
from __future__ import annotations

import hashlib
import json
import threading
from typing import Any


def _action_signature(action: Any) -> str:
    if not isinstance(action, dict):
        return hashlib.sha256(b"non-dict-action").hexdigest()
    canonical = json.dumps(action, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ExecutionLease:
    """Track attempted action signatures per task within a single cycle."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # task_id -> set of action signatures attempted this cycle
        self._attempted: dict[str, set[str]] = {}
        # task_id -> set of action signatures that failed this cycle
        self._failed: dict[str, set[str]] = {}

    def is_attempted(self, task_id: str, action: Any) -> bool:
        signature = _action_signature(action)
        with self._lock:
            return signature in self._attempted.get(task_id, set())

    def is_failed(self, task_id: str, action: Any) -> bool:
        signature = _action_signature(action)
        with self._lock:
            return signature in self._failed.get(task_id, set())

    def record_attempt(self, task_id: str, action: Any) -> None:
        signature = _action_signature(action)
        with self._lock:
            self._attempted.setdefault(task_id, set()).add(signature)

    def record_failure(self, task_id: str, action: Any) -> None:
        signature = _action_signature(action)
        with self._lock:
            self._attempted.setdefault(task_id, set()).add(signature)
            self._failed.setdefault(task_id, set()).add(signature)

    def record_success(self, task_id: str, action: Any) -> None:
        """A successful attempt clears the failure mark for this signature."""
        signature = _action_signature(action)
        with self._lock:
            failures = self._failed.get(task_id)
            if failures is not None:
                failures.discard(signature)

    def clear_task(self, task_id: str) -> None:
        with self._lock:
            self._attempted.pop(task_id, None)
            self._failed.pop(task_id, None)

    def attempted_count(self, task_id: str) -> int:
        with self._lock:
            return len(self._attempted.get(task_id, set()))


# One lease table per process.  Direct kxko.py runs share it with the sync
# manager through the module-level singleton.
LEASE_TABLE = ExecutionLease()

__all__ = [
    "ExecutionLease",
    "LEASE_TABLE",
    "_action_signature",
]
