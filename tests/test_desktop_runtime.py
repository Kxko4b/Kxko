import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import desktop_runtime


class DesktopRuntimeTests(unittest.TestCase):
    def test_model_plan_and_step_events_are_persisted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(desktop_runtime, "STATE_DIR", root), patch.object(
                desktop_runtime, "EVENT_FILE", root / "events.jsonl"
            ), patch.object(desktop_runtime, "STATE_FILE", root / "runtime.json"):
                desktop_runtime.publish_runtime_event("model", {
                    "provider": "ollama", "model": "qwen3:4b", "stage": "owner_task", "outcome": "started"
                })
                desktop_runtime.publish_runtime_event("plan", {"summary": "Inspect the Blender scene, then adjust the object layout."})
                desktop_runtime.publish_runtime_event("step", {
                    "summary": "Inspect Blender file — Completed",
                    "action": "inspect_blender_file",
                    "target": "workspace/train.blend",
                    "outcome": "succeeded",
                })
                state = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
                events = [json.loads(line) for line in (root / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(state["model"], "qwen3:4b")
            self.assertEqual(state["provider"], "ollama")
            self.assertIn("Inspect the Blender scene", state["plan"])
            self.assertEqual(state["last_action"], "inspect_blender_file")
            self.assertEqual([event["kind"] for event in events], ["model", "plan", "step"])

    def test_runtime_events_redact_secrets_and_bound_text(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(desktop_runtime, "STATE_DIR", root), patch.object(
                desktop_runtime, "EVENT_FILE", root / "events.jsonl"
            ), patch.object(desktop_runtime, "STATE_FILE", root / "runtime.json"):
                desktop_runtime.publish_runtime_event("step", {
                    "summary": "Authorization Bearer abcdefghijklmnop secret",
                    "detail": "x" * 3000,
                })
                raw = (root / "events.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("abcdefghijklmnop", raw)
            event = json.loads(raw.splitlines()[0])
            self.assertLessEqual(len(event["detail"]), 900)


if __name__ == "__main__":
    unittest.main()
