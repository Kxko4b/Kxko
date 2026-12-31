import json
import os
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from contextlib import closing
from unittest.mock import patch

import kxko
from kxko_runtime.journal import TaskJournal


class FakeBudget:
    limits = {
        "max_runtime_seconds": 28800,
        "max_cycles_per_run": 100,
        "max_cycle_seconds": 1800,
        "max_model_calls_per_cycle": 20,
        "max_action_attempts_per_cycle": 5,
        "model_call_timeout_seconds": 600,
        "max_consecutive_failures": 3,
    }
    run_deadline = None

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
    def test_provider_transport_failure_uses_a_bounded_retry_cooldown(self):
        failed_at = 1000.0
        task = {
            "updated_at": failed_at,
            "checkpoint": {"agent_session": {
                "reason": "model_transport_failed: all providers returned quota errors",
                "updated_at": failed_at,
            }},
        }
        with patch.dict(os.environ, {"KXKO_V2_PROVIDER_FAILURE_BACKOFF_SECONDS": "300"}):
            self.assertEqual(kxko._v2_provider_retry_remaining(task, current_time=1120), 180)
            self.assertEqual(kxko._v2_provider_retry_remaining(task, current_time=1301), 0)

    def test_provider_cooldown_does_not_throttle_non_transport_pauses(self):
        task = {
            "updated_at": 1000.0,
            "checkpoint": {"agent_session": {
                "reason": "repeated_identical_tool_failure",
                "updated_at": 1000.0,
            }},
        }
        with patch.dict(os.environ, {"KXKO_V2_PROVIDER_FAILURE_BACKOFF_SECONDS": "300"}):
            self.assertEqual(kxko._v2_provider_retry_remaining(task, current_time=1010), 0)


    def test_local_desktop_inbox_insert_wakes_runtime_only_once(self):
        seen = {"previous-message"}
        kxko.RUNTIME_WAKE_EVENT.clear()
        with patch.object(
            kxko, "_pending_owner_message_ids",
            side_effect=[
                {"previous-message", "desktop-message-1"},
                {"previous-message", "desktop-message-1"},
                {"desktop-message-2"},
            ],
        ):
            first = kxko._wake_runtime_for_new_owner_messages(seen)
            self.assertEqual(first, {"desktop-message-1"})
            self.assertTrue(kxko.RUNTIME_WAKE_EVENT.is_set())

            kxko.RUNTIME_WAKE_EVENT.clear()
            second = kxko._wake_runtime_for_new_owner_messages(seen)
            self.assertEqual(second, set())
            self.assertFalse(kxko.RUNTIME_WAKE_EVENT.is_set())

            third = kxko._wake_runtime_for_new_owner_messages(seen)
            self.assertEqual(third, {"desktop-message-2"})
            self.assertTrue(kxko.RUNTIME_WAKE_EVENT.is_set())

    def test_local_desktop_inbox_watcher_stays_active_without_phone_polling(self):
        stop_watcher = __import__("threading").Event()
        calls = []

        def local_only_poll(*, include_permissions=False):
            calls.append(include_permissions)
            stop_watcher.set()
            return []

        with (
            patch.object(kxko, "phone_enabled", return_value=False),
            patch.object(kxko, "receive_phone_messages", side_effect=local_only_poll),
            patch.object(kxko, "_pending_owner_message_ids", return_value=set()),
        ):
            kxko.watch_owner_inbox(stop_watcher, poll_seconds=0.25)

        self.assertEqual(calls, [False])

    def test_owner_review_hold_allows_the_pending_one_shot_clean_retry(self):
        task = {
            "status": "paused",
            "checkpoint": {
                "owner_review_hold_reported": True,
                "owner_goal_resume_attempted": False,
                "owner_review_retry_after": 2000.0,
            },
        }
        active_goal = (7, "Continue the owner's project", "active")
        self.assertFalse(
            kxko._v2_should_park_owner_review_hold(
                task, active_goal, [], current_time=1500.0,
            )
        )

    def test_owner_review_hold_parks_after_the_one_shot_retry_was_used(self):
        task = {
            "status": "paused",
            "checkpoint": {
                "owner_review_hold_reported": True,
                "owner_goal_resume_attempted": True,
                "owner_review_retry_after": 2000.0,
            },
        }
        active_goal = (7, "Continue the owner's project", "active")
        self.assertTrue(
            kxko._v2_should_park_owner_review_hold(
                task, active_goal, [], current_time=1500.0,
            )
        )

    def test_owner_review_hold_does_not_park_when_a_new_owner_message_exists(self):
        task = {
            "status": "paused",
            "checkpoint": {
                "owner_review_hold_reported": True,
                "owner_goal_resume_attempted": True,
                "owner_review_retry_after": 2000.0,
            },
        }
        active_goal = (7, "Continue the owner's project", "active")
        self.assertFalse(
            kxko._v2_should_park_owner_review_hold(
                task, active_goal, [("message-1", "chat-1", "message", "Continue.")],
                current_time=1500.0,
            )
        )

    def test_owner_review_hold_does_not_park_when_review_cooldown_has_expired(self):
        task = {
            "status": "paused",
            "checkpoint": {
                "owner_review_hold_reported": True,
                "owner_goal_resume_attempted": True,
                "owner_review_retry_after": 1400.0,
            },
        }
        active_goal = (7, "Continue the owner's project", "active")
        self.assertFalse(
            kxko._v2_should_park_owner_review_hold(
                task, active_goal, [], current_time=1500.0,
            )
        )

    def test_diary_action_publishes_entry_to_the_app_diary_feed(self):
        with tempfile.TemporaryDirectory() as directory:
            diary_path = Path(directory) / "diary.txt"
            with (
                patch.object(kxko, "safe_path", return_value=diary_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko, "queue_phone_command") as queue,
                patch.object(kxko, "sync_phone_outbox") as sync,
            ):
                result = kxko.execute_action({
                    "type": "diary",
                    "content": "Inspected the live Roblox Studio hierarchy and recorded the next safe step.",
                })

            self.assertEqual(result, "Diary entry saved.")
            self.assertIn("Inspected the live Roblox Studio hierarchy", diary_path.read_text(encoding="utf-8"))
            queue.assert_called_once()
            self.assertEqual(queue.call_args.args[0], "thought")
            payload = queue.call_args.args[1]
            self.assertEqual(payload["category"], "diary")
            self.assertEqual(payload["source_kind"], "recorded")
            self.assertIn("next safe step", payload["body"])
            self.assertTrue(queue.call_args.kwargs["event_id"].startswith("thought:diary:"))
            sync.assert_called_once()

    def test_approval_wait_replies_to_owner_before_early_return(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            owner_messages = [("owner-message-1", "conversation-1", "message", "Please continue.")]

            def deliver_outbox():
                with closing(sqlite3.connect(database_path)) as con, con:
                    con.execute(
                        "UPDATE phone_outbox SET sent_at=? WHERE sent_at IS NULL",
                        ("delivered",),
                    )

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko, "sync_phone_outbox", side_effect=deliver_outbox),
                patch.object(kxko, "mark_phone_messages_processed") as mark_processed,
            ):
                delivered = kxko._v2_deliver_owner_status_reply(
                    "task-1", owner_messages, "Roblox game development in Place1",
                    "approval_required", "The exact permission is still pending.",
                )
                with closing(sqlite3.connect(database_path)) as con:
                    row = con.execute(
                        "SELECT command,payload,sent_at FROM phone_outbox"
                    ).fetchone()

            self.assertTrue(delivered)
            self.assertEqual(row[0], "message")
            self.assertIn("permission", json.loads(row[1])["body"].lower())
            self.assertEqual(row[2], "delivered")
            mark_processed.assert_called_once_with(["owner-message-1"])

    def test_approval_status_reply_keeps_owner_message_pending_if_delivery_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            owner_messages = [("owner-message-2", "conversation-1", "message", "Please continue.")]

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko, "sync_phone_outbox"),
                patch.object(kxko, "mark_phone_messages_processed") as mark_processed,
            ):
                delivered = kxko._v2_deliver_owner_status_reply(
                    "task-2", owner_messages, "Roblox game development in Place1",
                    "paused", "The saved task is safely paused.",
                )
                with closing(sqlite3.connect(database_path)) as con:
                    row = con.execute(
                        "SELECT command,sent_at FROM phone_outbox"
                    ).fetchone()

            self.assertFalse(delivered)
            self.assertEqual(row[0], "message")
            self.assertIsNone(row[1])
            mark_processed.assert_not_called()

    def test_paused_v2_session_without_final_text_still_has_an_owner_reply(self):
        result = SimpleNamespace(
            status="approval_required",
            content="",
            reason="owner_approval_required",
            turns=2,
        )
        reply = kxko._v2_owner_status_reply(result, "Roblox game development in Place1")
        self.assertIn("permission", reply.lower())
        self.assertIn("not repeated", reply.lower())
        self.assertIn("Place1", reply)

    def test_v2_session_diary_entry_is_queued_and_deduplicated(self):
        result = SimpleNamespace(
            status="paused",
            content="Inspected the current Roblox Studio hierarchy.",
            reason="",
            turns=3,
        )
        with (
            patch.object(kxko, "phone_enabled", return_value=True),
            patch.object(kxko, "queue_phone_command") as queue,
        ):
            first = kxko._v2_record_session_diary(
                "task-1", "Roblox game development in Place1", result
            )
            second = kxko._v2_record_session_diary(
                "task-1", "Roblox game development in Place1", result
            )

        self.assertEqual(first, second)
        self.assertEqual(queue.call_count, 2)
        self.assertEqual(queue.call_args.args[0], "thought")
        payload = queue.call_args.args[1]
        self.assertEqual(payload["category"], "reflection")
        self.assertIn("Inspected the current Roblox Studio hierarchy", payload["body"])
        self.assertEqual(queue.call_args.kwargs["event_id"], first)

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

            with closing(sqlite3.connect(database_path)) as con, con:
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
            task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "kxko-runtime:cycle:2"))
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


    def test_project_task_uses_stable_identity_and_must_be_marked_complete(self):
        requests = []
        def fake_transport(messages, tools, model):
            requests.append(len(messages))
            if len(requests) == 1:
                return {
                    "model": "test/free-agent",
                    "message": {
                        "role": "assistant",
                        "content": "I will inspect the project state.",
                        "tool_calls": [{
                            "id": "inspect-1",
                            "type": "function",
                            "function": {"name": "inspect_project", "arguments": "{}"},
                        }],
                    },
                }
            if len(requests) == 2:
                return {
                    "model": "test/free-agent",
                    "message": {
                        "role": "assistant",
                        "content": "The project task is complete and verified.",
                        "tool_calls": [{
                            "id": "complete-1",
                            "type": "function",
                            "function": {
                                "name": "update_project_task",
                                "arguments": json.dumps({
                                    "task_id": 41,
                                    "status": "completed",
                                    "result": "Implemented and verified the requested feature.",
                                }),
                            },
                        }],
                    },
                }
            self.assertEqual(messages[-1]["role"], "tool")
            self.assertEqual(messages[-1]["tool_call_id"], "complete-1")
            return {
                "model": "test/free-agent",
                "message": {"role": "assistant", "content": "The task is finished."},
            }

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            with closing(sqlite3.connect(database_path)) as con, con:
                con.execute(
                    "CREATE TABLE project_tasks (id INTEGER PRIMARY KEY, status TEXT NOT NULL)"
                )
                con.execute(
                    "INSERT INTO project_tasks(id,status) VALUES (41,'in_progress')"
                )
            journal = TaskJournal(database_path)

            def execute(action, budget=None):
                if action["type"] == "update_project_task":
                    with closing(sqlite3.connect(database_path)) as con, con:
                        con.execute(
                            "UPDATE project_tasks SET status=? WHERE id=?",
                            (action["status"], action["task_id"]),
                        )
                    return {"success": True, "task_id": action["task_id"]}
                return {"success": True, "inspection": "project state is healthy"}

            context = {
                "instruction": "Complete the current project task.",
                "cycle_number": 99,
                "active_project_focus": [{
                    "project_id": 2,
                    "project_name": "Test Project",
                    "project_description": "A test project.",
                    "completion_criteria": "Feature implemented and verified.",
                    "task": {
                        "id": 41,
                        "title": "Implement feature",
                        "description": "Build and verify the feature.",
                        "status": "in_progress",
                    },
                    "all_tasks_finished": False,
                }],
            }
            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "ACTION_FIELDS", {
                    "inspect_project": set(),
                    "update_project_task": {"task_id", "status", "result"},
                }),
                patch.object(kxko, "validate_action"),
                patch.object(kxko, "execute_action", side_effect=execute),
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
                    context,
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    None,
                )

            expected_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                "kxko-runtime:project-task:2:41",
            ))
            saved = journal.get(expected_id)
            with closing(sqlite3.connect(database_path)) as con, con:
                task_status = con.execute(
                    "SELECT status FROM project_tasks WHERE id=41"
                ).fetchone()[0]

        self.assertTrue(result)
        self.assertEqual(len(requests), 3)
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(saved["goal"], "Test Project: Implement feature — Build and verify the feature.")
        self.assertEqual(task_status, "completed")


    def test_initial_task_context_is_bounded_and_keeps_live_evidence(self):
        context = {
            "instruction": "Original instruction",
            "cycle_number": 12,
            "current_time": {"local": "2026-12-05", "zone": "Europe/Berlin"},
            "phone_messages": [{"message_id": "m1", "type": "message", "text": "Build the train."}],
            "recent_phone_conversation": [
                {"speaker": "owner", "time": str(index), "text": "conversation-entry-" + ("nine" if index == 9 else str(index)) * 120}
                for index in range(10)
            ],
            "pending_owner_approvals": [
                {"id": "approval-1", "status": "pending", "summary": "Approval summary", "reason": "Owner check"}
            ],
            "active_and_previous_goals": [
                {"id": 8, "description": "Build the train", "status": "active"}
            ],
            "projects": [{"name": "Train", "description": "A test project."}],
            "active_project_focus": [{"project_id": 2, "task": {"id": 41, "title": "Build the cab"}}],
            "workspace": ["file-" + str(index) for index in range(3000)],
            "recent_history": ["history-" + str(index) for index in range(2000)],
            "previous_roblox_explorer": "LIVE EXPLORER EVIDENCE " + ("Explorer item " * 2000),
            "previous_roblox_script_read": "ROBLOX SOURCE EVIDENCE " + ("local value = 1\\n" * 3000),
            "previous_roblox_action": {"operation": "read_script", "path": "game.Workspace.Train"},
        }
        owner_messages = [
            ("m1", "conversation-1", "message", "Build the requested train."),
            ("m2", "conversation-1", "message", "Keep the cab from the existing model."),
        ]
        payload = kxko._v2_build_task_payload(
            context,
            owner_messages,
            "Build the requested train, preserving its existing cab.",
            "Train development",
        )
        serialized = json.dumps(payload, ensure_ascii=False)
        self.assertLessEqual(len(serialized), 65000)
        self.assertIn("Build the requested train", payload["owner_instruction"])
        self.assertIn("Keep the cab", payload["owner_messages"][-1]["text"])
        self.assertIn("LIVE EXPLORER EVIDENCE", payload["current_context"]["previous_roblox_explorer"])
        self.assertIn("ROBLOX SOURCE EVIDENCE", payload["current_context"]["previous_roblox_script_read"])
        self.assertIn("approval-1", json.dumps(payload["current_context"]))
        self.assertEqual(payload["current_context"]["current_time"]["local"], "2026-12-05")
        self.assertIn("conversation-entry-nine", json.dumps(payload["current_context"]["recent_phone_conversation"]))
        self.assertIn("history-0", serialized)
        self.assertNotIn("history-1999", serialized)


    def test_resource_guard_pause_is_resumable_without_counting_as_failure(self):
        def forbidden_transport(*args, **kwargs):
            raise AssertionError("model transport must not be called under critical memory pressure")

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            snapshot = kxko.ResourceSnapshot(
                cpu_percent=18.0,
                memory_percent=99.0,
                available_memory_mb=250,
            )
            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "ACTION_FIELDS", {}),
                patch.object(kxko, "phone_enabled", return_value=False),
                patch.object(kxko, "remember"),
                patch.object(kxko.ResourceSnapshot, "capture", return_value=snapshot),
                patch("kxko.SupabaseToolTransport", return_value=forbidden_transport),
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                    "KXKO_V2_MAX_TOOL_CALLS": "100",
                    "KXKO_V2_MAX_TURNS": "20",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Continue the active task", "cycle_number": 222},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    None,
                )

            task_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                "kxko-runtime:cycle:222",
            ))
            saved = journal.get(task_id)

        self.assertTrue(result)
        self.assertEqual(saved["status"], "paused")
        self.assertTrue(saved["checkpoint"]["agent_session"]["reason"].startswith("resource_guard:"))
        self.assertEqual(saved["checkpoint"]["agent_session"]["turns"], 0)


    def test_owner_approval_result_resumes_even_if_tool_result_was_not_checkpointed(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = "approval-restart-task"
            journal.create("Continue the approved browser action", task_id=task_id)
            messages = [
                {"role": "system", "content": "rules"},
                {"role": "user", "content": "Open the approved private development endpoint."},
                {"role": "assistant", "tool_calls": [{
                    "id": "browser-open-1",
                    "type": "function",
                    "function": {
                        "name": "browser_open",
                        "arguments": "{\"url\":\"http://192.168.1.10:8080\"}",
                    },
                }]},
            ]
            journal.checkpoint(
                task_id,
                current_step=1,
                state={"agent_session": {
                    "messages": messages,
                    "model": "provider/free-tool-model",
                    "turns": 1,
                    "tool_calls": 1,
                    "in_flight_calls": [{
                        "id": "browser-open-1",
                        "name": "browser_open",
                        "arguments": {"url": "http://192.168.1.10:8080"},
                    }],
                    "status": "executing_tool",
                }},
            )
            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "remember"),
            ):
                with closing(sqlite3.connect(database_path)) as con, con:
                    con.execute(
                        "CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                    )
                    con.execute(
                        "INSERT INTO agent_state(key,value) VALUES(?,?)",
                        (
                            "v2_approval:approval-hash",
                            json.dumps({
                                "task_id": task_id,
                                "tool_call_id": "browser-open-1",
                                "action_hash": "approval-hash",
                            }),
                        ),
                    )

                resumed = kxko.resume_v2_approval_session(
                    "approval-hash",
                    {"success": True, "approved": True, "result": {"status": 200}},
                    succeeded=True,
                )
                saved = TaskJournal(database_path).get(task_id)

        self.assertTrue(resumed)
        session = saved["checkpoint"]["agent_session"]
        self.assertEqual(session["status"], "active")
        self.assertEqual(session["in_flight_calls"], [])
        tool_result = next(
            item for item in session["messages"]
            if item.get("role") == "tool" and item.get("tool_call_id") == "browser-open-1"
        )
        self.assertTrue(json.loads(tool_result["content"])["approved"])


    def test_owner_approval_is_persisted_and_only_pauses_after_exact_delivery(self):
        action = {
            "type": "browser_open",
            "url": "http://192.168.1.20:8080",
            "summary": "Open the local development preview",
        }
        expected_hash = kxko.action_failure_signature(action)
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            order = []
            def queue(command, payload, **kwargs):
                order.append("queue")
                self.assertEqual(command, "permission_request")
                self.assertEqual(payload["action_hash"], expected_hash)
                event_id = kwargs["event_id"]
                self.assertTrue(event_id.startswith("permission:v2:" + expected_hash + ":"))
                with closing(sqlite3.connect(database_path)) as con, con:
                    con.execute(
                        "CREATE TABLE phone_outbox (id TEXT PRIMARY KEY, sent_at TEXT)"
                    )
                    con.execute(
                        "INSERT INTO phone_outbox(id, sent_at) VALUES(?, NULL)",
                        (event_id,),
                    )
                return event_id

            def sync():
                order.append("sync")
                with closing(sqlite3.connect(database_path)) as con, con:
                    # This test queues one permission event; don't depend on a
                    # local closure variable from the queue callback.
                    con.execute(
                        "UPDATE phone_outbox SET sent_at='delivered' WHERE sent_at IS NULL"
                    )
                return 1

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko, "queue_phone_command", side_effect=queue),
                patch.object(kxko, "sync_phone_outbox", side_effect=sync),
                patch.object(kxko.PHONE, "permission_status", return_value={
                    "status": "pending", "request_id": "permission-row-1"
                }),
            ):
                result = kxko._v2_queue_owner_approval(
                    action,
                    "stable-task-id",
                    "Local/private endpoint needs approval.",
                    tool_call_id="browser-open-call-7",
                )

            with closing(sqlite3.connect(database_path)) as con, con:
                mapping = con.execute(
                    "SELECT value FROM agent_state WHERE key=?",
                    ("v2_approval:" + expected_hash,),
                ).fetchone()

        self.assertEqual(result["status"], "approval_required")
        self.assertEqual(order, ["queue", "sync"])
        self.assertIsNotNone(mapping)
        saved = json.loads(mapping[0])
        self.assertEqual(
            {key: saved[key] for key in ("task_id", "tool_call_id", "action_hash", "request_id", "remote_status", "tool_name")},
            {
                "task_id": "stable-task-id",
                "tool_call_id": "browser-open-call-7",
                "action_hash": expected_hash,
                "request_id": "permission-row-1",
                "remote_status": "pending",
                "tool_name": "browser_open",
            },
        )
        self.assertGreater(saved["last_checked_at"], 0)

    def test_already_approved_automatic_permission_is_claimed_inline(self):
        action = {
            "type": "browser_open",
            "url": "http://192.168.1.20:8080",
            "summary": "Open the local development preview",
        }
        expected_hash = kxko.action_failure_signature(action)
        claimed = {
            "claimed": True,
            "action": action,
            "action_hash": expected_hash,
        }
        with (
            patch.object(kxko, "phone_enabled", return_value=True),
            patch.object(kxko, "queue_phone_command", return_value="permission-event-1") as queue,
            patch.object(kxko, "sync_phone_outbox") as sync,
            patch.object(kxko.PHONE, "permission_status", return_value={
                "status": "approved", "request_id": "permission-row-1"
            }),
            patch.object(kxko.PHONE, "claim_permission", return_value=claimed) as claim,
        ):
            result = kxko._v2_queue_owner_approval(
                action,
                "stable-task-id",
                "Temporary automatic approval is active.",
                tool_call_id="browser-open-call-8",
            )

        self.assertTrue(result["proceed"])
        self.assertNotIn("approval_required", result)
        self.assertTrue(result["automatic_permission_claimed"])
        self.assertEqual(result["permission_request_id"], "permission-row-1")
        self.assertEqual(result["action"], action)
        queue.assert_called_once()
        sync.assert_called_once()
        claim.assert_called_once_with("permission-row-1")

    def test_automatic_permission_claim_must_match_the_exact_action(self):
        action = {
            "type": "browser_open",
            "url": "http://192.168.1.20:8080",
        }
        wrong_action = {
            "type": "browser_open",
            "url": "http://192.168.1.21:8080",
        }
        with (
            patch.object(kxko, "phone_enabled", return_value=True),
            patch.object(kxko, "queue_phone_command", return_value="permission-event-2"),
            patch.object(kxko, "sync_phone_outbox"),
            patch.object(kxko.PHONE, "permission_status", return_value={
                "status": "approved", "request_id": "permission-row-2"
            }),
            patch.object(kxko.PHONE, "claim_permission", return_value={
                "claimed": True,
                "action": wrong_action,
                "action_hash": kxko.action_failure_signature(wrong_action),
            }),
        ):
            result = kxko._v2_queue_owner_approval(
                action,
                "stable-task-id",
                "Temporary automatic approval is active.",
                tool_call_id="browser-open-call-9",
            )

        self.assertFalse(result["proceed"])
        self.assertFalse(result["approval_required"])
        self.assertEqual(result["status"], "approval_claim_failed")

    def test_owner_approval_delivery_failure_does_not_leave_a_phantom_mapping(self):
        action = {
            "type": "browser_open",
            "url": "http://192.168.1.20:8080",
        }
        expected_hash = kxko.action_failure_signature(action)
        event_id = "permission:v2:" + expected_hash
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"

            def queue(command, payload, **kwargs):
                with closing(sqlite3.connect(database_path)) as con, con:
                    con.execute(
                        "CREATE TABLE phone_outbox (id TEXT PRIMARY KEY, sent_at TEXT)"
                    )
                    con.execute(
                        "INSERT INTO phone_outbox(id, sent_at) VALUES(?, NULL)",
                        (event_id,),
                    )
                return event_id

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko, "queue_phone_command", side_effect=queue),
                patch.object(kxko, "sync_phone_outbox"),
                patch.object(kxko.PHONE, "permission_status", return_value={"status": "missing"}),
            ):
                result = kxko._v2_queue_owner_approval(
                    action,
                    "stable-task-id",
                    "Local/private endpoint needs approval.",
                    tool_call_id="browser-open-call-7",
                )

            with closing(sqlite3.connect(database_path)) as con, con:
                mapping = con.execute(
                    "SELECT value FROM agent_state WHERE key=?",
                    ("v2_approval:" + expected_hash,),
                ).fetchone()
                queued = con.execute(
                    "SELECT COUNT(*) FROM phone_outbox WHERE id=?",
                    (event_id,),
                ).fetchone()[0]

        self.assertEqual(result["status"], "approval_request_missing")
        self.assertFalse(result["approval_required"])
        self.assertFalse(result["success"])
        self.assertFalse(result["proceed"])
        self.assertIsNone(mapping)
        self.assertEqual(queued, 0)

    def test_consumed_approval_is_not_reported_as_a_live_permission_request(self):
        action = {
            "type": "browser_open",
            "url": "http://192.168.1.20:8080",
        }
        expected_hash = kxko.action_failure_signature(action)
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"

            def queue(command, payload, **kwargs):
                event_id = kwargs["event_id"]
                with closing(sqlite3.connect(database_path)) as con, con:
                    con.execute(
                        "CREATE TABLE phone_outbox (id TEXT PRIMARY KEY, sent_at TEXT)"
                    )
                    con.execute(
                        "INSERT INTO phone_outbox(id, sent_at) VALUES(?, NULL)",
                        (event_id,),
                    )
                return event_id

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko, "queue_phone_command", side_effect=queue),
                patch.object(kxko, "sync_phone_outbox"),
                patch.object(kxko.PHONE, "permission_status", return_value={
                    "status": "consumed", "request_id": "permission-row-used"
                }),
            ):
                result = kxko._v2_queue_owner_approval(
                    action,
                    "stable-task-id",
                    "Local/private endpoint needs approval.",
                    tool_call_id="browser-open-call-7",
                )

            with closing(sqlite3.connect(database_path)) as con, con:
                mapping = con.execute(
                    "SELECT value FROM agent_state WHERE key=?",
                    ("v2_approval:" + expected_hash,),
                ).fetchone()

        self.assertEqual(result["status"], "approval_already_consumed")
        self.assertFalse(result["approval_required"])
        self.assertFalse(result["success"])
        self.assertFalse(result["proceed"])
        self.assertIsNone(mapping)


    def test_missing_mapping_is_reconstructed_from_exact_tool_call_id(self):
        action = {
            "type": "browser_open",
            "url": "http://192.168.1.20:8080",
        }
        approval_hash = kxko.action_failure_signature(action)
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = "approval-missing-mapping-task"
            self._create_pending_approval_task(
                database_path, journal, task_id, approval_hash
            )
            with closing(sqlite3.connect(database_path)) as con, con:
                con.execute(
                    "DELETE FROM agent_state WHERE key=?",
                    ("v2_approval:" + approval_hash,),
                )

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko.PHONE, "permission_status", return_value={"status": "missing"}),
                patch.object(kxko, "remember"),
                patch("kxko.SupabaseToolTransport") as transport,
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Continue the active task."},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    task_id,
                )
                transport.assert_not_called()

            saved = journal.get(task_id)
            with closing(sqlite3.connect(database_path)) as con, con:
                mapping = con.execute(
                    "SELECT value FROM agent_state WHERE key=?",
                    ("v2_approval:" + approval_hash,),
                ).fetchone()

        self.assertTrue(result)
        self.assertEqual(saved["status"], "active")
        session = saved["checkpoint"]["agent_session"]
        tool_result = next(
            item for item in session["messages"]
            if item.get("role") == "tool" and item.get("tool_call_id") == "browser-open-1"
        )
        replacement = json.loads(tool_result["content"])
        self.assertEqual(replacement["result"]["status"], "approval_request_missing")
        self.assertIsNone(mapping)


    def test_recent_approved_permission_is_rechecked_instead_of_cached(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = "approval-recheck-task"
            approval_hash = "approval-recheck-hash"
            self._create_pending_approval_task(
                database_path, journal, task_id, approval_hash
            )
            with closing(sqlite3.connect(database_path)) as con, con:
                con.execute(
                    "UPDATE agent_state SET value=? WHERE key=?",
                    (
                        json.dumps({
                            "task_id": task_id,
                            "tool_call_id": "browser-open-1",
                            "action_hash": approval_hash,
                            "remote_status": "approved",
                            "last_checked_at": time.time(),
                            "tool_name": "browser_open",
                        }),
                        "v2_approval:" + approval_hash,
                    ),
                )

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko.PHONE, "permission_status", return_value={
                    "status": "consumed"
                }) as status_check,
                patch.object(kxko, "resume_v2_approval_session", return_value=True) as resume,
                patch.object(kxko, "remember"),
                patch("kxko.SupabaseToolTransport") as transport,
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Continue the active task."},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    task_id,
                )
                status_check.assert_called_once_with(approval_hash)
                transport.assert_not_called()

            self.assertTrue(result)
            resume.assert_called_once()
            self.assertEqual(
                resume.call_args.args[1]["status"],
                "approval_already_consumed",
            )


    def test_missing_live_permission_resumes_original_task_without_replaying_action(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = "approval-missing-task"
            approval_hash = "approval-missing-hash"
            self._create_pending_approval_task(
                database_path, journal, task_id, approval_hash
            )
            with closing(sqlite3.connect(database_path)) as con, con:
                con.execute(
                    "UPDATE agent_state SET value=? WHERE key=?",
                    (
                        json.dumps({
                            "task_id": task_id,
                            "tool_call_id": "browser-open-1",
                            "action_hash": approval_hash,
                            "remote_status": "pending",
                            "last_checked_at": 0,
                            "tool_name": "browser_open",
                        }),
                        "v2_approval:" + approval_hash,
                    ),
                )

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=True),
                patch.object(kxko.PHONE, "permission_status", return_value={
                    "status": "missing"
                }),
                patch.object(kxko, "remember"),
                patch("kxko.SupabaseToolTransport") as transport,
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Continue the active task."},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    task_id,
                )
                transport.assert_not_called()

            saved = journal.get(task_id)
            with closing(sqlite3.connect(database_path)) as con, con:
                mapping = con.execute(
                    "SELECT value FROM agent_state WHERE key=?",
                    ("v2_approval:" + approval_hash,),
                ).fetchone()

        self.assertTrue(result)
        self.assertEqual(saved["status"], "active")
        session = saved["checkpoint"]["agent_session"]
        self.assertEqual(session["status"], "active")
        tool_result = next(
            item for item in session["messages"]
            if item.get("role") == "tool" and item.get("tool_call_id") == "browser-open-1"
        )
        replacement = json.loads(tool_result["content"])
        self.assertFalse(replacement["success"])
        self.assertEqual(replacement["result"]["status"], "approval_request_missing")
        self.assertIsNone(mapping)


    def _create_pending_approval_task(self, database_path, journal, task_id, approval_hash):
        journal.create("Continue after approval", task_id=task_id)
        transcript = [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "Open the local preview."},
            {"role": "assistant", "tool_calls": [{
                "id": "browser-open-1",
                "function": {
                    "name": "browser_open",
                    "arguments": json.dumps({"url": "http://192.168.1.20:8080"}),
                },
            }]},
            {"role": "tool", "tool_call_id": "browser-open-1", "name": "browser_open",
             "content": json.dumps({
                 "status": "approval_required",
                 "approval_required": True,
                 "approval_id": approval_hash,
                 "summary": "Open the local preview",
             })},
        ]
        journal.checkpoint(
            task_id,
            current_step=1,
            state={"agent_session": {
                "messages": transcript,
                "model": "provider/free-tool-model",
                "turns": 1,
                "tool_calls": 1,
                "status": "approval_required",
            }},
        )
        journal.set_status(task_id, "paused", "owner_approval_pending")
        with closing(sqlite3.connect(database_path)) as con, con:
            con.execute(
                "CREATE TABLE agent_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            con.execute(
                "INSERT INTO agent_state(key,value) VALUES(?,?)",
                (
                    "v2_approval:" + approval_hash,
                    json.dumps({
                        "task_id": task_id,
                        "tool_call_id": "browser-open-1",
                        "action_hash": approval_hash,
                        "remote_status": "pending",
                        "last_checked_at": time.time(),
                        "tool_name": "browser_open",
                    }),
                ),
            )

    def test_active_approval_wait_is_detected_for_scheduler_throttling(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                "kxko-runtime:owner-goal:73",
            ))
            self._create_pending_approval_task(
                database_path, journal, task_id, "active-goal-approval-hash"
            )
            with patch.object(kxko, "DB", database_path):
                waiting = kxko._v2_active_work_waiting_for_approval(
                    [(73, "Build the Roblox game", "active")],
                    [],
                )
                not_waiting = kxko._v2_active_work_waiting_for_approval(
                    [(73, "Build the Roblox game", "completed")],
                    [],
                )
                no_mapping = None
                with closing(sqlite3.connect(database_path)) as con, con:
                    con.execute(
                        "DELETE FROM agent_state WHERE key=?",
                        ("v2_approval:active-goal-approval-hash",),
                    )
                no_mapping = kxko._v2_active_work_waiting_for_approval(
                    [(73, "Build the Roblox game", "active")],
                    [],
                )

        self.assertTrue(waiting)
        self.assertFalse(not_waiting)
        self.assertFalse(no_mapping)

    def test_pending_approval_runs_independent_project_work_without_unpausing_primary(self):
        calls = []

        def fake_transport(messages, tools, model):
            calls.append(messages)
            if len(calls) == 1:
                return {
                    "model": "test/free-agent",
                    "message": {
                        "role": "assistant",
                        "content": "I will inspect an independent part of the project.",
                        "tool_calls": [{
                            "id": "independent-inspection-1",
                            "type": "function",
                            "function": {
                                "name": "inspect_project",
                                "arguments": "{}",
                            },
                        }],
                    },
                }
            return {
                "model": "test/free-agent",
                "message": {
                    "role": "assistant",
                    "content": "I inspected the project state and recorded the next safe step.",
                },
            }

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = "pending-approval-task"
            approval_hash = "pending-approval-hash"
            self._create_pending_approval_task(
                database_path, journal, task_id, approval_hash
            )
            wait_task_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                "kxko-approval-wait:" + task_id + ":" + approval_hash + ":chunk:1",
            ))

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "ACTION_FIELDS", {"inspect_project": set()}),
                patch.object(kxko, "validate_action"),
                patch.object(kxko, "execute_action", return_value={"success": True, "inspection": "project healthy"}),
                patch.object(kxko, "phone_enabled", return_value=False),
                patch.object(kxko, "remember"),
                patch("kxko.SupabaseToolTransport", return_value=fake_transport),
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                    "KXKO_V2_MAX_TOOL_CALLS": "20",
                    "KXKO_V2_MAX_TURNS": "10",
                    "KXKO_V2_APPROVAL_WAIT_INTERVAL_SECONDS": "120",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Open the local preview.", "cycle_number": 7},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    task_id,
                )

            saved_primary = journal.get(task_id)
            saved_wait_task = journal.get(wait_task_id)

        self.assertTrue(result)
        self.assertEqual(len(calls), 2)
        self.assertEqual(saved_primary["status"], "paused")
        self.assertEqual(saved_primary["failure_signature"], "owner_approval_pending")
        self.assertEqual(
            saved_primary["checkpoint"]["agent_session"]["status"],
            "approval_required",
        )
        self.assertIsNotNone(saved_wait_task)
        self.assertEqual(saved_wait_task["status"], "completed")
        self.assertNotEqual(saved_wait_task["task_id"], task_id)

    def test_recent_paused_approval_wait_checkpoint_is_resumed_immediately(self):
        nested_calls = []
        original_run_kxko_v2_session = kxko.run_kxko_v2_session

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = "pending-approval-task"
            approval_hash = "pending-approval-hash"
            self._create_pending_approval_task(
                database_path, journal, task_id, approval_hash
            )
            wait_task_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL,
                "kxko-approval-wait:" + task_id + ":" + approval_hash + ":chunk:1",
            ))
            journal.create("Independent work", task_id=wait_task_id)
            journal.set_status(wait_task_id, "paused")

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "remember"),
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                    "KXKO_V2_APPROVAL_WAIT_INTERVAL_SECONDS": "120",
                }),
                patch.object(
                    kxko,
                    "run_kxko_v2_session",
                    side_effect=lambda *args, **kwargs: nested_calls.append(args[-1]),
                ),
            ):
                result = original_run_kxko_v2_session(
                    {"instruction": "Open the local preview."},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    task_id,
                )
            saved_primary = journal.get(task_id)

        self.assertTrue(result)
        self.assertEqual(nested_calls, [wait_task_id])
        self.assertEqual(saved_primary["status"], "paused")
        self.assertEqual(saved_primary["failure_signature"], "owner_approval_pending")

    def test_next_independent_work_chunk_starts_after_cooldown(self):
        calls = []

        def fake_transport(messages, tools, model):
            calls.append(messages)
            if len(calls) == 1:
                return {
                    "model": "test/free-agent",
                    "message": {
                        "role": "assistant",
                        "content": "I will inspect another independent part of the project.",
                        "tool_calls": [{
                            "id": "independent-inspection-2",
                            "type": "function",
                            "function": {
                                "name": "inspect_project",
                                "arguments": "{}",
                            },
                        }],
                    },
                }
            return {
                "model": "test/free-agent",
                "message": {
                    "role": "assistant",
                    "content": "The next independent project area has been inspected.",
                },
            }

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = "pending-approval-task"
            approval_hash = "pending-approval-hash"
            self._create_pending_approval_task(
                database_path, journal, task_id, approval_hash
            )
            wait_base = "kxko-approval-wait:" + task_id + ":" + approval_hash
            first_wait_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL, wait_base + ":chunk:1"
            ))
            second_wait_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL, wait_base + ":chunk:2"
            ))
            journal.create("First independent chunk", task_id=first_wait_id)
            journal.checkpoint(
                first_wait_id,
                current_step=1,
                state={"agent_session": {
                    "messages": [
                        {"role": "assistant", "content": "Inspected the terrain layout and found a separate improvement."}
                    ],
                    "status": "completed",
                }},
            )
            journal.set_status(first_wait_id, "completed")
            with closing(sqlite3.connect(database_path)) as con, con:
                con.execute(
                    "UPDATE runtime_tasks SET updated_at=0 WHERE task_id=?",
                    (first_wait_id,),
                )

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "ACTION_FIELDS", {"inspect_project": set()}),
                patch.object(kxko, "validate_action"),
                patch.object(kxko, "execute_action", return_value={"success": True, "inspection": "second area healthy"}),
                patch.object(kxko, "phone_enabled", return_value=False),
                patch.object(kxko, "remember"),
                patch("kxko.SupabaseToolTransport", return_value=fake_transport),
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                    "KXKO_V2_MAX_TOOL_CALLS": "20",
                    "KXKO_V2_MAX_TURNS": "10",
                    "KXKO_V2_APPROVAL_WAIT_INTERVAL_SECONDS": "120",
                    "KXKO_V2_APPROVAL_WAIT_MAX_CHUNKS": "2",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Open the local preview.", "cycle_number": 8},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    task_id,
                )

            saved_primary = journal.get(task_id)
            saved_second_wait = journal.get(second_wait_id)

        self.assertTrue(result)
        self.assertEqual(len(calls), 2)
        self.assertEqual(saved_primary["status"], "paused")
        self.assertEqual(saved_second_wait["status"], "completed")

    def test_approval_wait_continues_past_legacy_chunk_limit(self):
        calls = []

        def fake_transport(messages, tools, model):
            calls.append(messages)
            if len(calls) == 1:
                return {
                    "model": "test/free-agent",
                    "message": {
                        "role": "assistant",
                        "content": "I will inspect another independent part of the project.",
                        "tool_calls": [{
                            "id": "independent-inspection-after-five",
                            "type": "function",
                            "function": {
                                "name": "inspect_project",
                                "arguments": "{}",
                            },
                        }],
                    },
                }
            return {
                "model": "test/free-agent",
                "message": {
                    "role": "assistant",
                    "content": "The next independent project area has been inspected.",
                },
            }

        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "runtime.sqlite3"
            journal = TaskJournal(database_path)
            task_id = "pending-approval-task"
            approval_hash = "pending-approval-hash"
            self._create_pending_approval_task(
                database_path, journal, task_id, approval_hash
            )
            wait_base = "kxko-approval-wait:" + task_id + ":" + approval_hash

            # Migrate a realistic existing installation with five completed
            # chunks (the former default lifetime limit) and no cursor record.
            for chunk_index in range(1, 6):
                previous_id = str(uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    wait_base + ":chunk:" + str(chunk_index),
                ))
                journal.create(
                    "Previously completed independent work " + str(chunk_index),
                    task_id=previous_id,
                )
                journal.checkpoint(
                    previous_id,
                    current_step=1,
                    state={"agent_session": {
                        "messages": [{
                            "role": "assistant",
                            "content": "Completed independent inspection " + str(chunk_index),
                        }],
                        "status": "completed",
                    }},
                )
                journal.set_status(previous_id, "completed")
                with closing(sqlite3.connect(database_path)) as con, con:
                    con.execute(
                        "UPDATE runtime_tasks SET updated_at=0 WHERE task_id=?",
                        (previous_id,),
                    )

            sixth_wait_id = str(uuid.uuid5(
                uuid.NAMESPACE_URL, wait_base + ":chunk:6"
            ))

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "ACTION_FIELDS", {"inspect_project": set()}),
                patch.object(kxko, "validate_action"),
                patch.object(kxko, "execute_action", return_value={"success": True, "inspection": "sixth area healthy"}),
                patch.object(kxko, "phone_enabled", return_value=False),
                patch.object(kxko, "remember"),
                patch("kxko.SupabaseToolTransport", return_value=fake_transport),
                patch.dict(os.environ, {
                    "KXKO_V2_AGENT_ENABLED": "true",
                    "KXKO_AGENT_SECRET": "test-secret",
                    "KXKO_V2_MAX_TOOL_CALLS": "20",
                    "KXKO_V2_MAX_TURNS": "10",
                    "KXKO_V2_APPROVAL_WAIT_INTERVAL_SECONDS": "30",
                    # Legacy cap must no longer prevent chunk six from starting.
                    "KXKO_V2_APPROVAL_WAIT_MAX_CHUNKS": "1",
                }),
            ):
                result = kxko.run_kxko_v2_session(
                    {"instruction": "Open the local preview.", "cycle_number": 9},
                    [],
                    None,
                    FakeBudget(),
                    journal,
                    task_id,
                )

            saved_primary = journal.get(task_id)
            saved_sixth_wait = journal.get(sixth_wait_id)

        self.assertTrue(result)
        self.assertEqual(len(calls), 2)
        self.assertEqual(saved_primary["status"], "paused")
        self.assertEqual(saved_primary["failure_signature"], "owner_approval_pending")
        self.assertIsNotNone(saved_sixth_wait)
        self.assertEqual(saved_sixth_wait["status"], "completed")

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


    def test_disabled_phone_bridge_keeps_desktop_inbox_messages_available(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "inbox.sqlite3"
            with closing(sqlite3.connect(database_path)) as con, con:
                con.execute(
                    "CREATE TABLE phone_inbox (id TEXT PRIMARY KEY, conversation_id TEXT, "
                    "message_type TEXT, body TEXT, processed_at TEXT, created_at TEXT)"
                )
                con.execute(
                    "INSERT INTO phone_inbox VALUES (?, ?, ?, ?, NULL, ?)",
                    ("old-phone", "phone-thread", "message", "old phone message", "1"),
                )
                con.execute(
                    "INSERT INTO phone_inbox VALUES (?, ?, ?, ?, NULL, ?)",
                    ("desktop-task", "desktop-thread", "desktop_task", "Build the Vectron", "2"),
                )

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=False),
            ):
                rows = kxko.pending_phone_messages()

        self.assertEqual(
            [(row[0], row[2]) for row in rows],
            [("desktop-task", "desktop_task")],
        )

    def test_desktop_owner_reply_persists_and_acknowledges_with_phone_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            database_path = Path(directory) / "desktop-reply.sqlite3"
            with closing(sqlite3.connect(database_path)) as con, con:
                con.execute(
                    "CREATE TABLE desktop_conversations (id TEXT PRIMARY KEY, updated_at TEXT)"
                )
                con.execute(
                    "CREATE TABLE desktop_messages (id TEXT PRIMARY KEY, conversation_id TEXT, "
                    "role TEXT, body TEXT, created_at TEXT)"
                )
                con.execute(
                    "CREATE TABLE phone_inbox (id TEXT PRIMARY KEY, conversation_id TEXT, "
                    "message_type TEXT, body TEXT, processed_at TEXT)"
                )
                con.execute(
                    "INSERT INTO desktop_conversations(id, updated_at) VALUES (?, ?)",
                    ("desktop-thread", "before"),
                )
                con.execute(
                    "INSERT INTO phone_inbox(id, conversation_id, message_type, body) "
                    "VALUES (?, ?, ?, ?)",
                    ("desktop-owner-1", "desktop-thread", "desktop_task", "Build the Vectron"),
                )

            with (
                patch.object(kxko, "DB", database_path),
                patch.object(kxko, "phone_enabled", return_value=False),
            ):
                result = kxko.deliver_owner_reply(
                    "desktop-thread",
                    ["desktop-owner-1"],
                    "I inspected the Vectron project and am continuing the model.",
                )
                with kxko.database_connection() as con:
                    persisted = con.execute(
                        "SELECT body FROM desktop_messages "
                        "WHERE conversation_id=? AND role='assistant'",
                        ("desktop-thread",),
                    ).fetchone()
                    processed = con.execute(
                        "SELECT processed_at FROM phone_inbox WHERE id=?",
                        ("desktop-owner-1",),
                    ).fetchone()

        self.assertTrue(result["success"])
        self.assertTrue(result["delivered"])
        self.assertEqual(result["channel"], "desktop")
        self.assertIsNotNone(persisted)
        self.assertTrue(persisted[0])
        self.assertIsNotNone(processed[0])


if __name__ == "__main__":
    unittest.main()
