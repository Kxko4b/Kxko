import unittest

from kxko_recovery_supervisor import (
    MAX_INCIDENTS_PER_CYCLE,
    diagnosis_is_safe_to_resume,
    repair_gate,
)


class PreventiveRepairPolicyTests(unittest.TestCase):
    def test_supervisor_limits_each_poll_to_one_new_incident(self):
        self.assertEqual(MAX_INCIDENTS_PER_CYCLE, 1)

    def test_no_progress_loop_is_not_marked_as_handoff_only(self):
        analysis = {
            "confidence": "high",
            "confidence_score": 95,
            "requires_owner_approval": False,
            "code_change_required": False,
            "safe_repair_plan": ["Choose a concrete action"],
            "verification_plan": ["Verify task advances"],
        }
        item = {"reason": "read_only_no_progress_loop"}
        self.assertFalse(diagnosis_is_safe_to_resume(analysis, item))
        self.assertEqual(
            repair_gate(analysis, False, item),
            (True, "strict_high_confidence_no_approval_gate"),
        )

    def test_repeated_identical_tool_failure_is_preventively_repaired(self):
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
            (True, "strict_high_confidence_no_approval_gate"),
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
            "code_change_required": False,
        }
        item = {"reason": "read_only_no_progress_loop"}
        self.assertEqual(
            repair_gate(analysis, True, item),
            (False, "dashboard_approval_active_but_confidence_score_below_25_or_missing"),
        )


if __name__ == "__main__":
    unittest.main()
