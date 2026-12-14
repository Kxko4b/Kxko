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

    def test_discovers_known_vision_models_when_tags_returns_502(self):
        def fake_request(url, payload=None, timeout=8):
            if url.endswith("/api/tags"):
                raise RuntimeError("HTTP Error 502: Bad Gateway")
            if url.endswith("/api/show"):
                if payload["model"] == "qwen2.5vl:3b":
                    return {"capabilities": ["completion", "vision"]}
                if payload["model"] == "minicpm-v4.6:latest":
                    return {"capabilities": ["completion", "vision"]}
            raise AssertionError("Unexpected endpoint: " + url)

        with patch.object(roblox_visual_loop, "_request_json", side_effect=fake_request):
            self.assertEqual(
                roblox_visual_loop.discover_vision_models(),
                ["qwen2.5vl:3b", "minicpm-v4.6:latest"],
            )

    def test_discovery_bounds_candidate_probes(self):
        calls = []

        def fake_request(url, payload=None, timeout=8):
            calls.append((url, timeout))
            if url.endswith("/api/tags"):
                return {"models": [
                    {"name": "qwen2.5vl:3b", "size": 100},
                    {"name": "minicpm-v4.6:latest", "size": 90},
                    {"name": "llava:latest", "size": 80},
                    {"name": "moondream:latest", "size": 70},
                    {"name": "granite-vision:latest", "size": 60},
                    {"name": "bakllava:latest", "size": 50},
                    {"name": "extra-vl:latest", "size": 40},
                    {"name": "other-vision:latest", "size": 30},
                    {"name": "last-vision:latest", "size": 20},
                ]}
            return {"capabilities": ["completion"]}

        with patch.object(roblox_visual_loop, "_request_json", side_effect=fake_request):
            self.assertEqual(roblox_visual_loop.discover_vision_models(), [])
        show_calls = [call for call in calls if call[0].endswith("/api/show")]
        self.assertLessEqual(len(show_calls), 8)
        self.assertTrue(all(timeout <= 2.0 for _, timeout in show_calls))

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
