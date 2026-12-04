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


if __name__ == "__main__":
    unittest.main()
