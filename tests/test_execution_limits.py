import argparse
import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import browser_tools
import kxko
from kxko_runtime.persistent_runtime import PersistentRuntime as BasePersistentRuntime


class FakeClock:
    def __init__(self, value=100.0):
        self.value = value

    def __call__(self):
        return self.value


def limits(**overrides):
    values = dict(kxko.DEFAULT_EXECUTION_LIMITS)
    values.update(overrides)
    return values


def fast_runtime_factory(*args, **kwargs):
    """Run supervisor waits instantly in host-loop unit tests."""
    kwargs.setdefault("wait", lambda _event, _timeout: False)
    return BasePersistentRuntime(*args, **kwargs)


@contextlib.contextmanager
def patch_main_host():
    """Prevent host-loop unit tests from starting real PC services."""
    with contextlib.ExitStack() as stack:
        stack.enter_context(patch.object(kxko, "install_plugin", return_value={
            "success": True, "status": "ok", "message": "",
        }))
        stack.enter_context(patch.object(kxko.ROBLOX_BRIDGE, "start"))
        stack.enter_context(patch.object(kxko, "acquire_agent_instance", return_value=True))
        stack.enter_context(patch.object(kxko, "watch_phone_stop_commands"))
        stack.enter_context(patch.object(kxko, "watch_owner_inbox"))
        stack.enter_context(patch.object(kxko, "watch_windows_input"))
        stack.enter_context(patch.object(kxko, "watch_progress_screenshots"))
        yield



class DatabaseLifecycleTests(unittest.TestCase):
    def test_shared_connection_helper_commits_and_closes(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.db"
            with patch.object(kxko, "DB", db_path):
                kxko.database()
                with kxko.database_connection() as con:
                    con.execute(
                        "INSERT INTO events(time, category, content) VALUES (?, ?, ?)",
                        ("now", "lifecycle", "committed")
                    )
                    closed_connection = con

                with self.assertRaises(sqlite3.ProgrammingError):
                    closed_connection.execute("SELECT 1")

                with kxko.database_connection() as con:
                    row = con.execute(
                        "SELECT content FROM events WHERE category='lifecycle'"
                    ).fetchone()
                self.assertEqual(row[0], "committed")

    def test_shared_connection_helper_rolls_back_and_closes_on_error(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.db"
            with patch.object(kxko, "DB", db_path):
                kxko.database()
                with self.assertRaisesRegex(RuntimeError, "force rollback"):
                    with kxko.database_connection() as con:
                        con.execute(
                            "INSERT INTO events(time, category, content) VALUES (?, ?, ?)",
                            ("now", "lifecycle", "rolled back")
                        )
                        failed_connection = con
                        raise RuntimeError("force rollback")

                with self.assertRaises(sqlite3.ProgrammingError):
                    failed_connection.execute("SELECT 1")
                with kxko.database_connection() as con:
                    count = con.execute(
                        "SELECT COUNT(*) FROM events WHERE category='lifecycle'"
                    ).fetchone()[0]
                self.assertEqual(count, 0)


class ExecutionBudgetTests(unittest.TestCase):
    def test_configured_limits_are_positive_integers(self):
        loaded = kxko.execution_limits({"execution_limits": {"max_cycles_per_run": 7}})
        self.assertEqual(loaded["max_cycles_per_run"], 7)
        self.assertEqual(loaded["max_model_calls_per_cycle"], 20)
        for invalid in (0, -1, True, 1.5):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                kxko.execution_limits({"execution_limits": {"max_cycles_per_run": invalid}})

    def test_shared_deadline_clamps_model_timeout_and_expires(self):
        clock = FakeClock()
        budget = kxko.ExecutionBudget(limits(model_call_timeout_seconds=60), 105.0, clock)
        self.assertEqual(budget.begin_model_call(), 5.0)
        clock.value = 105.0
        with self.assertRaises(kxko.BudgetExceeded):
            budget.begin_model_call()

    def test_model_calls_and_action_attempts_stop_at_their_limits(self):
        budget = kxko.ExecutionBudget(limits(max_model_calls_per_cycle=1, max_action_attempts_per_cycle=1))
        budget.begin_model_call()
        with self.assertRaises(kxko.BudgetExceeded):
            budget.begin_model_call()
        budget.begin_action_attempt()
        with self.assertRaises(kxko.BudgetExceeded):
            budget.begin_action_attempt()

        selected_budget = kxko.ExecutionBudget(limits(), max_selected_actions=1)
        selected_budget.begin_selected_action()
        with self.assertRaises(kxko.BudgetExceeded):
            selected_budget.begin_selected_action()

    def test_ollama_request_uses_remaining_shared_deadline(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"message": {"content": "{\"ok\": true}"}}).encode()

        clock = FakeClock()
        budget = kxko.ExecutionBudget(limits(model_call_timeout_seconds=60), 104.25, clock)
        provider = kxko.AIProvider({
            "provider": "ollama", "model": "local", "endpoint": "http://localhost:11434",
        })
        with patch.object(kxko, "remember"), \
             patch.object(kxko, "record_ai_api_activity"), \
             patch.object(kxko.AIProvider, "_unload_competing_ollama_models"), \
             patch.object(
                 kxko.AIProvider,
                 "_request_ollama_json_with_deadline",
                 return_value={"message": {"content": json.dumps({"ok": True})}},
             ) as request:
            self.assertEqual(provider.generate_json("system", {}, budget=budget), {"ok": True})
        self.assertAlmostEqual(request.call_args.args[3], 4.25)

    def test_internal_model_retries_consume_the_shared_call_budget(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"message": {"content": "not json"}}).encode()

        provider = kxko.AIProvider({
            "provider": "ollama", "model": "local", "endpoint": "http://localhost:11434",
        })
        budget = kxko.ExecutionBudget(limits(max_model_calls_per_cycle=1))
        with patch.object(kxko, "remember"), \
             patch.object(kxko, "record_ai_api_activity"), \
             patch.object(kxko.AIProvider, "_unload_competing_ollama_models"), \
             patch.object(
                 kxko.AIProvider,
                 "_request_ollama_json_with_deadline",
                 return_value={"message": {"content": "not json"}},
             ) as request:
            with self.assertRaises(kxko.BudgetExceeded):
                provider.generate_json("system", {}, budget=budget)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(budget.model_calls, 1)

    def test_browser_timeout_is_bounded_by_cycle_time(self):
        class Page:
            url = "https://example.com"

            def set_default_timeout(self, value):
                self.default_timeout = value

            def route(self, *args):
                pass

            def goto(self, url, **kwargs):
                self.goto_timeout = kwargs["timeout"]
                return type("Response", (), {"status": 200})()

            def wait_for_timeout(self, value):
                self.wait_duration = value

            def title(self):
                return "Example"

            def locator(self, selector):
                return type("Locator", (), {"inner_text": lambda self: "body"})()

        page = Page()
        class Context:
            def new_page(self):
                return page

            def close(self):
                pass

        class Browser:
            def new_context(self, **kwargs):
                return Context()

            def close(self):
                pass

        class Chromium:
            def launch(self, **kwargs):
                self.options = kwargs
                return Browser()

        class Playwright:
            def __init__(self):
                self.chromium = Chromium()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        playwright = Playwright()
        with patch.object(browser_tools, "sync_playwright", return_value=playwright), \
             patch.object(browser_tools, "validate_url", side_effect=lambda url: url):
            result = browser_tools.browser_action(
                {"type": "browser_open", "url": "https://example.com"},
                timeout_seconds=10,
            )
        self.assertEqual(result["content"], "body")
        self.assertLessEqual(page.goto_timeout, 10000)
        self.assertLessEqual(page.default_timeout, 10000)
        self.assertLessEqual(page.wait_duration, 1500)


class FailureHandlingTests(unittest.TestCase):
    def test_existing_write_target_is_inspected_once_and_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            existing = workspace / "existing.txt"
            existing.write_text("keep", encoding="utf-8")
            db_path = root / "memory.db"
            config = {"execution_limits": limits(max_action_attempts_per_cycle=2)}
            action = {"type": "write_file", "path": "existing.txt", "content": "replace"}
            decision = {"goal": "test", "summary": "test", "action": action}
            evaluation = {"assessment": "done", "usefulness": "low", "next_direction": "stop"}
            responses = [decision, evaluation, decision, decision]
            executed_actions = []
            original_execute = kxko.execute_action

            def track_execute(candidate, budget=None, **kwargs):
                if candidate.get("type") in {"write_file", "read_file"}:
                    executed_actions.append(dict(candidate))
                return original_execute(candidate, budget=budget, **kwargs)

            with patch.object(kxko, "WORKSPACE", workspace), \
                 patch.object(kxko, "DB", db_path), \
                 patch.object(kxko, "CONFIG", config), \
                 patch.object(kxko, "continuous_agent_enabled", return_value=False), \
                 patch.object(kxko, "AI") as ai, \
                 patch.object(kxko, "execute_action", side_effect=track_execute), \
                 contextlib.redirect_stdout(io.StringIO()):
                kxko.database()
                ai.generate_json.side_effect = responses
                # A write_file targeting an existing local file is safely
                # redirected to a read first, so the first dispatch succeeds
                # without overwriting the owner's existing contents.
                self.assertTrue(kxko.autonomous_cycle())
                failed_actions = kxko.get_recent_failed_actions()
                # The same model suggestion becomes the same read_file action
                # and is rejected as a repeat rather than being read again.
                self.assertFalse(kxko.autonomous_cycle())

            self.assertEqual(
                executed_actions,
                [{"type": "read_file", "path": "existing.txt"}],
            )
            self.assertEqual(existing.read_text(encoding="utf-8"), "keep")
            self.assertNotIn(kxko.action_failure_signature(action), failed_actions)

    def test_main_recovers_after_configured_consecutive_failures(self):
        config = {
            "provider": "ollama", "model": "local", "cycle_interval": 0,
            "execution_limits": limits(
                max_cycles_per_run=3, max_consecutive_failures=2
            ),
        }
        output = io.StringIO()
        clock = {"now": 0.0}

        fake_clock = lambda: clock["now"]

        def runtime_factory(*args, **kwargs):
            kwargs["clock"] = fake_clock
            kwargs["wait"] = lambda _event, _timeout: False
            return BasePersistentRuntime(*args, **kwargs)

        with patch.object(kxko, "CONFIG", config), \
             patch.object(kxko.argparse.ArgumentParser, "parse_args",
                          return_value=argparse.Namespace(loop=False, cycles=3)), \
             patch.object(kxko, "database"), \
             patch.object(kxko, "get_goals", return_value=[]), \
             patch.object(kxko, "get_projects", return_value=[]), \
             patch.object(kxko, "autonomous_cycle",
                          side_effect=[False, False, True]) as cycle, \
             patch.object(kxko, "remember"), \
             patch.object(kxko.time, "monotonic", side_effect=fake_clock), \
             patch.object(kxko, "PersistentRuntime", side_effect=runtime_factory), \
             patch_main_host(), \
             contextlib.redirect_stdout(output):
            kxko.main()

        self.assertEqual(cycle.call_count, 3)
        self.assertIn("RECOVERY MODE", output.getvalue())
        self.assertIn("PERSISTENT RUNTIME:", output.getvalue())

    def test_main_respects_configured_cycle_count(self):
        config = {
            "provider": "ollama", "model": "local", "cycle_interval": 0,
            "execution_limits": limits(max_cycles_per_run=2, max_consecutive_failures=3),
        }
        with patch.object(kxko, "CONFIG", config), \
             patch.object(kxko.argparse.ArgumentParser, "parse_args", return_value=argparse.Namespace(loop=False, cycles=4)), \
             patch.object(kxko, "database"), patch.object(kxko, "get_goals", return_value=[]), \
             patch.object(kxko, "get_projects", return_value=[]), \
             patch.object(kxko, "autonomous_cycle", return_value=True) as cycle, \
             patch.object(kxko, "PersistentRuntime", side_effect=fast_runtime_factory), \
             patch_main_host(), \
             contextlib.redirect_stdout(io.StringIO()):
            kxko.main()
        self.assertEqual(cycle.call_count, 2)

    def test_main_stops_starting_cycles_after_run_deadline(self):
        config = {
            "provider": "ollama", "model": "local", "cycle_interval": 30,
            "execution_limits": limits(max_runtime_seconds=1, max_cycles_per_run=5),
        }
        clock = FakeClock(100.0)

        def fake_wait(_event, timeout):
            clock.value += timeout
            return False

        def runtime_factory(*args, **kwargs):
            kwargs["clock"] = clock
            kwargs["wait"] = fake_wait
            return BasePersistentRuntime(*args, **kwargs)

        with patch.object(kxko, "CONFIG", config), \
             patch.object(kxko.argparse.ArgumentParser, "parse_args", return_value=argparse.Namespace(loop=False, cycles=5)), \
             patch.object(kxko, "database"), patch.object(kxko, "get_goals", return_value=[]), \
             patch.object(kxko, "get_projects", return_value=[]), \
             patch.object(kxko, "autonomous_cycle", return_value=True) as cycle, \
             patch.object(kxko.time, "monotonic", side_effect=clock), \
             patch.object(kxko, "PersistentRuntime", side_effect=runtime_factory), \
             patch_main_host(), \
             contextlib.redirect_stdout(io.StringIO()):
            kxko.main()
        self.assertEqual(cycle.call_count, 1)

    def test_main_loop_ignores_process_runtime_and_cycle_caps(self):
        config = {
            "provider": "ollama", "model": "local", "cycle_interval": 0,
            "execution_limits": limits(
                max_runtime_seconds=1, max_cycles_per_run=2,
                max_consecutive_failures=3,
            ),
        }
        calls = {"count": 0}

        def controlled_cycle(run_deadline=None):
            calls["count"] += 1
            if calls["count"] == 3:
                kxko.STOP_EVENT.set()
            return True

        clock = {"calls": 0}

        def fake_monotonic():
            clock["calls"] += 1
            return 100.0 if clock["calls"] == 1 else 102.0

        kxko.STOP_EVENT.clear()
        try:
            with patch.object(kxko, "CONFIG", config), \
                 patch.object(kxko.argparse.ArgumentParser, "parse_args",
                              return_value=argparse.Namespace(loop=True, cycles=0)), \
                 patch.object(kxko, "database"), \
                 patch.object(kxko, "get_goals", return_value=[]), \
                 patch.object(kxko, "get_projects", return_value=[]), \
                 patch.object(kxko, "PersistentRuntime", side_effect=fast_runtime_factory), \
                 patch_main_host(), \
                 patch.object(kxko, "autonomous_cycle", side_effect=controlled_cycle) as cycle, \
                 patch.object(kxko, "remember"), \
                 patch.object(kxko.time, "monotonic", side_effect=fake_monotonic), \
                 contextlib.redirect_stdout(io.StringIO()):
                kxko.main()
            self.assertEqual(cycle.call_count, 3)
            self.assertEqual(cycle.call_args.kwargs["run_deadline"], float("inf"))
        finally:
            kxko.STOP_EVENT.clear()

    def test_autonomous_cycle_executes_only_one_selected_action(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            config = {"execution_limits": limits()}
            decision = {"goal": "test", "summary": "test", "action": {"type": "create_goal", "description": "one action"}}
            evaluation = {"assessment": "done", "usefulness": "low", "next_direction": "stop"}
            selected_actions = []
            original_execute = kxko.execute_action

            def track_execute(action, budget=None, **kwargs):
                if action.get("type") != "list_files":
                    selected_actions.append(action)
                return original_execute(action, budget=budget, **kwargs)

            with patch.object(kxko, "WORKSPACE", workspace), \
                 patch.object(kxko, "DB", root / "memory.db"), \
                 patch.object(kxko, "CONFIG", config), \
                 patch.object(kxko, "continuous_agent_enabled", return_value=False), \
                 patch.object(kxko, "AI") as ai, \
                 patch.object(kxko, "execute_action", side_effect=track_execute), \
                 contextlib.redirect_stdout(io.StringIO()):
                kxko.database()
                ai.generate_json.side_effect = [decision, evaluation]
                self.assertTrue(kxko.autonomous_cycle())

            self.assertEqual(selected_actions, [decision["action"]])


if __name__ == "__main__":
    unittest.main()
