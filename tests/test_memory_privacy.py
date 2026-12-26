import contextlib
import hashlib
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class MemoryPrivacyTests(unittest.TestCase):
    def test_event_retention_preserves_identity_goals_and_projects(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.db"
            config = {"memory": {"max_events": 2, "max_age_days": 3650}}
            with patch.object(kxko, "DB", db_path), patch.object(kxko, "CONFIG", config):
                kxko.database()
                kxko.execute_action({"type": "create_goal", "description": "Keep this goal"})
                kxko.execute_action({"type": "register_project", "name": "Keep this project", "description": "project data"})
                kxko.remember("identity", "Kxko is a local companion with continuing interests.")
                kxko.remember("result", "event one")
                kxko.remember("result", "event two")
                kxko.remember("result", "event three")

                events = kxko.inspect_memory(20)
                categories = [row[2] for row in events]
                self.assertEqual(categories.count("result"), 2)
                self.assertIn("identity", categories)
                self.assertTrue(next(row[4] for row in events if row[2] == "identity"))
                self.assertEqual(kxko.get_goals()[0][1], "Keep this goal")
                self.assertEqual(kxko.get_projects()[0]["name"], "Keep this project")

    def test_age_retention_does_not_remove_protected_identity_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(kxko, "DB", Path(temp) / "memory.db"), \
                 patch.object(kxko, "CONFIG", {"memory": {"max_events": 20, "max_age_days": 3650}}):
                kxko.database()
                kxko.remember("result", "ordinary")
                kxko.remember("identity_memory", "Important identity context")
                with patch.object(kxko, "CONFIG", {"memory": {"max_events": 20, "max_age_days": 0}}):
                    with kxko.database_connection() as con:
                        kxko._prune_events(con)
                rows = kxko.inspect_memory(20)
                self.assertEqual([row[2] for row in rows], ["identity_memory"])

    def test_disabled_categories_block_new_writes_and_hide_old_reads(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.db"
            with patch.object(kxko, "DB", db_path), patch.object(kxko, "CONFIG", {}):
                kxko.database()
                kxko.remember("decision", "previous choice")
                with patch.object(kxko, "CONFIG", {"memory": {"disabled_categories": ["decision"]}}):
                    self.assertFalse(kxko.remember("decision", "new choice"))
                    self.assertNotIn("decision", [row[1] for row in kxko.get_memory(50)])
                    self.assertNotIn("decision", [row[2] for row in kxko.inspect_memory(50)])
                with kxko.database_connection() as con:
                    count = con.execute("SELECT COUNT(*) FROM events WHERE category='decision'").fetchone()[0]
                self.assertEqual(count, 1)

    def test_events_redact_sensitive_values_before_storage_and_inspection(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.db"
            secret = "Bearer token-should-not-survive"
            with patch.object(kxko, "DB", db_path), patch.object(kxko, "CONFIG", {}):
                kxko.database()
                kxko.remember("result", {
                    "browser_text": "Contact alex.private@example.com; password: hidden-value",
                    "authorization": secret,
                    "phone": "+1 (206) 555-0100",
                    "url": "https://example.test/?token=private-value",
                })
                with kxko.database_connection() as con:
                    stored = con.execute("SELECT content FROM events WHERE category='result'").fetchone()[0]
                inspected = kxko.inspect_memory(1)[0][3]
                for value in ("alex.private@example.com", "hidden-value", secret, "206) 555-0100", "private-value"):
                    with self.subTest(value=value):
                        self.assertNotIn(value, stored)
                        self.assertNotIn(value, inspected)

    def test_ipv4_addresses_are_preserved_while_phone_numbers_are_redacted(self):
        address = "127.0.0.1"
        phone = "+1 (206) 555-0100"
        value = "Preview: http://" + address + ":56986/; contact " + phone
        redacted = kxko.redact_sensitive(value)
        self.assertIn("http://" + address + ":56986/", redacted)
        self.assertNotIn(phone, redacted)
        self.assertIn("[REDACTED_PHONE]", redacted)

    def test_legacy_events_are_redacted_when_inspected(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(kxko, "DB", Path(temp) / "memory.db"), patch.object(kxko, "CONFIG", {}):
                kxko.database()
                with kxko.database_connection() as con:
                    con.execute(
                        "INSERT INTO events(time, category, content) VALUES (?, ?, ?)",
                        (kxko.now(), "result", "legacy contact old@example.com")
                    )
                self.assertNotIn("old@example.com", kxko.inspect_memory(1)[0][3])

    def test_memory_inspection_deletion_and_invalid_ids(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(kxko, "DB", Path(temp) / "memory.db"), patch.object(kxko, "CONFIG", {}):
                kxko.database()
                kxko.remember("reflection", "retain unless explicitly deleted")
                event_id = kxko.inspect_memory(1)[0][0]
                self.assertTrue(kxko.delete_memory(event_id))
                self.assertFalse(kxko.delete_memory(event_id))
                self.assertEqual(kxko.inspect_memory(20), [])
                for invalid in (0, -1, True, "1"):
                    with self.subTest(value=invalid), self.assertRaises(ValueError):
                        kxko.delete_memory(invalid)



class MigrationTests(unittest.TestCase):
    def test_existing_database_copy_migrates_without_losing_records_or_diary(self):
        # Build a small pre-migration database instead of depending on the
        # developer's real memory/kxko.db. This keeps the test hermetic while
        # still exercising the copy, migration and preservation guarantees.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original_db = root / "legacy-source.db"
            # sqlite3.Connection's context manager commits/rolls back but
            # does not close the handle. Close explicitly so Windows can
            # remove the temporary directory after the migration assertions.
            with contextlib.closing(sqlite3.connect(original_db)) as con:
                with con:
                    con.execute(
                        "CREATE TABLE events (id INTEGER PRIMARY KEY, time TEXT, category TEXT, content TEXT)"
                    )
                    con.execute(
                        "CREATE TABLE goals (id INTEGER PRIMARY KEY, created TEXT, description TEXT, status TEXT)"
                    )
                    con.execute(
                        "CREATE TABLE projects (id INTEGER PRIMARY KEY, created TEXT, name TEXT, description TEXT, status TEXT)"
                    )
                    con.execute(
                        "INSERT INTO events(time, category, content) VALUES (?, ?, ?)",
                        (kxko.now(), "identity", "existing identity"),
                    )
                    con.execute(
                        "INSERT INTO events(time, category, content) VALUES (?, ?, ?)",
                        (kxko.now(), "result", "existing result"),
                    )
                    con.execute(
                        "INSERT INTO goals(created, description, status) VALUES (?, ?, ?)",
                        (kxko.now(), "existing goal", "active"),
                    )
                    con.execute(
                        "INSERT INTO projects(created, name, description, status) VALUES (?, ?, ?, ?)",
                        (kxko.now(), "existing project", "existing project data", "active"),
                    )

            workspace = root / "workspace"
            workspace.mkdir()
            diary_path = workspace / "diary.txt"
            diary_path.write_text("Existing diary entry.\\n", encoding="utf-8")
            diary_before = diary_path.read_bytes()
            original_hash = hashlib.sha256(original_db.read_bytes()).hexdigest()

            copied_db = root / "existing-copy.db"
            shutil.copy2(original_db, copied_db)
            config = {"memory": {"max_events": 100000, "max_age_days": 36500}}
            with (
                patch.object(kxko, "DB", copied_db),
                patch.object(kxko, "WORKSPACE", workspace),
                patch.object(kxko, "CONFIG", config),
            ):
                # The shared connection boundary performs the migration for
                # callers that enter before the normal application startup.
                with kxko.database_connection() as con:
                    con.execute(
                        "INSERT INTO events(time, category, content) VALUES (?, ?, ?)",
                        (kxko.now(), "identity", "migration identity"),
                    )
                    con.execute(
                        "INSERT INTO goals(created, description, status) VALUES (?, ?, ?)",
                        (kxko.now(), "migration goal", "active"),
                    )
                    con.execute(
                        "INSERT INTO projects(created, name, description, status) VALUES (?, ?, ?, ?)",
                        (kxko.now(), "migration project", "project data", "active"),
                    )
                    events_before = con.execute(
                        "SELECT id, time, category, content FROM events ORDER BY id"
                    ).fetchall()
                    goals_before = con.execute(
                        "SELECT id, created, description, status FROM goals ORDER BY id"
                    ).fetchall()
                    projects_before = con.execute(
                        "SELECT id, created, name, description, status FROM projects ORDER BY id"
                    ).fetchall()

                kxko.database()
                with kxko.database_connection() as con:
                    self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 3)
                    events_after = con.execute(
                        "SELECT id, time, category, content FROM events ORDER BY id"
                    ).fetchall()
                    goals_after = con.execute(
                        "SELECT id, created, description, status FROM goals ORDER BY id"
                    ).fetchall()
                    projects_after = con.execute(
                        "SELECT id, created, name, description, status FROM projects ORDER BY id"
                    ).fetchall()
                    migrated_identity = con.execute(
                        "SELECT protected FROM events WHERE category='identity' AND content='existing identity'"
                    ).fetchone()[0]
                    migrated_updated = con.execute(
                        "SELECT updated FROM goals WHERE description='existing goal'"
                    ).fetchone()[0]
                    versions = con.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    ).fetchall()
                    phone_tables = {
                        row[0] for row in con.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' "
                            "AND name IN ('phone_outbox','phone_inbox')"
                        ).fetchall()
                    }

                self.assertEqual(events_after, events_before)
                self.assertEqual(goals_after, goals_before)
                self.assertEqual(projects_after, projects_before)
                self.assertEqual(migrated_identity, 1)
                self.assertEqual(migrated_updated, goals_before[0][1])
                self.assertEqual(versions, [(1,), (2,), (3,)])
                self.assertEqual(phone_tables, {"phone_outbox", "phone_inbox"})

                # Migration is idempotent and preserves the same rows.
                kxko.database()
                with kxko.database_connection() as con:
                    self.assertEqual(
                        con.execute("SELECT COUNT(*) FROM events").fetchone()[0],
                        len(events_before),
                    )

            self.assertEqual(
                hashlib.sha256(original_db.read_bytes()).hexdigest(),
                original_hash,
            )
            self.assertEqual(diary_path.read_bytes(), diary_before)


if __name__ == "__main__":
    unittest.main()


