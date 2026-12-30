import os
import unittest
from unittest.mock import MagicMock, patch

import kxko
from kxko_domains.actions import action_result_failed


class RejectedActionTests(unittest.TestCase):
    def test_rejected_goal_completion_is_a_failure(self):
        self.assertTrue(action_result_failed(
            "Goal completion rejected: this is a persistent owner commitment."
        ))

    def test_git_branch_validation_error_is_a_failure(self):
        self.assertTrue(action_result_failed(
            "git_branch requires a non-empty 'name' when not listing."
        ))

    def test_successful_completion_is_not_a_failure(self):
        self.assertFalse(action_result_failed("Goal completed."))


class HeldTaskIsNotWorkTests(unittest.TestCase):
    def test_provider_cooldown_marks_dispatch_as_parked(self):
        journal = MagicMock()
        journal.get.return_value = {"status": "paused", "checkpoint": {}}
        kxko._V2_DISPATCH_PARKED.clear()
        with patch.dict(os.environ, {"KXKO_AGENT_SECRET": "test"}), \
                patch.object(kxko, "get_goals", return_value=[]), \
                patch.object(kxko, "get_persistent_owner_commitments", return_value=[]), \
                patch.object(kxko, "continuous_agent_enabled", return_value=True), \
                patch.object(kxko, "_v2_provider_retry_remaining", return_value=30):
            kxko.run_kxko_v2_session({}, [], None, None, journal, "task-1")
        self.assertTrue(kxko._V2_DISPATCH_PARKED.is_set())


if __name__ == "__main__":
    unittest.main()
