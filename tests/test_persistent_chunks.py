import json
import unittest

from kxko_domains.completion import has_work_evidence
from kxko_domains.persistence import changed_model, current_chunk, next_chunk_message


def tool(name, success=True):
    return {"role": "tool", "name": name, "content": json.dumps({"success": success})}


class PersistentChunkTests(unittest.TestCase):
    def test_earlier_chunk_is_not_evidence_for_the_next(self):
        messages = [tool("blender_edit"), next_chunk_message("train.blend")]
        self.assertFalse(has_work_evidence(current_chunk(messages)))

    def test_inspecting_is_not_a_model_change(self):
        self.assertFalse(changed_model([tool("inspect_blender_file")]))

    def test_failed_edit_is_not_a_model_change(self):
        self.assertFalse(changed_model([tool("blender_edit", success=False)]))

    def test_successful_edit_in_this_chunk_counts(self):
        messages = [next_chunk_message(), tool("blender_edit")]
        self.assertTrue(changed_model(current_chunk(messages)))


if __name__ == "__main__":
    unittest.main()
