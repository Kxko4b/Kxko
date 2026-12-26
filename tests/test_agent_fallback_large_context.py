import json
import unittest

from kxko_runtime.agent_gateway.compaction import CompactionMixin


class FallbackContextTests(unittest.TestCase):
    def test_large_tool_arguments_do_not_block_hosted_fallback(self):
        messages = [
            {"role": "system", "content": "Agent instructions"},
            {"role": "user", "content": "Model a train in Blender"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {
                    "name": "blender_edit", "arguments": "x" * 80000
                }}
            ]},
            {"role": "tool", "tool_call_id": "call_1", "name": "blender_edit",
             "content": "Mesh edit failed: invalid operation"},
        ]
        tools = [
            {"type": "function", "function": {
                "name": "blender_edit", "description": "Edit mesh",
                "parameters": {"type": "object", "required": ["path", "operations"],
                               "properties": {"path": {"type": "string"}}}
            }}
        ]
        result = CompactionMixin()._compact_fallback_context(messages, tools, "provider unavailable")
        self.assertLessEqual(len(result), 16000)
        data = json.loads(result)
        self.assertIn("blender_edit", result)
        self.assertIn("Model a train in Blender", result)
        self.assertIn("Mesh edit failed", result)
        self.assertEqual(data["available_tools"][0]["function"]["name"], "blender_edit")


if __name__ == "__main__":
    unittest.main()
