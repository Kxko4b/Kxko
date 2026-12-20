"""Regression tests for bounded scheduler recovery and activity de-duplication."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko
from kxko_runtime.agent import ContinuousToolAgent
from kxko_runtime.journal import TaskJournal


class ActivityLogTests(unittest.TestCase):
    def test_recent_tool_call_id_survives_bounded_logged_history(self):
        recent_id = "call_0000_recent"
        messages = [
            {
                "role": "assistant",
                "tool_calls": [{
                    "id": recent_id,
                    "function": {"name": "observe_desktop", "arguments": "{}"},
                }],
            },
            {
                "role": "tool",
                "tool_call_id": recent_id,
                "name": "observe_desktop",
                "content": '{"success": true, "summary": "desktop observed"}',
            },
        ]
        already_logged = ["call_{0:05d}".format(i) for i in range(1, 501)]
        with (
            patch.object(kxko, "queue_phone_command"),
            patch.object(kxko, "sync_phone_outbox"),
            patch.object(kxko, "_v2_queue_diary_entry"),
            patch.object(kxko, "phone_enabled", return_value=False),
        ):
            logged = kxko._v2_record_tool_activity("task-1", messages, already_logged)
            self.assertIn(recent_id, logged)
            self.assertEqual(len(logged), 500)
            # A second checkpoint with the persisted IDs must not re-log it.
            again = kxko._v2_record_tool_activity("task-1", messages, logged)
            self.assertEqual(again, logged)


class TurnLimitRecoveryTests(unittest.TestCase):
    def test_exhausted_turn_limit_parks_without_replaying_model_session(self):
        with tempfile.TemporaryDirectory() as directory:
            journal = TaskJournal(Path(directory) / "runtime.sqlite3")
            task_id = "task-turn-limit"
            journal.create("Continue the active owner goal", task_id=task_id)
            journal.checkpoint(
                task_id,
                current_step=2048,
                attempts=7,
                state={
                    "agent_session": {
                        "status": "paused",
                        "reason": "emergency_model_turn_limit",
                        "turns": 2048,
                        "messages": [{"role": "user", "content": "go"}],
                    }
                },
            )
            journal.set_status(task_id, "paused", "emergency_model_turn_limit")
            for _ in range(2):
                with (
                    patch.dict(os.environ, {
                        "KXKO_V2_AGENT_ENABLED": "true",
                        "KXKO_AGENT_SECRET": "test-secret",
                    }),
                    patch.object(kxko, "get_goals", return_value=[]),
                    patch.object(kxko, "get_persistent_owner_commitments", return_value=[]),
                    patch.object(kxko, "phone_enabled", return_value=False),
                    patch.object(kxko, "SupabaseToolTransport", side_effect=AssertionError("model transport must not be re-entered")),
                ):
                    handled = kxko.run_kxko_v2_session(
                        {"instruction": "Continue the active owner goal", "cycle_number": 1},
                        [],
                        None,
                        None,
                        journal,
                        task_id,
                    )
                self.assertTrue(handled)
                saved = journal.get(task_id)
                self.assertEqual(saved["status"], "paused")
                self.assertTrue(saved["checkpoint"].get("owner_review_hold_reported"))
                self.assertGreater(
                    float(saved["checkpoint"].get("owner_review_retry_after") or 0),
                    time.time(),
                )
                self.assertEqual(saved["attempts"], 7)


class CompletionStallTests(unittest.TestCase):
    def test_repeated_unverified_final_answers_pause_without_tool_work(self):
        calls = {"count": 0}

        def transport(messages, tools, model=None):
            calls["count"] += 1
            return {"message": {"role": "assistant", "content": ""}}

        agent = ContinuousToolAgent(
            transport=transport,
            tools=[],
            execute_tool=lambda name, arguments: {"success": True},
            verify_completion=lambda messages, content: {
                "verified": False,
                "reason": "the active goal is still open",
            },
            max_turns=10,
            repeat_failure_limit=2,
        )
        result = agent.run(
            system_prompt="system",
            task="Continue the active owner goal",
            task_id="test-completion-stall",
        )
        self.assertEqual(result.status, "paused")
        self.assertEqual(result.reason, "completion_not_verified_no_progress")
        self.assertEqual(result.turns, 2)
        self.assertEqual(result.tool_calls, 0)
        self.assertEqual(calls["count"], 2)
        self.assertTrue(any(
            "COMPLETION CHECK STALL" in str(message.get("content") or "")
            for message in result.messages
        ))


if __name__ == "__main__":
    unittest.main()
