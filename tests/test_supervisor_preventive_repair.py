import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from kxko_recovery_supervisor import (
    MAX_INCIDENTS_PER_CYCLE,
    REDIAGNOSE_SECONDS,
    already_recorded,
    diagnosis_is_safe_to_resume,
    init_incidents,
    record_incident,
    repair_gate,
)


class PreventiveRepairPolicyTests(unittest.TestCase):
    def test_supervisor_limits_each_poll_to_one_new_incident(self):
        self.assertEqual(MAX_INCIDENTS_PER_CYCLE, 1)

    def test_no_progress_loop_can_resume_from_safe_diagnosis_plan(self):
        analysis = {
            "confidence": "high",
            "confidence_score": 95,
            "requires_owner_approval": False,
            "code_change_required": False,
            "safe_repair_plan": ["Choose a concrete action"],
            "verification_plan": ["Verify task advances"],
        }
        item = {"reason": "read_only_no_progress_loop"}
        self.assertTrue(diagnosis_is_safe_to_resume(analysis, item))
        self.assertEqual(
            repair_gate(analysis, False, item),
            (False, "no_code_change_requested"),
        )

    def test_repeated_identical_tool_failure_can_resume_from_safe_diagnosis_plan(self):
        analysis = {
            "confidence": "high",
            "confidence_score": 90,
            "requires_owner_approval": False,
            "code_change_required": False,
            "safe_repair_plan": ["Stop repeating the failed tool call"],
            "verification_plan": ["Verify a different action is selected"],
        }
        item = {"reason": "repeated_identical_tool_failure"}
        self.assertFalse(diagnosis_is_safe_to_resume(analysis, item))
        self.assertEqual(
            repair_gate(analysis, False, item),
            (False, "no_code_change_requested"),
        )

    def test_other_no_code_diagnoses_remain_handoff_only(self):
        analysis = {
            "confidence": "high",
            "confidence_score": 95,
            "requires_owner_approval": False,
            "code_change_required": False,
            "safe_repair_plan": ["Use existing tool"],
            "verification_plan": ["Confirm result"],
        }
        item = {"reason": "tool_failure"}
        self.assertTrue(diagnosis_is_safe_to_resume(analysis, item))
        self.assertEqual(repair_gate(analysis, False, item), (False, "no_code_change_requested"))

    def test_preventive_repair_still_obeys_dashboard_confidence_floor(self):
        analysis = {
            "confidence": "medium",
            "confidence_score": 20,
            "requires_owner_approval": True,
            "code_change_required": True,
        }
        item = {"reason": "read_only_no_progress_loop"}
        self.assertEqual(
            repair_gate(analysis, True, item),
            (False, "dashboard_approval_active_but_confidence_score_below_25_or_missing"),
        )

    def test_repeated_call_no_progress_is_preventively_repaired(self):
        analysis = {
            "confidence": "high",
            "confidence_score": 90,
            "requires_owner_approval": False,
            "code_change_required": True,
            "safe_repair_plan": ["Choose a different action"],
            "verification_plan": ["Verify a fresh action is selected"],
        }
        item = {"reason": "repeated_tool_call_no_progress"}
        self.assertFalse(diagnosis_is_safe_to_resume(analysis, item))
        self.assertEqual(
            repair_gate(analysis, False, item),
            (True, "strict_high_confidence_no_approval_gate"),
        )

    def test_explicit_code_change_still_passes_strict_repair_gate(self):
        analysis = {
            "confidence": "high",
            "confidence_score": 90,
            "requires_owner_approval": False,
            "code_change_required": True,
        }
        self.assertEqual(
            repair_gate(analysis, False, {"reason": "read_only_no_progress_loop"}),
            (True, "strict_high_confidence_no_approval_gate"),
        )

    def test_verified_repair_can_be_rediagnosed_after_cooldown(self):
        item = {"task_id": "task-1", "reason": "repeated_identical_tool_failure"}
        with tempfile.TemporaryDirectory() as temp:
            database = Path(temp) / "incidents.sqlite3"
            with patch("kxko_recovery_supervisor.INCIDENT_DB", database):
                init_incidents()
                record_incident(item, "fp", "verified_main_push_owner_review", {})
                self.assertTrue(already_recorded("fp"))
                with closing(sqlite3.connect(database)) as con, con:
                    con.execute(
                        "UPDATE incidents SET updated_at=? WHERE fingerprint=?",
                        (time.time() - REDIAGNOSE_SECONDS - 1, "fp"),
                    )
                self.assertFalse(already_recorded("fp"))


if __name__ == "__main__":
    unittest.main()
