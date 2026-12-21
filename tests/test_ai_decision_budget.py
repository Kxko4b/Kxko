import json
import unittest
from unittest.mock import patch

import kxko


class AIDecisionBudgetTests(unittest.TestCase):
    def setUp(self):
        self.config = dict(kxko.DEFAULT_CONFIG)
        self.config["ai_fallback"] = {
            **kxko.DEFAULT_CONFIG["ai_fallback"],
        }
        self.config["execution_limits"] = {
            **kxko.DEFAULT_EXECUTION_LIMITS,
        }
        self.provider = kxko.AIProvider(self.config)

    @patch.object(kxko.AIProvider, "_request_ollama_json_with_deadline")
    def test_structured_local_decision_uses_one_bounded_inference(self, request_json):
        request_json.return_value = {
            "message": {
                "content": json.dumps({
                    "goal": "Inspect the live Studio connection",
                    "summary": "Check the current bridge status.",
                    "action": {
                        "type": "roblox_studio",
                        "operation": "status",
                        "arguments": "{}",
                    },
                })
            }
        }

        result = self.provider._call_ollama(
            "system prompt",
            {"instruction": "Inspect Roblox Studio"},
            None,
            ("goal", "summary", "action"),
            model="qwen3:1.7b",
        )

        self.assertEqual(result["action"]["operation"], "status")
        self.assertEqual(request_json.call_count, 1)
        payload = request_json.call_args.args[1]
        timeout = request_json.call_args.args[3]
        self.assertEqual(payload["options"]["num_predict"], 1024)
        self.assertEqual(payload["options"]["num_ctx"], 8192)
        self.assertFalse(payload["think"])
        self.assertGreater(timeout, 0)
        self.assertLessEqual(
            timeout,
            self.config["ai_fallback"]["local_timeout_seconds"],
        )


if __name__ == "__main__":
    unittest.main()
