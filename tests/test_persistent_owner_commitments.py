import unittest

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


if __name__ == "__main__":
    unittest.main()
