import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import kxko_recovery_supervisor as supervisor


class RecoverySupervisorTests(unittest.TestCase):
    def test_watchdog_runs_one_recovery_cycle(self):
        with patch.object(supervisor, "process_incidents") as process:
            supervisor.run_supervisor_cycle_with_watchdog()
        process.assert_called_once_with()

    def test_watchdog_propagates_cycle_errors(self):
        with patch.object(
            supervisor, "process_incidents", side_effect=RuntimeError("cycle failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "cycle failed"):
                supervisor.run_supervisor_cycle_with_watchdog()

    def test_only_repeated_failure_pauses_become_incidents(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "runtime.sqlite3"
            with closing(sqlite3.connect(database)) as con, con:
                con.execute("""
                    CREATE TABLE runtime_tasks (
                        task_id TEXT, goal TEXT, status TEXT,
                        checkpoint_json TEXT, updated_at REAL
                    )
                """)
                # Put the recoverable task outside the old newest-20 window.
                for index in range(25):
                    checkpoint = {"agent_session": {
                        "reason": "owner_approval_pending", "turns": 9, "tool_calls": 8,
                        "messages": [{"role": "tool", "content": "approval wait"}],
                    }}
                    con.execute(
                        "INSERT INTO runtime_tasks VALUES(?,?,?,?,?)",
                        (f"approval-{index}", "test goal", "paused", json.dumps(checkpoint), 100.0 + index),
                    )
                for task_id, reason in (
                    ("repeat", "repeated_identical_tool_failure"),
                    ("limit", "emergency_model_turn_limit"),
                ):
                    checkpoint = {"agent_session": {
                        "reason": reason, "turns": 9, "tool_calls": 8,
                        "messages": [{"role": "tool", "content": "failed"}],
                    }}
                    con.execute(
                        "INSERT INTO runtime_tasks VALUES(?,?,?,?,?)",
                        (task_id, "test goal", "paused", json.dumps(checkpoint), 10.0),
                    )
            with patch.object(supervisor, "RUNTIME_DB", database):
                incidents = supervisor.read_paused_tasks()
            self.assertEqual([item["task_id"] for item in incidents], ["repeat"])

    def test_verified_repair_reactivates_only_matching_recovery_paused_task(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "runtime.sqlite3"
            checkpoint = {
                "agent_session": {
                    "reason": "repeated_identical_tool_failure",
                    "status": "paused",
                    "messages": [{"role": "user", "content": "Build the Rail Builder plugin"}],
                    "failure_counts": {"old-failure": 6},
                    "recent_call_signatures": [{"signature": "old-read", "mutating": False}],
                    "in_flight_calls": [],
                }
            }
            with closing(sqlite3.connect(database)) as con, con:
                con.execute("""
                    CREATE TABLE runtime_tasks (
                        task_id TEXT PRIMARY KEY, goal TEXT, status TEXT,
                        checkpoint_json TEXT, updated_at REAL
                    )
                """)
                con.execute(
                    "INSERT INTO runtime_tasks VALUES(?,?,?,?,?)",
                    ("recoverable", "Build Rail Builder", "paused",
                     json.dumps(checkpoint), 1.0),
                )
                con.execute(
                    "INSERT INTO runtime_tasks VALUES(?,?,?,?,?)",
                    ("owner-approval", "Other task", "paused",
                     json.dumps({"agent_session": {
                         "reason": "owner_approval_pending", "messages": []
                     }}), 1.0),
                )

            with patch.object(supervisor, "RUNTIME_DB", database):
                self.assertTrue(supervisor.resume_task_after_verified_repair("recoverable"))
                self.assertFalse(supervisor.resume_task_after_verified_repair("owner-approval"))

            with closing(sqlite3.connect(database)) as con:
                rows = {
                    row[0]: (row[1], json.loads(row[2]))
                    for row in con.execute(
                        "SELECT task_id,status,checkpoint_json FROM runtime_tasks"
                    )
                }
            status, resumed = rows["recoverable"]
            session = resumed["agent_session"]
            self.assertEqual(status, "active")
            self.assertEqual(session["reason"], "verified_repair_pushed_resume")
            self.assertEqual(session["failure_counts"], {})
            self.assertEqual(session["recent_call_signatures"], [])
            self.assertIn("RECOVERY REPAIR VERIFIED AND PUSHED TO MAIN", session["messages"][-1]["content"])
            self.assertEqual(rows["owner-approval"][0], "paused")

    def test_incident_fingerprint_is_recorded_once(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "incidents.sqlite3"
            item = {"task_id": "task-1", "reason": "repeated_identical_tool_failure"}
            with patch.object(supervisor, "INCIDENT_DB", database):
                supervisor.init_incidents()
                self.assertFalse(supervisor.already_recorded("fingerprint"))
                supervisor.record_incident(
                    item, "fingerprint", "diagnosed_owner_review_required",
                    {"provider": "nvidia", "analysis": {"root_cause": "test"}},
                )
                self.assertTrue(supervisor.already_recorded("fingerprint"))
                with closing(sqlite3.connect(database)) as con, con:
                    row = con.execute(
                        "SELECT task_id,status,diagnosis_json FROM incidents"
                    ).fetchone()
            self.assertEqual(row[0], "task-1")
            self.assertEqual(row[1], "diagnosed_owner_review_required")
            self.assertEqual(json.loads(row[2])["provider"], "nvidia")

    def test_high_confidence_diagnosis_without_source_change_can_resume(self):
        analysis = {
            "confidence": "high",
            "requires_owner_approval": False,
            "code_change_required": False,
            "safe_repair_plan": ["Inspect the live Studio connection and recover it."],
            "verification_plan": ["Confirm a fresh Studio request succeeds."],
        }
        self.assertTrue(supervisor.diagnosis_is_safe_to_resume(analysis))

    def test_loop_pause_can_resume_from_a_safe_diagnosis_plan(self):
        analysis = {
            "confidence": "high",
            "requires_owner_approval": False,
            "code_change_required": False,
            "safe_repair_plan": ["Stop reading the missing file and choose a concrete action."],
            "verification_plan": ["Confirm a new non-read action succeeds."],
        }
        self.assertTrue(supervisor.diagnosis_is_safe_to_resume(
            analysis, {"reason": "repeated_identical_tool_failure"}
        ))

    def test_diagnosis_only_handoff_rejects_missing_patch_decision_or_owner_approval(self):
        base = {
            "confidence": "high",
            "requires_owner_approval": False,
            "safe_repair_plan": ["Inspect the current application state."],
            "verification_plan": ["Verify the real operation."],
        }
        self.assertFalse(supervisor.diagnosis_is_safe_to_resume(base))
        self.assertFalse(supervisor.diagnosis_is_safe_to_resume({
            **base, "code_change_required": True,
        }))
        self.assertFalse(supervisor.diagnosis_is_safe_to_resume({
            **base, "code_change_required": False, "requires_owner_approval": True,
        }))
        self.assertFalse(supervisor.diagnosis_is_safe_to_resume({
            **base, "code_change_required": False, "confidence": "medium",
        }))

    def test_nvidia_patch_prompt_stays_below_gateway_limit(self):
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps({"provider": "nvidia", "text": json.dumps({"unified_diff": ""})}).encode()

        item = {
            "task_id": "task-large-evidence",
            "reason": "repeated_identical_tool_failure",
            "evidence": "E" * 30000,
            "goal": "Repair the managed Roblox plugin",
        }
        diagnosis = {"analysis": {"root_cause": "R" * 12000}}
        with (
            patch.object(supervisor, "load_agent_secret", return_value="test-secret"),
            patch.object(supervisor, "relevant_source_context", return_value="S" * 18000),
            patch.object(supervisor.urllib.request, "urlopen", return_value=FakeResponse()) as urlopen,
        ):
            result = supervisor.ask_nvidia_patch(item, diagnosis, "L" * 12000)

        request = urlopen.call_args.args[0]
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(result["provider"], "nvidia")
        self.assertLessEqual(len(body["prompt"]), 40000)
        self.assertIn("DIAGNOSIS (bounded", body["prompt"])
        self.assertIn("REDACTED SOURCE EXCERPTS (bounded)", body["prompt"])

    def test_repair_rejection_is_retried_after_short_cooldown(self):
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "incidents.sqlite3"
            item = {"task_id": "task-retry", "reason": "repeated_identical_tool_failure"}
            with patch.object(supervisor, "INCIDENT_DB", database):
                supervisor.init_incidents()
                with patch.object(supervisor.time, "time", return_value=1000.0):
                    supervisor.record_incident(
                        item, "retry-fingerprint", "repair_rejected_owner_review",
                        {"repair": {"error": "HTTP 413 prompt too long"}},
                    )
                    self.assertTrue(supervisor.already_recorded("retry-fingerprint"))
                with patch.object(supervisor.time, "time", return_value=1061.0):
                    self.assertFalse(supervisor.already_recorded("retry-fingerprint"))

    def test_redaction_removes_common_credentials(self):
        text = "Authorization: Bearer abcdef123456 api_key=sk-abcdefghijklmnop"
        result = supervisor.redact(text)
        self.assertNotIn("abcdef123456", result)
        self.assertNotIn("sk-abcdefghijklmnop", result)
        self.assertIn("[REDACTED]", result)


    def test_transcript_audit_recognizes_successful_file_read(self):
        evidence = [
            {"role": "assistant", "tool_calls": [{
                "id": "read-1", "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"path": "plugin.lua"}),
                },
            }]},
            {"role": "tool", "tool_call_id": "read-1", "name": "read_file",
             "content": json.dumps("-- plugin source\\nlocal value = 1")},
        ]
        audit = supervisor.summarize_tool_transcript(evidence)
        self.assertIn("read_file: SUCCEEDED_WITH_CONTENT", audit)
        self.assertNotIn("FAILED", audit)

    def test_transcript_audit_reports_matched_tool_error(self):
        evidence = [
            {"role": "assistant", "tool_calls": [{
                "id": "read-2", "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"path": "missing.lua"}),
                },
            }]},
            {"role": "tool", "tool_call_id": "read-2", "name": "read_file",
             "content": json.dumps({"error": "File does not exist.", "success": False})},
        ]
        audit = supervisor.summarize_tool_transcript(evidence)
        self.assertIn("read_file: FAILED", audit)
        self.assertIn("File does not exist.", audit)

    def test_transcript_audit_flags_repeated_identical_successful_calls(self):
        call = {"type": "function", "id": "read-3", "function": {
            "name": "read_file",
            "arguments": json.dumps({"path": "plugin.lua"}),
        }}
        evidence = [
            {"role": "assistant", "tool_calls": [call, {**call, "id": "read-4"}]},
            {"role": "tool", "tool_call_id": "read-3", "name": "read_file",
             "content": json.dumps("-- source")},
            {"role": "tool", "tool_call_id": "read-4", "name": "read_file",
             "content": json.dumps("-- source")},
        ]
        audit = supervisor.summarize_tool_transcript(evidence)
        self.assertIn("identical arguments repeated 2 times", audit)

    def test_tool_incident_preserves_exact_error_and_message(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = Path(temp) / "nvidia_incident_queue.jsonl"
            event = {
                "event_id": "event-1",
                "task_id": "task-1",
                "tool": "read_file",
                "operation": "read",
                "arguments": {"path": "game.ServerScriptService.BR648 CustomTrack"},
                "result": {"success": False, "error": "File does not exist."},
                "error": "File does not exist.",
                "message": "Read file failed",
                "created_at": 1234,
            }
            queue.write_text(json.dumps(event) + "\n", encoding="utf-8")
            with patch.object(supervisor, "STATE_DIR", Path(temp)):
                incidents = supervisor.read_tool_incidents()

        self.assertEqual(len(incidents), 1)
        incident = incidents[0]
        self.assertEqual(incident["tool"], "read_file")
        self.assertIn("BR648 CustomTrack", incident["arguments"])
        self.assertIn("File does not exist", incident["result"])
        self.assertEqual(incident["error"], "File does not exist.")
        self.assertEqual(incident["message"], "Read file failed")
        self.assertIn("File does not exist", incident["evidence"])

    def test_repeated_loop_notifications_for_one_task_are_deduplicated(self):
        with tempfile.TemporaryDirectory() as temp:
            queue = Path(temp) / "nvidia_incident_queue.jsonl"
            events = []
            for index in range(12):
                events.append({
                    "event_id": f"event-{index}",
                    "task_id": "same-task",
                    "tool": "invoke_capability",
                    "operation": "workspace.search_text",
                    "arguments": {"query": f"term-{index}"},
                    "result": {"success": False, "error": "read-only no-progress guard"},
                    "error": "read-only no-progress guard",
                    "reason": "read_only_no_progress_loop",
                    "created_at": 1000 + index,
                })
            queue.write_text(
                "".join(json.dumps(event) + "\n" for event in events),
                encoding="utf-8",
            )
            with patch.object(supervisor, "STATE_DIR", Path(temp)):
                incidents = supervisor.read_tool_incidents()
        self.assertEqual(len(incidents), 1)
        self.assertEqual(incidents[0]["event_id"], "event-11")
        self.assertEqual(incidents[0]["task_id"], "same-task")

    def test_empty_patch_response_is_not_mistaken_for_a_diff(self):
        self.assertFalse(supervisor.patch_payload_has_diff({
            "provider": "nvidia",
            "text": json.dumps({"unified_diff": ""}),
        }))
        self.assertTrue(supervisor.patch_payload_has_diff({
            "provider": "nvidia",
            "text": json.dumps({"unified_diff": "diff --git a/a.py b/a.py\\n--- a/a.py\\n+++ b/a.py\\n@@ -1 +1 @@\\n-old\\n+new"}),
        }))

    def test_observation_only_guard_output_is_classified_as_no_progress_loop(self):
        event = {
            "reason": "tool_failure",
            "tool": "invoke_capability",
            "operation": "workspace.search_text",
            "result": {
                "success": False,
                "error": (
                    "Stopped this read-only action: the task has made four consecutive "
                    "observations/searches without taking a concrete action."
                ),
            },
        }
        self.assertEqual(
            supervisor.classify_tool_incident_reason(event),
            "repeated_tool_call_no_progress",
        )
        event["result"] = {
            "error": "LOOP GUARD: both tools are unavailable during this diversion."
        }
        self.assertEqual(
            supervisor.classify_tool_incident_reason(event),
            "repeated_tool_call_no_progress",
        )

    def test_missing_roblox_instance_is_not_classified_as_plugin_read_block(self):
        event = {
            "reason": "tool_failure",
            "tool": "read_file",
            "arguments": {"path": "game.ServerScriptService.BR648 CustomTrack"},
            "result": {"success": False, "error": "File does not exist."},
            "error": "File does not exist.",
        }
        self.assertEqual(supervisor.classify_tool_incident_reason(event), "tool_failure")


if __name__ == "__main__":
    unittest.main()

    def test_diagnosis_falls_back_to_local_model_when_hosted_providers_fail(self):
        item = {"task_id": "task-local", "reason": "repeated_identical_tool_failure", "evidence": "{}"}
        local_text = json.dumps({
            "root_cause": "repeated inspection",
            "confidence": "medium",
            "confidence_score": 50,
            "safe_repair_plan": ["switch strategy"],
            "verification_plan": ["rerun"],
            "requires_owner_approval": False,
            "code_change_required": False,
            "do_not_resume_until": "plan used",
        })
        with (
            patch.object(supervisor, "load_agent_secret", return_value="test-secret"),
            patch.object(supervisor.urllib.request, "urlopen", side_effect=OSError("providers down")),
            patch.object(
                supervisor, "_ask_local_ollama",
                return_value={"text": local_text, "provider": "ollama-local",
                              "model": "qwen2.5-coder:3b", "cycle_id": "local-1"},
            ) as local,
        ):
            result = supervisor.ask_nvidia(item, "recent log")
        local.assert_called_once()
        self.assertEqual(result["provider"], "ollama-local")
        self.assertEqual(result["analysis"]["root_cause"], "repeated inspection")

    def test_patch_request_falls_back_to_local_model_when_hosted_providers_fail(self):
        item = {"task_id": "task-local-patch", "reason": "repeated_identical_tool_failure"}
        with (
            patch.object(supervisor, "load_agent_secret", return_value="test-secret"),
            patch.object(supervisor, "relevant_source_context", return_value="source"),
            patch.object(supervisor.urllib.request, "urlopen", side_effect=OSError("providers down")),
            patch.object(
                supervisor, "_ask_local_ollama",
                return_value={"text": json.dumps({"unified_diff": ""}), "provider": "ollama-local",
                              "model": "qwen2.5-coder:3b", "cycle_id": "local-2"},
            ) as local,
        ):
            result = supervisor.ask_nvidia_patch(item, {"analysis": {}}, "log")
        local.assert_called_once()
        self.assertEqual(result["provider"], "ollama-local")
        self.assertIn("unified_diff", result["text"])

    def test_local_prompt_is_compacted_to_a_cpu_friendly_size(self):
        prompt = "INSTRUCTIONS\n" + ("I" * 4000) + "\nINCIDENT:\n" + ("X" * 12000)
        compact = supervisor._compact_local_prompt(prompt, 5000)
        self.assertLessEqual(len(compact), 5000)
        self.assertTrue(compact.startswith("INSTRUCTIONS"))
        self.assertIn("trimmed for the local model", compact)

    def test_local_prompt_under_limit_is_unchanged(self):
        prompt = "short prompt"
        self.assertEqual(supervisor._compact_local_prompt(prompt, 5000), prompt)
