import unittest

import kxko


class PriorityOwnerTaskDetectionTests(unittest.TestCase):
    def make_message(self, body):
        return [("message-id", "conversation-id", "message", body)]

    def test_priority_continue_instruction_is_work_and_replacement(self):
        message = self.make_message(
            "PRIORITY: continue the existing Roblox Studio repair now. "
            "Do not work on V2. Do not create another project or plan."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_priority_fix_instruction_is_work_and_replacement(self):
        message = self.make_message(
            "PRIORITY: Fix the duplicate Rail Builder toolbar button in the installed plugin."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_context_update_does_not_replace_goal(self):
        message = self.make_message(
            "For context, Roblox Studio is currently open."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertFalse(kxko.owner_task_replaces_active_work(message))

    def test_roblox_owner_task_suppresses_v2_project_consolidation(self):
        message = self.make_message(
            "I want you to fix the Roblox Studio plugin integration."
        )
        active_v2_goal = [(17, "Build the V2 website", "active")]
        self.assertFalse(
            kxko.should_consolidate_website_projects(message, active_v2_goal)
        )

    def test_existing_roblox_goal_suppresses_v2_project_consolidation(self):
        active_roblox_goal = [
            (18, "Resume the Roblox Studio integration and plugin task", "active")
        ]
        self.assertFalse(
            kxko.should_consolidate_website_projects([], active_roblox_goal)
        )

    def test_v2_consolidation_remains_available_without_roblox_work(self):
        active_v2_goal = [(17, "Build the V2 website", "active")]
        self.assertTrue(
            kxko.should_consolidate_website_projects([], active_v2_goal)
        )


if __name__ == "__main__":
    unittest.main()
