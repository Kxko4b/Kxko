import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import kxko
from kxko_runtime.journal import TaskJournal


class FakeBudget:
    def check_time(self):
        return 600

    def begin_selected_action(self):
        return None


class FakePhone:
    def __init__(self, claimed):
        self.claimed = claimed

    def claim_permission(self, request_id):
        return self.claimed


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


    def test_owner_task_cannot_finish_without_any_real_tool_operation(self):
        calls = []
        def fake_transport(messages, tools, model):
            calls.append(messages)
            return {
                "model": "test/free-agent",
                "message": {"role": "assistant", "content": "Done."},
            }

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "ACTION_FIELDS", {}),
                patch.object(kxko, "phone_enabled", return_value=False),
                patch.object(kxko, "remember"),
                patch("kxko.SupabaseToolTransport", return_value=fake_transport),
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                    "KXKO_V2_MAX_TOOL_CALLS": "20",
                    "KXKO_V2_MAX_TURNS": "2",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Build the requested project", "cycle_number": 2},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    None,
                )
            task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "kxko-v2-task:cycle:2"))
            task = journal.get(task_id)

        self.assertFalse(result)
        self.assertEqual(len(calls), 2)
        self.assertIsNotNone(task)
        self.assertEqual(task["status"], "paused")
        self.assertEqual(task["checkpoint"]["agent_session"]["turns"], 2)

    def test_exact_owner_approval_can_resume_a_paused_shell_tool_call(self):
        action = {
            "type": "run_shell",
            "command": "pip install approved-package",
            "shell": "powershell",
            "cwd": ".",
            "timeout_seconds": 30,
        }
        action_hash = kxko.action_failure_signature(action)
        phone = FakePhone({
            "claimed": True,
            "action": action,
            "action_hash": action_hash,
        })
        with (
            patch.object(kxko, "phone_enabled", return_value=True),
            patch.object(kxko, "PHONE", phone),
            patch.object(kxko, "validate_action"),
            patch.object(kxko, "external_path_target", return_value=None),
            patch.object(kxko, "_v2_has_pending_approval", return_value=True),
            patch.object(kxko, "execute_action", return_value={"success": True, "exit_code": 0}) as execute_mock,
            patch.object(kxko, "resume_v2_approval_session", return_value=True) as resume,
            patch.object(kxko, "record_phone_activity"),
            patch.object(kxko, "remember"),
            patch.object(kxko, "sync_phone_outbox"),
        ):
            result = kxko.run_approved_phone_action(
                [{"id": "permission-1", "status": "approved"}],
                FakeBudget(),
            )

        self.assertTrue(result)
        execute_mock.assert_called_once()
        resume.assert_called_once()
        self.assertEqual(resume.call_args.args[0], action_hash)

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
