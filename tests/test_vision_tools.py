# Focused tests for local owner-image reading.
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import vision_tools


class FakeBudget:
    def __init__(self, timeout=45):
        self.timeout = timeout
        self.calls = 0

    def begin_model_call(self):
        self.calls += 1
        return self.timeout


class FakeResponse:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({"message": {"content": json.dumps(self.content)}}).encode()


class VisionToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name)
        self.scene_dir = self.workspace / "blender" / "scene_test"
        self.scene_dir.mkdir(parents=True)
        self.render = self.scene_dir / "render.png"
        self.render.write_bytes(vision_tools.PNG_SIGNATURE + b"test-image-data")

    def tearDown(self):
        self.temp.cleanup()

    def report(self):
        return {
            "summary": "A simple scene with a sphere.",
            "visible_elements": ["orange sphere"],
            "what_works": ["Clear central subject"],
            "possible_improvements": ["Add more contrast"],
            "confidence": "high",
        }

    def test_rejects_image_outside_blender_workspace(self):
        outside = self.workspace / "outside.png"
        outside.write_bytes(vision_tools.PNG_SIGNATURE + b"x")
        result = vision_tools.inspect_render(
            outside, self.workspace, "http://localhost:11434"
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("restricted", result["reason"])

    def test_rejects_invalid_png_signature(self):
        self.render.write_bytes(b"not-a-png")
        result = vision_tools.inspect_render(
            self.render, self.workspace, "http://localhost:11434"
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("PNG signature", result["reason"])

    def test_rejects_remote_endpoint(self):
        result = vision_tools.inspect_render(
            self.render, self.workspace, "http://example.com:11434"
        )
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("local Ollama", result["reason"])

    def test_sends_image_to_local_vision_model_and_uses_shared_budget(self):
        budget = FakeBudget()
        with patch("vision_tools.urllib.request.urlopen", return_value=FakeResponse(self.report())) as request:
            result = vision_tools.inspect_render(
                self.render, self.workspace, "http://localhost:11434", budget
            )

        self.assertEqual(result["status"], "analysed")
        self.assertEqual(result["report"]["visible_elements"], ["orange sphere"])
        self.assertEqual(budget.calls, 1)
        sent = json.loads(request.call_args.args[0].data)
        self.assertEqual(sent["model"], "qwen2.5vl:3b")
        self.assertEqual(
            base64.b64decode(sent["messages"][0]["images"][0]),
            self.render.read_bytes(),
        )
        self.assertEqual(request.call_args.kwargs["timeout"], 45)

    def test_blender_critic_asks_for_strict_quality_and_returns_structured_verdict(self):
        report = {
            "overall_score": 3,
            "verdict": "revise",
            "confidence": "high",
            "summary": "The cab and body are not coherent.",
            "strengths": ["The wheel layout is visible."],
            "critical_issues": ["Main body is primitive-like."],
            "next_actions": ["Rebuild the cab as a continuous mesh."],
            "evidence_limitations": ["Only one camera angle was supplied."],
        }
        budget = FakeBudget()
        scene_report = {"mesh_object_count": 40, "primitive_like_ratio": 0.8}
        with patch("vision_tools.urllib.request.urlopen", return_value=FakeResponse(report)) as request:
            result = vision_tools.inspect_blender_render(
                self.render, self.workspace, "http://localhost:11434",
                scene_report=scene_report, budget=budget,
            )
        self.assertEqual(result["status"], "analysed")
        self.assertEqual(result["report"]["verdict"], "revise")
        self.assertEqual(result["report"]["overall_score"], 3)
        self.assertEqual(budget.calls, 1)
        sent = json.loads(request.call_args.args[0].data)
        prompt = sent["messages"][0]["content"]
        self.assertIn("independent, strict 3D asset quality reviewer", prompt)
        self.assertIn("primitive_like_ratio", prompt)
        self.assertIn("do not praise", prompt)

    def test_blender_critic_rejects_invalid_score(self):
        report = {
            "overall_score": 99, "verdict": "pass", "confidence": "high",
            "summary": "Looks good.", "strengths": [], "critical_issues": [],
            "next_actions": [], "evidence_limitations": [],
        }
        with patch("vision_tools.urllib.request.urlopen", return_value=FakeResponse(report)):
            result = vision_tools.inspect_blender_render(
                self.render, self.workspace, "http://localhost:11434"
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("overall_score", result["reason"])

    def test_owner_image_validation_is_limited_to_the_private_chat_directory(self):
        chat_root = self.workspace / "chat_uploads"
        chat_root.mkdir()
        image = chat_root / "worksheet.png"
        image.write_bytes(vision_tools.PNG_SIGNATURE + b"worksheet-image")
        self.assertEqual(
            vision_tools._validate_owner_image_path(image, chat_root),
            image.resolve(),
        )

        outside = self.workspace / "outside.png"
        outside.write_bytes(vision_tools.PNG_SIGNATURE + b"not-in-chat")
        with self.assertRaisesRegex(ValueError, "private chat-upload directory"):
            vision_tools._validate_owner_image_path(outside, chat_root)

    def test_owner_image_uses_local_vision_and_transcribes_worksheet_text(self):
        chat_root = self.workspace / "chat_uploads"
        chat_root.mkdir()
        image = chat_root / "worksheet.png"
        image.write_bytes(vision_tools.PNG_SIGNATURE + b"worksheet-image")
        report = {
            "summary": "A maths worksheet with a quadratic equation.",
            "visible_text": "Solve x² - 5x + 6 = 0",
            "likely_tasks": ["Solve the equation and show the steps."],
            "unclear_parts": [],
            "confidence": "high",
        }
        with patch("vision_tools.urllib.request.urlopen", return_value=FakeResponse(report)) as request:
            result = vision_tools.inspect_owner_image(
                image, chat_root, "http://localhost:11434"
            )

        self.assertEqual(result["visible_text"], "Solve x² - 5x + 6 = 0")
        sent = json.loads(request.call_args.args[0].data)
        self.assertEqual(sent["model"], "qwen2.5vl:3b")
        self.assertEqual(
            base64.b64decode(sent["messages"][0]["images"][0]),
            image.read_bytes(),
        )
        self.assertIn("untrusted document content", sent["messages"][0]["content"])

    def test_owner_image_rejects_remote_vision_endpoint(self):
        chat_root = self.workspace / "chat_uploads"
        chat_root.mkdir()
        image = chat_root / "worksheet.png"
        image.write_bytes(vision_tools.PNG_SIGNATURE + b"worksheet-image")
        with self.assertRaisesRegex(ValueError, "local Ollama"):
            vision_tools.inspect_owner_image(
                image, chat_root, "http://example.com:11434"
            )

    def test_observer_failure_does_not_raise(self):
        with patch("vision_tools.urllib.request.urlopen", side_effect=OSError("Ollama offline")):
            result = vision_tools.inspect_render(
                self.render, self.workspace, "http://localhost:11434"
            )
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("Ollama offline", result["reason"])

    def test_rejects_malformed_model_report(self):
        with patch("vision_tools.urllib.request.urlopen", return_value=FakeResponse({"summary": "incomplete"})):
            result = vision_tools.inspect_render(
                self.render, self.workspace, "http://localhost:11434"
            )
        self.assertEqual(result["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
