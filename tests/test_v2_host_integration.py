import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko
from kxko_runtime.journal import TaskJournal


class FakeBudget:
    def check_time(self):
        return 600


class V2HostIntegrationTests(unittest.TestCase):
    def test_owner_task_uses_one_native_tool_conversation_and_persists_completion(self):
        calls = []

        def fake_transport(messages, tools, model):
            calls.append(messages)
            if len(calls) == 1:
                return {
                    "model": "test/free-agent",
                    "message": {
                        "role": "assistant",
                        "content": "I will create the file.",
                        "tool_calls": [{
                            "id": "tool-1",
                            "type": "function",
                            "function": {
                                "name": "create_test_file",
                                "arguments": "{\"name\":\"result.txt\"}",
                            },
                        }],
                    },
                }
            self.assertEqual(messages[-1]["role"], "tool")
            self.assertEqual(messages[-1]["tool_call_id"], "tool-1")
            return {
                "model": "test/free-agent",
                "message": {
                    "role": "assistant",
                    "content": "The requested file operation completed and returned success.",
                },
            }

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "ACTION_FIELDS", {"create_test_file": {"name"}}),
                patch.object(kxko, "validate_action"),
                patch.object(kxko, "execute_action", return_value={"success": True, "path": "result.txt"}),
                patch.object(kxko, "phone_enabled", return_value=False),
                patch.object(kxko, "remember"),
                patch("kxko.SupabaseToolTransport", return_value=fake_transport),
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                    "KXKO_V2_MAX_TOOL_CALLS": "100",
                    "KXKO_V2_MAX_TURNS": "20",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Create result.txt", "cycle_number": 1},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    None,
                )

            with sqlite3.connect(database_path) as con:
                row = con.execute(
                    "SELECT task_id, status, checkpoint_json FROM runtime_tasks"
                ).fetchone()

        self.assertTrue(result)
        self.assertEqual(len(calls), 2)
        self.assertEqual(row[1], "completed")
        checkpoint = json.loads(row[2])
        self.assertEqual(checkpoint["agent_session"]["status"], "completed")
        self.assertEqual(checkpoint["agent_session"]["model"], "test/free-agent")
        self.assertEqual(checkpoint["agent_session"]["tool_calls"], 1)

    def test_v2_feature_flag_is_required_before_host_cutover(self):
        with patch.dict(os.environ, {"KXKO_V2_AGENT_ENABLED": "false"}):
            result = kxko.run_kxko_v2_session(
                {"instruction": "test"},
                [],
                None,
                FakeBudget(),
                TaskJournal(":memory:"),
                None,
            )
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
