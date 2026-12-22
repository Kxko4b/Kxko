"""Persistent, conservative experience tracking for Kxko.

Tool success is a small execution signal, never proof of task quality. Human
feedback and independent evaluators can add stronger, explicitly labelled
signals later. This module deliberately does not train models automatically.
"""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone


SCHEMA = """
CREATE TABLE IF NOT EXISTS learning_experiences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    task_id TEXT,
    tool_name TEXT NOT NULL,
    action_fingerprint TEXT NOT NULL,
    outcome TEXT NOT NULL,
    reward REAL NOT NULL,
    reward_source TEXT NOT NULL,
    summary TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_learning_task
    ON learning_experiences(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_learning_tool
    ON learning_experiences(tool_name, created_at);
"""


def _safe_json(value, limit=1200):
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        encoded = str(value)
    return encoded[:limit]


def _fingerprint(action):
    # Hash canonical arguments so credentials or file contents are not stored.
    raw = _safe_json(action, limit=10000)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()


def execution_reward(result):
    """Return a modest execution signal; never infer task completion from it."""
    if isinstance(result, dict):
        if result.get("success") is True:
            return 1.0, "tool_execution"
        if result.get("success") is False or result.get("status") in {
            "failed", "error", "unavailable"
        }:
            return -2.0, "tool_execution"
    return 0.0, "tool_execution_uncertain"


class LearningStore:
    def __init__(self, database_path):
        self.database_path = str(database_path)

    def _connect(self):
        con = sqlite3.connect(self.database_path, timeout=10)
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        return con

    def record_tool_result(self, action, result, task_id=None):
        action = action if isinstance(action, dict) else {}
        tool_name = str(action.get("type") or action.get("tool") or "unknown")[:100]
        reward, source = execution_reward(result)
        if isinstance(result, dict):
            summary = str(
                result.get("error") or result.get("message") or
                result.get("status") or ("Tool succeeded" if reward > 0 else "Tool result recorded")
            )[:800]
        else:
            summary = "Tool result recorded; success was not independently established."
        metadata = {
            "has_structured_result": isinstance(result, dict),
            "reward_is_not_task_quality": True,
        }
        with self._connect() as con:
            cursor = con.execute(
                """INSERT INTO learning_experiences
                   (created_at, task_id, tool_name, action_fingerprint, outcome,
                    reward, reward_source, summary, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    datetime.now(timezone.utc).isoformat(),
                    str(task_id)[:200] if task_id is not None else None,
                    tool_name,
                    _fingerprint(action),
                    "success" if reward > 0 else "failure" if reward < 0 else "uncertain",
                    reward,
                    source,
                    summary,
                    json.dumps(metadata),
                ),
            )
            return int(cursor.lastrowid)

    def record_feedback(self, experience_id, rating, note=""):
        """Record explicit owner/evaluator feedback as a separate signal."""
        if isinstance(experience_id, bool) or not isinstance(experience_id, int) or experience_id <= 0:
            raise ValueError("experience_id must be a positive integer")
        if rating not in (-1, 0, 1):
            raise ValueError("rating must be -1, 0, or 1")
        reward = {-1: -10.0, 0: 0.0, 1: 10.0}[rating]
        with self._connect() as con:
            exists = con.execute(
                "SELECT 1 FROM learning_experiences WHERE id=?", (experience_id,)
            ).fetchone()
            if not exists:
                raise ValueError("Unknown learning experience")
            con.execute(
                """INSERT INTO learning_experiences
                   (created_at, task_id, tool_name, action_fingerprint, outcome,
                    reward, reward_source, summary, metadata_json)
                   SELECT ?, task_id, tool_name, action_fingerprint, ?, ?, 'explicit_feedback',
                          ?, ?
                   FROM learning_experiences WHERE id=?""",
                (
                    datetime.now(timezone.utc).isoformat(),
                    "positive" if rating > 0 else "negative" if rating < 0 else "neutral",
                    reward, str(note)[:800], json.dumps({"feedback_for": experience_id}),
                    experience_id,
                ),
            )
            return True

    def recent(self, limit=100):
        limit = max(1, min(int(limit), 1000))
        with self._connect() as con:
            rows = con.execute(
                """SELECT id, created_at, task_id, tool_name, outcome, reward,
                          reward_source, summary
                   FROM learning_experiences ORDER BY id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            dict(zip(
                ("id", "created_at", "task_id", "tool_name", "outcome",
                 "reward", "reward_source", "summary"), row
            ))
            for row in rows
        ]

    def export_preference_candidates(self, limit=1000):
        """Return only explicit positive/negative feedback pairs for review.

        No automatic DPO/SFT export is performed: tool success alone is not a
        verified preference and must not become training truth.
        """
        limit = max(1, min(int(limit), 5000))
        with self._connect() as con:
            rows = con.execute(
                """SELECT task_id, tool_name, action_fingerprint, reward, summary
                   FROM learning_experiences
                   WHERE reward_source='explicit_feedback'
                   ORDER BY id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {"task_id": r[0], "tool_name": r[1], "action_fingerprint": r[2],
             "reward": r[3], "summary": r[4], "reward_source": "explicit_feedback"}
            for r in rows
        ]
