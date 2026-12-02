import unittest

import kxko


class OwnerTaskPriorityTests(unittest.TestCase):
    def setUp(self):
        self.messages = [(
            "message-id",
            "conversation-id",
            "message",
            (
                "Stop the Blender train project. It is no longer my active task. "
                "Research how to make a good Roblox game, then start building one "
                "in Roblox Studio. Make this the highest-priority active goal and "
                "do not resume the old Blender project."
            ),
        )]

    def test_blender_launch_is_blocked_during_active_roblox_task(self):
        decision = {}
        result = kxko.apply_owner_task_action_fallback(
            {"type": "open_application", "name": "Blender", "reason": "old train project"},
            decision,
            True,
            self.messages,
            [],
        )
        self.assertEqual(result["type"], "create_project_plan")
        self.assertIn("Roblox", result["name"])

    def test_blender_launch_yields_to_existing_roblox_project(self):
        decision = {}
        result = kxko.apply_owner_task_action_fallback(
            {"type": "open_application", "name": "Blender", "reason": "old train project"},
            decision,
            True,
            self.messages,
            [{"name": "Roblox game development", "status": "active"}],
        )
        self.assertEqual(result, {"type": "observe_desktop"})

    def test_unrelated_task_does_not_trigger_roblox_guard(self):
        action = {"type": "open_application", "name": "Blender"}
        result = kxko.apply_owner_task_action_fallback(
            action, {}, False, self.messages, []
        )
        self.assertEqual(result, action)


if __name__ == "__main__":
    unittest.main()
