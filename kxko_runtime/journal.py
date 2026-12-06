"""Durable task checkpoints independent of whichever model is active."""
from __future__ import annotations
import json
from contextlib import contextmanager
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any


class TaskJournal:
    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.ensure_schema()

    @contextmanager
    def _connect(self):
        con = sqlite3.connect(self.database_path, timeout=15)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def ensure_schema(self) -> None:
        with self._connect() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS runtime_tasks (
                task_id TEXT PRIMARY KEY,
                goal TEXT NOT NULL,
                status TEXT NOT NULL,
                plan_json TEXT NOT NULL DEFAULT '[]',
                checkpoint_json TEXT NOT NULL DEFAULT '{}',
                current_step INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                failure_signature TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )""")
            con.execute("CREATE INDEX IF NOT EXISTS idx_runtime_tasks_status ON runtime_tasks(status, updated_at)")

    def create(self, goal: str, plan: list[dict[str, Any]] | None = None, task_id: str | None = None) -> str:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("A task needs a non-empty goal")
        task_id = task_id or str(uuid.uuid4())
        stamp = time.time()
        with self._connect() as con:
            con.execute(
                "INSERT INTO runtime_tasks(task_id,goal,status,plan_json,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (task_id, goal.strip(), "active", json.dumps(plan or [], ensure_ascii=False), stamp, stamp),
            )
        return task_id

    def checkpoint(self, task_id: str, *, current_step: int, state: dict[str, Any], attempts: int | None = None) -> None:
        if current_step < 0:
            raise ValueError("current_step cannot be negative")
        with self._connect() as con:
            row = con.execute("SELECT attempts FROM runtime_tasks WHERE task_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            next_attempts = int(row["attempts"]) if attempts is None else max(0, int(attempts))
            con.execute(
                "UPDATE runtime_tasks SET current_step=?,checkpoint_json=?,attempts=?,updated_at=? WHERE task_id=?",
                (current_step, json.dumps(state, ensure_ascii=False), next_attempts, time.time(), task_id),
            )

    def set_status(self, task_id: str, status: str, failure_signature: str | None = None) -> None:
        if status not in {"active", "paused", "completed", "failed"}:
            raise ValueError("Unsupported task status")
        with self._connect() as con:
            changed = con.execute(
                "UPDATE runtime_tasks SET status=?,failure_signature=?,updated_at=? WHERE task_id=?",
                (status, failure_signature, time.time(), task_id),
            ).rowcount
            if not changed:
                raise KeyError(task_id)

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM runtime_tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["plan"] = json.loads(item.pop("plan_json"))
        item["checkpoint"] = json.loads(item.pop("checkpoint_json"))
        return item

    def active(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT task_id FROM runtime_tasks WHERE status='active' ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(100, int(limit))),),
            ).fetchall()
        return [self.get(row["task_id"]) for row in rows]
