"""SQLite connection and schema bootstrap primitives for Kxko.

The schema is owned here so the host module does not carry 170 lines of DDL
inline.  Callers supply the timestamp and prune callbacks, which keeps the
``kxko`` host in control of its configuration and mockable clock.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta


def connect(db_path, timeout: float = 15.0) -> sqlite3.Connection:
    """Open one SQLite connection with a busy timeout for concurrent writers."""
    con = sqlite3.connect(db_path, timeout=timeout)
    con.execute("PRAGMA busy_timeout = %d" % int(timeout * 1000))
    return con


@contextmanager
def connection(db_path, timeout: float = 15.0):
    """Open a SQLite connection with transaction handling and guaranteed close."""
    with closing(connect(db_path, timeout=timeout)) as con:
        with con:
            yield con


def prune_events(con, settings: dict, current_time: datetime | None = None) -> None:
    """Apply configured memory retention to the events table."""
    if settings["max_age_days"] == 0:
        con.execute("DELETE FROM events WHERE protected=0")
    else:
        current = current_time or datetime.now().astimezone()
        cutoff = (current - timedelta(days=settings["max_age_days"])).isoformat(timespec="seconds")
        con.execute(
            "DELETE FROM events WHERE protected=0 AND time IS NOT NULL AND julianday(time) < julianday(?)",
            (cutoff,),
        )

    max_events = settings["max_events"]
    if max_events == 0:
        con.execute("DELETE FROM events WHERE protected=0")
    else:
        con.execute(
            "DELETE FROM events WHERE protected=0 AND id NOT IN "
            "(SELECT id FROM events WHERE protected=0 ORDER BY id DESC LIMIT ?)",
            (max_events,),
        )


def bootstrap_database(con, *, timestamp, prune=None) -> None:
    """Create or migrate the Kxko schema inside an existing connection."""
    # WAL lets readers (desktop app, phone bridge, monitors) proceed while the
    # agent writes, and NORMAL sync avoids an fsync per memory event. Both are
    # persistent database settings; failure on exotic filesystems is harmless.
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.DatabaseError:
        pass
    con.execute("BEGIN IMMEDIATE")
    con.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY,
            time TEXT,
            category TEXT,
            content TEXT,
            protected INTEGER NOT NULL DEFAULT 0 CHECK(protected IN (0, 1))
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS goals (
            id INTEGER PRIMARY KEY,
            created TEXT,
            updated TEXT,
            description TEXT,
            status TEXT
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY,
            created TEXT,
            name TEXT,
            description TEXT,
            status TEXT
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS persistent_owner_tasks (
            goal_id INTEGER PRIMARY KEY,
            instruction TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            created TEXT NOT NULL,
            stopped_at TEXT,
            stop_reason TEXT,
            FOREIGN KEY(goal_id) REFERENCES goals(id) ON DELETE CASCADE
        )
    """)
    con.execute(
        "CREATE INDEX IF NOT EXISTS idx_persistent_owner_tasks_status "
        "ON persistent_owner_tasks(status, created)"
    )

    con.execute("""
        CREATE TABLE IF NOT EXISTS project_tasks (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            result TEXT NOT NULL DEFAULT '',
            sequence INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL,
            updated TEXT NOT NULL,
            completed TEXT,
            FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
    """)

    con.execute("""
        CREATE TABLE IF NOT EXISTS project_plans (
            project_id INTEGER PRIMARY KEY,
            completion_criteria TEXT NOT NULL DEFAULT '',
            blender_project_id TEXT,
            updated TEXT NOT NULL,
            FOREIGN KEY(project_id) REFERENCES projects(id) ON DELETE CASCADE
        )
    """)

    con.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied TEXT NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS agent_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    event_columns = {
        row[1] for row in con.execute("PRAGMA table_info(events)").fetchall()
    }
    if "protected" not in event_columns:
        con.execute(
            "ALTER TABLE events ADD COLUMN protected INTEGER NOT NULL DEFAULT 0 CHECK(protected IN (0, 1))"
        )
    con.execute(
        "UPDATE events SET protected=1 WHERE LOWER(category) IN ('identity', 'identity_memory')"
    )
    con.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, applied) VALUES (?, ?)",
        (1, timestamp()),
    )

    goal_columns = {
        row[1] for row in con.execute("PRAGMA table_info(goals)").fetchall()
    }
    if "updated" not in goal_columns:
        con.execute("ALTER TABLE goals ADD COLUMN updated TEXT")
    con.execute("UPDATE goals SET updated=created WHERE updated IS NULL OR updated=''")
    con.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, applied) VALUES (?, ?)",
        (2, timestamp()),
    )
    con.execute("""
        CREATE TABLE IF NOT EXISTS phone_outbox (
            id TEXT PRIMARY KEY,
            command TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            sent_at TEXT,
            attempts INTEGER NOT NULL DEFAULT 0
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS phone_inbox (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            message_type TEXT NOT NULL,
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            processed_at TEXT
        )
    """)
    con.execute("CREATE INDEX IF NOT EXISTS phone_inbox_pending ON phone_inbox(processed_at, created_at)")
    con.execute("""
        CREATE TABLE IF NOT EXISTS desktop_conversations (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT 'New chat',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS desktop_messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
            body TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(conversation_id) REFERENCES desktop_conversations(id) ON DELETE CASCADE
        )
    """)
    con.execute("CREATE INDEX IF NOT EXISTS desktop_messages_order ON desktop_messages(conversation_id, created_at)")
    con.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, applied) VALUES (?, ?)",
        (3, timestamp()),
    )
    current_version = con.execute("PRAGMA user_version").fetchone()[0]
    if current_version < 3:
        con.execute("PRAGMA user_version=3")
    if prune is not None:
        prune(con)
