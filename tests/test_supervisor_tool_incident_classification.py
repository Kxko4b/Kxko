import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko_recovery_supervisor as supervisor


class ToolIncidentClassificationTests(unittest.TestCase):
    def test_generic_tool_failure_with_no_progress_guard_is_reclassified(self):
        event = {
            "reason": "tool_failure",
            "result": (
                "NO-PROGRESS GUARD: this exact tool call has already been requested "
                "3 times and repeating it cannot advance the task."
            ),
        }
        self.assertEqual(
            supervisor.classify_tool_incident_reason(event),
            "repeated_tool_call_no_progress",
        )

    def test_explicit_recovery_reason_is_preserved(self):
        event = {
            "reason": "read_only_no_progress_loop",
            "result": "The read-only loop was detected.",
        }
        self.assertEqual(
            supervisor.classify_tool_incident_reason(event),
            "read_only_no_progress_loop",
        )

    def test_unrelated_tool_failure_stays_generic(self):
        event = {"reason": "tool_failure", "result": "Network timeout."}
        self.assertEqual(
            supervisor.classify_tool_incident_reason(event),
            "tool_failure",
        )

    def test_read_tool_incidents_emits_repairable_reason(self):
        with tempfile.TemporaryDirectory() as temporary:
            queue = Path(temporary) / "nvidia_incident_queue.jsonl"
            queue.write_text(
                json.dumps({
                    "event_id": "event-1",
                    "task_id": "task-1",
                    "tool": "get_active_window",
                    "reason": "tool_failure",
                    "result": "NO-PROGRESS GUARD: repeating it cannot advance.",
                    "created_at": 1000,
                }) + "\n",
                encoding="utf-8",
            )
            with patch.object(supervisor, "STATE_DIR", Path(temporary)):
                incidents = supervisor.read_tool_incidents()
        self.assertEqual(len(incidents), 1)
        self.assertEqual(incidents[0]["reason"], "repeated_tool_call_no_progress")


if __name__ == "__main__":
    unittest.main()
