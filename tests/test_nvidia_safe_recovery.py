import contextlib
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class NvidiaSafeRecoveryTests(unittest.TestCase):
    def _write_incident(self, folder, status, analysis, repair=None):
        state_dir = Path(folder) / "KxkoSync"
        state_dir.mkdir(parents=True, exist_ok=True)
        database = state_dir / "recovery_incidents.sqlite3"
        diagnosis = {
            "provider": "nvidia",
            "model": "nvidia-test-model",
            "analysis": analysis,
            "repair": repair or {},
        }
        with contextlib.closing(sqlite3.connect(database)) as con:
            con.execute("""
                create table incidents (
                    fingerprint text primary key,
                    task_id text not null,
                    reason text not null,
                    status text not null,
                    diagnosis_json text not null default '{}',
                    created_at real not null,
                    updated_at real not null
                )
            """)
            con.execute(
                "insert into incidents values(?,?,?,?,?,?,?)",
                (
                    "fingerprint", "task-1", "repeated_identical_tool_failure",
                    status, json.dumps(diagnosis), time.time() - 1, time.time(),
                ),
            )
            con.commit()

    def test_verified_diagnosis_interrupts_long_recovery_cooldown(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_incident(folder, "verified_diagnosis_safe_to_resume", {
                "confidence": "high",
                "requires_owner_approval": False,
                "code_change_required": False,
                "safe_repair_plan": ["Use a distinct targeted Studio inspection."],
                "verification_plan": ["Confirm a fresh Studio result."],
            })
            with patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                self.assertTrue(kxko._v2_nvidia_verified_recovery_waiting())

    def test_unverified_or_owner_review_incident_does_not_interrupt_cooldown(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_incident(folder, "diagnosed_owner_review_required", {
                "confidence": "high",
                "requires_owner_approval": True,
                "code_change_required": False,
                "safe_repair_plan": ["Wait for owner approval."],
                "verification_plan": ["Verify after approval."],
            })
            with patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                self.assertFalse(kxko._v2_nvidia_verified_recovery_waiting())

    def test_accepts_verified_diagnosis_only_handoff(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_incident(folder, "verified_diagnosis_safe_to_resume", {
                "confidence": "high",
                "requires_owner_approval": False,
                "code_change_required": False,
                "root_cause": "Studio was not ready after restart.",
                "safe_repair_plan": ["Inspect the live Plugins UI and bridge state."],
                "verification_plan": ["Confirm the target plugin is visible and working."],
            })
            with patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                result = kxko._v2_nvidia_safe_recovery_diagnosis(
                    "task-1", "repeated_identical_tool_failure"
                )
        self.assertIsNotNone(result)
        self.assertEqual(result["verified_recovery"]["mode"], "diagnosis_only")
        self.assertFalse(result["verified_recovery"]["code_change_required"])

    def test_accepts_current_no_code_diagnosis_as_diagnosis_only_handoff(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_incident(folder, "diagnosed_no_code_change_required", {
                "confidence": "high",
                "requires_owner_approval": False,
                "code_change_required": False,
                "root_cause": "The task repeatedly read a missing state file.",
                "safe_repair_plan": ["Stop reading that file and choose a concrete action."],
                "verification_plan": ["Confirm a new non-read action completes."],
            })
            with patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                result = kxko._v2_nvidia_safe_recovery_diagnosis(
                    "task-1", "repeated_identical_tool_failure"
                )
        self.assertIsNotNone(result)
        self.assertEqual(result["verified_recovery"]["mode"], "diagnosis_only")

    def test_requires_verified_main_push_for_code_change_diagnosis(self):
        analysis = {
            "confidence": "high",
            "requires_owner_approval": False,
            "code_change_required": True,
            "safe_repair_plan": ["Repair the source-code defect."],
            "verification_plan": ["Run the focused regression tests."],
        }
        with tempfile.TemporaryDirectory() as folder:
            self._write_incident(
                folder, "verified_main_push_owner_review", analysis,
                repair={
                    "pushed_to_main": False,
                    "force_pushed": False,
                    "changed_files": [],
                },
            )
            with patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                result = kxko._v2_nvidia_safe_recovery_diagnosis(
                    "task-1", "repeated_identical_tool_failure"
                )
        self.assertIsNone(result)

    def test_host_preflight_shell_denial_gets_restricted_alternative_only(self):
        analysis = {
            "confidence": "high",
            "requires_owner_approval": True,
            "code_change_required": False,
            "root_cause": (
                "Repeated file reads through run_shell were blocked by a Host preflight "
                "authorization restriction."
            ),
            "evidence": "Tool output returned error_type host_preflight for run_shell.",
            "safe_repair_plan": [
                "Do not repeat the denied shell operation.",
                "Continue with already-authorised Roblox Studio tools.",
                "Use the normal exact-action owner approval workflow for any external file listing or read.",
            ],
            "verification_plan": "Verify progress through native Roblox Studio tool results.",
        }
        with tempfile.TemporaryDirectory() as folder:
            self._write_incident(folder, "diagnosed_owner_review_required", analysis)
            with patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                result = kxko._v2_nvidia_safe_recovery_diagnosis(
                    "task-1", "repeated_identical_tool_failure"
                )
        self.assertIsNotNone(result)
        recovery = result["verified_recovery"]
        self.assertEqual(recovery["mode"], "restricted_alternative")
        self.assertTrue(recovery["owner_approval_required"])
        self.assertEqual(recovery["blocked_operations"], ["run_shell"])

    def test_does_not_release_unrelated_owner_review_diagnosis(self):
        analysis = {
            "confidence": "high",
            "requires_owner_approval": True,
            "code_change_required": False,
            "root_cause": "The suggested plugin replacement requires owner approval.",
            "evidence": "No host preflight or run_shell denial was recorded.",
            "safe_repair_plan": ["Wait for explicit owner approval."],
            "verification_plan": "Verify only after the owner-approved change.",
        }
        with tempfile.TemporaryDirectory() as folder:
            self._write_incident(folder, "diagnosed_owner_review_required", analysis)
            with patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                result = kxko._v2_nvidia_safe_recovery_diagnosis(
                    "task-1", "repeated_identical_tool_failure"
                )
        self.assertIsNone(result)

    def test_reports_why_an_incident_is_still_held(self):
        with tempfile.TemporaryDirectory() as folder:
            self._write_incident(folder, "diagnosed_owner_review_required", {
                "confidence": "medium",
                "requires_owner_approval": True,
                "code_change_required": True,
                "root_cause": "The suggested repair needs an owner decision.",
                "safe_repair_plan": ["Review the proposed action."],
                "verification_plan": ["Confirm the owner-approved result."],
            })
            with patch.dict("os.environ", {"LOCALAPPDATA": folder}):
                details = kxko._v2_nvidia_recovery_hold_details(
                    "task-1", "repeated_identical_tool_failure"
                )
        self.assertIn("supervisor_status=diagnosed_owner_review_required", details)
        self.assertIn("requires_owner_approval=True", details)
        self.assertIn("suggested repair needs an owner decision", details)


if __name__ == "__main__":
    unittest.main()
