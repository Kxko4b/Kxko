import unittest

from kxko_domains.context import (
    _v2_build_task_payload,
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
