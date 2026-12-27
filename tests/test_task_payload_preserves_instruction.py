import json
import unittest

from kxko_domains.context import (
    _v2_build_task_payload,
    _v2_resume_needs_task_refresh,
    compact_gateway_user_context,
)


class TaskInstructionPreservationTests(unittest.TestCase):
    def test_gateway_context_keeps_complete_long_instruction(self):
        instruction = (
            "Build the Vectron body from a continuous mesh.\\n"
            + "Use explicit cross-sections, vertices and faces.\\n" * 140
            + "### 3. Model the running gear and exterior: bogies, wheelsets, "
              "suspension, brake equipment, cab details and roof equipment."
        )
        compact = compact_gateway_user_context({
            "instruction": instruction,
            "preferred_blender_file": "Vectron.blend",
        })
        self.assertEqual(compact["instruction"], instruction)
        self.assertTrue(compact["instruction"].endswith("roof equipment."))

    def test_resume_detects_a_previously_truncated_saved_task_brief(self):
        instruction = (
            "Build the Vectron from a coherent mesh.\\n"
            + "Use vertices and faces for each structural section.\\n" * 140
            + "Final section: complete bogies, roof equipment and cab glazing."
        )
        goal = "Create a recognizable NS Vectron in Blender."
        stale_messages = [{
            "role": "user",
            "content": json.dumps({
                "owner_instruction": instruction[:1400],
                "current_goal": goal,
            }),
        }]
        fresh_messages = [{
            "role": "user",
            "content": __import__("json").dumps({
                "owner_instruction": instruction,
                "current_goal": goal,
            }),
        }]
        current_payload = {
            "owner_instruction": instruction,
            "current_goal": goal,
        }
        self.assertTrue(_v2_resume_needs_task_refresh(stale_messages, current_payload))
        self.assertFalse(_v2_resume_needs_task_refresh(fresh_messages, current_payload))

    def test_resume_refreshes_when_nested_context_instruction_was_lost(self):
        instruction = "Build the NS Vectron in Blender using the original geometry brief."
        stale_messages = [{
            "role": "user",
            "content": json.dumps({
                "owner_instruction": instruction,
                "current_goal": "Create a recognizable NS Vectron in Blender.",
                "task_brief": instruction,
                "current_context": {"instruction": ""},
            }),
        }]
        current_payload = {
            "owner_instruction": instruction,
            "task_brief": instruction,
            "current_goal": "Create a recognizable NS Vectron in Blender.",
            "current_context": {"instruction": instruction},
        }
        self.assertTrue(_v2_resume_needs_task_refresh(stale_messages, current_payload))

    def test_payload_repeats_authoritative_brief_in_task_brief_field(self):
        instruction = "Build the Siemens Vectron in NS colours with a continuous mesh."
        payload = _v2_build_task_payload(
            context={},
            owner_task_messages=[],
            task_instruction=instruction,
            goal_text="Create a recognizable NS Vectron in Blender.",
        )
        self.assertEqual(payload["task_brief"], instruction)
        self.assertEqual(payload["owner_instruction"], instruction)

    def test_owner_message_history_is_not_clipped_to_ten_thousand_characters(self):
        owner_text = "Complete original owner specification. " * 400
        payload = _v2_build_task_payload(
            context={},
            owner_task_messages=[("message-1", "conversation-1", "message", owner_text)],
            task_instruction="Continue the Vectron task.",
            goal_text="Create a recognizable NS Vectron in Blender.",
        )
        self.assertEqual(payload["owner_messages"][0]["text"], owner_text)

    def test_initial_task_payload_keeps_complete_instruction_in_both_fields(self):
        instruction = (
            "Model a Siemens Vectron electric locomotive in NS colours.\\n"
            + "Create real mesh topology and verify the geometry.\\n" * 180
            + "### 3. Model the running gear and exterior: bogies, wheelsets, "
              "suspension, brake equipment, cab details and roof equipment."
        )
        payload = _v2_build_task_payload(
            context={"instruction": instruction, "preferred_blender_file": "Vectron.blend"},
            owner_task_messages=[],
            task_instruction=instruction,
            goal_text="Create a recognizable NS Vectron in Blender.",
        )
        self.assertEqual(payload["owner_instruction"], instruction)
        self.assertEqual(payload["current_context"]["instruction"], instruction)
        self.assertTrue(payload["owner_instruction"].endswith("roof equipment."))


if __name__ == "__main__":
    unittest.main()
