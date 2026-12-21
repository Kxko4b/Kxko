import unittest
from unittest.mock import patch

import kxko


class PersistentOwnerCommitmentDetectionTests(unittest.TestCase):
    def test_detects_until_owner_says_stop(self):
        self.assertTrue(kxko.owner_instruction_requests_persistent_work(
            "Keep working on the Roblox plugin until I tell you to stop."
        ))

    def test_detects_until_owner_says_not_to_anymore(self):
        self.assertTrue(kxko.owner_instruction_requests_persistent_work(
            "Work on this task until I tell you not to anymore."
        ))

    def test_detects_until_told_otherwise(self):
        self.assertTrue(kxko.owner_instruction_requests_persistent_work(
            "Continue developing this until I tell you otherwise."
        ))

    def test_ordinary_task_is_not_sticky(self):
        self.assertFalse(kxko.owner_instruction_requests_persistent_work(
            "Fix the Roblox plugin toolbar button."
        ))

    def test_explicit_stop_is_recognised(self):
        self.assertTrue(kxko.owner_explicitly_stops_persistent_work(
            "Stop working on this task."
        ))

    def test_context_update_does_not_stop_commitment(self):
        self.assertFalse(kxko.owner_explicitly_stops_persistent_work(
            "For context, Roblox Studio is currently open."
        ))

    def test_natural_language_cancellation_is_recognised(self):
        self.assertTrue(kxko.owner_explicitly_stops_persistent_work(
            "I don't want you to keep working on this anymore."
        ))

    def test_named_project_cancellation_is_recognised(self):
        self.assertTrue(kxko.owner_explicitly_stops_persistent_work(
            "Stop working on the Roblox plugin project."
        ))

 
    def test_explicit_correction_is_a_persistent_task_replacement(self):
        message = "Nono. you should model the BR648 in blender"
        self.assertTrue(kxko.desktop_message_is_explicit_task_correction(message))
        self.assertTrue(kxko.owner_task_replaces_active_work([
            ("m3", "c1", "desktop_task", message),
        ]))

    def test_sticky_commitment_lookup_never_falls_back_to_unrelated_active_goal(self):
        commitments = [
            {"goal_id": 11, "instruction": "Keep working on the Roblox task."},
        ]
        self.assertIsNone(kxko.persistent_commitment_for_active_goal(
            commitments, (12, "Model the BR648 in Blender", "active")
        ))
        self.assertEqual(
            kxko.persistent_commitment_for_active_goal(
                commitments, (11, "Keep working on the Roblox task.", "active")
            ),
            commitments[0],
        )

    def test_stop_control_is_actionable_while_a_commitment_exists(self):
        message = [("m1", "c1", "message", "Stop working on this task.")]
        with patch.object(
            kxko, "get_persistent_owner_commitments",
            return_value=[{"goal_id": 1, "instruction": "Keep working on the project."}],
        ):
            self.assertTrue(kxko.owner_message_requires_action(message))
            self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_stop_and_replacement_instruction_is_a_new_owner_task(self):
        message = [(
            "m2", "c1", "message",
            "Stop working on this task and start building the dashboard instead.",
        )]
        self.assertTrue(kxko.owner_task_replaces_active_work(message))


if __name__ == "__main__":
    unittest.main()
