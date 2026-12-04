import base64
import unittest
from unittest.mock import patch

import roblox_visual_loop


class RobloxVisualLoopTests(unittest.TestCase):
    def test_discovers_only_models_advertising_vision(self):
        def fake_request(url, payload=None, timeout=8):
            if url.endswith("/api/tags"):
                return {"models": [{"name": "qwen2.5vl:3b"}, {"name": "qwen3:1.7b"}]}
            if payload["model"] == "qwen2.5vl:3b":
                return {"capabilities": ["completion", "vision"]}
            return {"capabilities": ["completion"]}
        with patch.object(roblox_visual_loop, "_request_json", side_effect=fake_request):
            self.assertEqual(
                roblox_visual_loop.discover_vision_models(),
                ["qwen2.5vl:3b"],
            )

    def test_screenshot_is_sent_as_image_to_confirmed_vision_model(self):
        report = {
            "summary": "A station platform is visible.",
            "visible_elements": ["platform", "track"],
            "quality_issues": ["platform edge is uneven"],
            "improvements": ["align platform edge"],
            "confidence": "high",
        }
        def fake_request(url, payload=None, timeout=8):
            if url.endswith("/api/chat"):
                self.assertEqual(payload["model"], "qwen2.5vl:3b")
                encoded = payload["messages"][0]["images"][0]
                self.assertEqual(base64.b64decode(encoded), b"fake-png")
                return {"message": {"content": __import__("json").dumps(report)}}
            raise AssertionError("Unexpected endpoint")
        with patch.object(roblox_visual_loop, "discover_vision_models", return_value=["qwen2.5vl:3b"]), \
             patch.object(roblox_visual_loop, "capture_roblox_studio", return_value=(b"fake-png", (640, 480), "Roblox Studio")), \
             patch.object(roblox_visual_loop, "_request_json", side_effect=fake_request):
            result = roblox_visual_loop.inspect_roblox_studio()
        self.assertEqual(result["status"], "analysed")
        self.assertEqual(result["model"], "qwen2.5vl:3b")
        self.assertEqual(result["report"]["improvements"], ["align platform edge"])


if __name__ == "__main__":
    unittest.main()
