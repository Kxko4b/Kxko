import unittest

import kxko


class PriorityOwnerTaskDetectionTests(unittest.TestCase):
    def make_message(self, body):
        return [("message-id", "conversation-id", "message", body)]

    def test_abandon_current_task_is_recognised(self):
        self.assertEqual(
            kxko.parse_owner_abandonment("Abandon the current task"),
            {"scope": "task", "target": ""},
        )

    def test_abandon_named_project_is_recognised(self):
        self.assertEqual(
            kxko.parse_owner_abandonment("Please abandon the Railway Signalling project"),
            {"scope": "project", "target": "railway signalling"},
        )

    def test_stop_working_on_named_task_is_recognised(self):
        self.assertEqual(
            kxko.parse_owner_abandonment("Stop working on the timetable editor task"),
            {"scope": "task", "target": "timetable editor"},
        )

    def test_negated_abandonment_is_not_executed(self):
        self.assertIsNone(
            kxko.parse_owner_abandonment("Do not abandon the current project")
        )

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
