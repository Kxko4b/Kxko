import unittest

import kxko


class OwnerMessageUnderstandingTests(unittest.TestCase):
    def message(self, body):
        return [("id", "conversation", "message", body)]

    def test_correction_is_context_for_current_task_not_a_new_goal(self):
        message = self.message(
            "Kxko, you're talking about landing gears. "
            "The ICMm3 or Koploper from NS is a dutch train."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertFalse(kxko.owner_task_replaces_active_work(message))

    def test_desktop_state_update_reaches_planner_without_replacing_goal(self):
        message = self.message(
            "I have the Blender programm open with the model in it. "
            "i moved the cameras in such a way that you can see the model."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertFalse(kxko.owner_task_replaces_active_work(message))

    def test_explicit_new_instruction_replaces_current_goal(self):
        message = self.message(
            "Could u pause what you're doing and try to continue modeling "
            "in this file: Koploper.ICMm3_17460_autosave.blend."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_rail_builder_disappearing_report_is_routed_as_work(self):
        message = self.message(
            "I restarted Roblox Studio, but the Rail Builder plugin isn't showing anymore."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.rail_builder_plugin_visibility_issue(message))

    def test_rail_builder_missing_after_restart_handles_shorthand(self):
        message = self.message(
            "Rail Builder is gone from the Plugins toolbar after the restart."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.rail_builder_plugin_visibility_issue(message))

    def test_phone_blender_model_request_is_an_action_and_replaces_stale_work(self):
        message = self.message(
            "Model the German DMU BR648 in Blender please. In DB colors."
        )
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_phone_modeling_request_with_short_followup_is_actionable(self):
        message = self.message("Model a train in Blender")
        self.assertTrue(kxko.owner_message_requires_action(message))
        self.assertTrue(kxko.owner_task_replaces_active_work(message))

    def test_direct_question_stays_in_conversation_handler(self):
        message = self.message("Do you understand what I said?")
        self.assertFalse(kxko.owner_message_requires_action(message))
        self.assertFalse(kxko.owner_task_replaces_active_work(message))


if __name__ == "__main__":
    unittest.main()
