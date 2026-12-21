"""Regression tests for the Kxko foundation packages and new module layout."""

import json
import sqlite3
import tempfile
from contextlib import closing
import unittest
from datetime import datetime
from pathlib import Path

import kxko
from kxko_core import budget as core_budget
from kxko_core import clock as core_clock
from kxko_core import redaction as core_redaction
from kxko_core import settings as core_settings
from kxko_core import storage as core_storage
from kxko_runtime.agent import (
    ActionToolAdapter,
    AgentResult,
    ContinuousToolAgent,
    ToolSpec,
    filter_action_tools_for_task_scope,
    tool_specs_from_action_fields,
)
from kxko_runtime.agent_gateway import SupabaseToolTransport


class SettingsFoundationTests(unittest.TestCase):
    def test_missing_config_file_uses_defaults(self):
        with tempfile.TemporaryDirectory() as temp:
            config = core_settings.load_config(Path(temp) / "absent.json")
        self.assertEqual(config["provider"], "ollama")
        self.assertEqual(config["memory"]["max_events"], core_settings.DEFAULT_MEMORY_SETTINGS["max_events"])
        self.assertEqual(config["browser"], core_settings.DEFAULT_BROWSER_SETTINGS)

    def test_limits_reject_booleans_and_ceiling_overflows(self):
        with self.assertRaises(ValueError):
            core_settings.execution_limits({"execution_limits": {"max_cycle_seconds": True}})
        with self.assertRaises(ValueError):
            core_settings.execution_limits({"execution_limits": {"max_cycles_per_run": 10 ** 6}})

    def test_memory_and_browser_settings_validate(self):
        with self.assertRaises(ValueError):
            core_settings.memory_settings({"memory": {"redact_sensitive": False}})
        with self.assertRaises(ValueError):
            core_settings.browser_settings({"browser": {"max_redirects": 0}})

    def test_kxko_host_wrappers_still_resolve_defaults(self):
        self.assertEqual(kxko.execution_limits()["max_cycle_seconds"], 1800)
        self.assertIs(kxko.DEFAULT_CONFIG, core_settings.DEFAULT_CONFIG)
        self.assertEqual(kxko.redact_sensitive("a@b.com"), "[REDACTED_EMAIL]")


class ClockAndBudgetTests(unittest.TestCase):
    def test_clock_context_has_local_fields(self):
        context = core_clock.current_time_context()
        self.assertIn(context["day_part"], {"morning", "afternoon", "evening", "night"})
        self.assertIsInstance(context["unix_timestamp"], int)
        self.assertTrue(core_clock.now().endswith(("+00:00", "+01:00", "+02:00")) or "+" in core_clock.now() or "-" in core_clock.now())

    def test_budget_enforces_cycle_deadlines_and_counts(self):
        clock = iter([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0]).__next__
        limits = {
            "max_cycle_seconds": 5,
            "max_model_calls_per_cycle": 1,
            "max_action_attempts_per_cycle": 1,
            "model_call_timeout_seconds": 30,
        }
        budget = core_budget.ExecutionBudget(limits, clock=clock)
        budget.begin_model_call()
        budget.begin_action_attempt()
        budget.begin_selected_action()
        with self.assertRaises(core_budget.BudgetExceeded):
            budget.begin_model_call()
        with self.assertRaises(core_budget.BudgetExceeded):
            budget.begin_action_attempt()

    def test_budget_zero_remaining_raises(self):
        limits = {"max_cycle_seconds": 1, "max_model_calls_per_cycle": 5,
                  "max_action_attempts_per_cycle": 5, "model_call_timeout_seconds": 30}
        times = iter([0.0, 5.0, 5.0])
        budget = core_budget.ExecutionBudget(limits, clock=lambda: next(times))
        with self.assertRaises(core_budget.BudgetExceeded):
            budget.check_time()


class RedactionTests(unittest.TestCase):
    def test_redacts_secrets_emails_paths_and_truncates(self):
        text = core_redaction.redact_sensitive(
            "Authorization: Bearer abc.def.ghi user@example.com C:\\Users\\alice\\notes.txt"
        )
        self.assertNotIn("abc.def.ghi", text)
        self.assertNotIn("user@example.com", text)
        self.assertNotIn("alice", text)
        self.assertLessEqual(len(core_redaction.redact_sensitive("x" * 50, max_chars=10)), 10)

    def test_serialises_structured_content(self):
        rendered = core_redaction.redact_sensitive({"api_key": "secret-value"})
        self.assertNotIn("secret-value", rendered)

    def test_redaction_preserves_uuids_while_redacting_phone_numbers(self):
        message_id = "4da9ce50-33a1-4018-9236-c08a65174460"
        rendered = core_redaction.redact_sensitive(
            "message_id=" + message_id + " contact +1 (206) 555-0100"
        )
        self.assertIn(message_id, rendered)
        self.assertIn("[REDACTED_PHONE]", rendered)
        self.assertNotIn("555-0100", rendered)


class StorageFoundationTests(unittest.TestCase):
    def test_bootstrap_creates_schema_idempotently_with_wal(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "kxko.db"
            with core_storage.connection(db) as con:
                core_storage.bootstrap_database(
                    con,
                    timestamp=lambda: "2026-01-01T00:00:00+00:00",
                    prune=lambda c: core_storage.prune_events(c, core_settings.DEFAULT_MEMORY_SETTINGS),
                )
                tables = {
                    row[0] for row in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                }
                self.assertTrue({"events", "goals", "projects", "project_tasks",
                                 "desktop_messages", "phone_outbox"} <= tables)
                self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 3)
                mode = con.execute("PRAGMA journal_mode").fetchone()[0]
            with core_storage.connection(db) as con:
                core_storage.bootstrap_database(con, timestamp=lambda: "2026-01-01T00:00:00+00:00")
                versions = [row[0] for row in con.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).fetchall()]
                self.assertEqual(versions, [1, 2, 3])
            self.assertEqual(str(mode).lower(), "wal")

    def test_prune_events_honours_retention(self):
        with tempfile.TemporaryDirectory() as temp:
            with closing(sqlite3.connect(Path(temp) / "events.db")) as con:
                with con:
                    con.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, time TEXT, category TEXT, content TEXT, protected INTEGER DEFAULT 0)")
                    con.executemany(
                        "INSERT INTO events(id, time, category, content, protected) VALUES (?, ?, ?, ?, ?)",
                        [
                            (1, "2020-01-01T00:00:00+00:00", "result", "old", 0),
                            (2, "2020-01-01T00:00:00+00:00", "identity", "old identity", 1),
                            (3, "2026-01-01T00:00:00+00:00", "result", "new", 0),
                        ],
                    )
                    core_storage.prune_events(
                        con,
                        {"max_age_days": 30, "max_events": 100},
                        current_time=datetime.fromisoformat("2026-01-02T00:00:00+00:00"),
                    )
                    remaining = [row[0] for row in con.execute("SELECT id FROM events ORDER BY id").fetchall()]
        self.assertEqual(remaining, [2, 3])


class ArchitectureLayoutTests(unittest.TestCase):
    def test_domain_helpers_are_reexported_from_host(self):
        self.assertIn("build_roblox_scenery_groups", dir(kxko))
        self.assertIn("compact_gateway_user_context", dir(kxko))
        self.assertIn("resolve_application", dir(kxko))
        self.assertIn("blender_wheel_objects_from_inspection", dir(kxko))

    def test_runtime_packages_expose_public_api(self):
        self.assertTrue(all(issubclass(cls, object) for cls in (ToolSpec, AgentResult, ContinuousToolAgent, ActionToolAdapter)))
        self.assertTrue(callable(tool_specs_from_action_fields))
        self.assertTrue(callable(filter_action_tools_for_task_scope))
        self.assertTrue(callable(SupabaseToolTransport))

    def test_transport_prompt_cache_key_is_memoised_and_invalidates(self):
        transport = SupabaseToolTransport(agent_secret="test-secret", url="https://example.invalid/agent")
        tools = [ToolSpec(name="read_file", description="Read", parameters={"type": "object", "properties": {}}).as_api_tool()]
        messages = [{"role": "system", "content": "stable prompt"}, {"role": "user", "content": "go"}]
        first = transport._derive_prompt_cache_key(messages, tools)
        memo = transport._prompt_cache_memo
        second = transport._derive_prompt_cache_key(messages, tools)
        self.assertEqual(first, second)
        self.assertIs(transport._prompt_cache_memo, memo)
        changed = transport._derive_prompt_cache_key([{"role": "system", "content": "different"}], tools)
        self.assertNotEqual(first, changed)


if __name__ == "__main__":
    unittest.main()
