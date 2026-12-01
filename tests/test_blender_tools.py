import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import blender_tools


def scene():
    return {
        "name": "Test scene",
        "objects": [{"name": "Sphere", "type": "uv_sphere"}],
    }


class BlenderSceneValidationTests(unittest.TestCase):
    def test_accepts_valid_scene_and_applies_defaults(self):
        result = blender_tools.validate_scene(scene())
        self.assertEqual(result["name"], "Test scene")
        self.assertEqual(result["objects"][0]["type"], "uv_sphere")
        self.assertEqual(result["render"]["resolution_x"], 900)
        self.assertEqual(len(result["lights"]), 1)

    def test_rejects_unknown_scene_fields_and_script_injection_fields(self):
        invalid = scene()
        invalid["python"] = "import os"
        with self.assertRaises(ValueError):
            blender_tools.validate_scene(invalid)

    def test_rejects_unsupported_primitives(self):
        invalid = scene()
        invalid["objects"][0]["type"] = "monkey_script"
        with self.assertRaises(ValueError):
            blender_tools.validate_scene(invalid)

    def test_rejects_excessive_object_count(self):
        invalid = {"name": "Too many", "objects": [{"type": "cube"}] * (blender_tools.MAX_OBJECTS + 1)}
        with self.assertRaises(ValueError):
            blender_tools.validate_scene(invalid)

    def test_rejects_nan_infinite_and_out_of_range_values(self):
        for value in (float("nan"), float("inf"), 1000):
            invalid = scene()
            invalid["objects"][0]["location"] = [value, 0, 0]
            with self.subTest(value=value), self.assertRaises(ValueError):
                blender_tools.validate_scene(invalid)

    def test_rejects_paths_and_external_asset_fields(self):
        invalid = scene()
        invalid["objects"][0]["filepath"] = "C:/outside/file.blend"
        with self.assertRaises(ValueError):
            blender_tools.validate_scene(invalid)


class BlenderExecutionTests(unittest.TestCase):
    def _fake_run(self, command, **kwargs):
        scene_path = Path(command[command.index("--") + 1])
        blend_path = Path(command[command.index("--") + 2])
        render_path = Path(command[command.index("--") + 3])
        result_path = Path(command[command.index("--") + 4])
        self.assertEqual(json.loads(scene_path.read_text(encoding="utf-8"))["name"], "Test scene")
        blend_path.write_bytes(b"blend")
        render_path.write_bytes(b"png")
        result_path.write_text(json.dumps({"details": "Rendered test."}), encoding="utf-8")
        return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    def test_runs_fixed_runner_without_shell_and_keeps_outputs_in_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executable = root / "blender.exe"
            executable.write_bytes(b"fake")
            workspace = root / "workspace"
            with patch.object(blender_tools.subprocess, "run", side_effect=self._fake_run) as run:
                result = blender_tools.create_scene(scene(), workspace, blender_executable=executable, timeout_seconds=20)
            self.assertEqual(result["status"], "created")
            self.assertTrue((workspace / result["blend_file"]).is_file())
            self.assertTrue((workspace / result["render_file"]).is_file())
            kwargs = run.call_args.kwargs
            self.assertFalse(kwargs["shell"])
            self.assertEqual(kwargs["timeout"], 20)
            self.assertIn("--factory-startup", run.call_args.args[0])

    def test_timeout_is_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            executable = root / "blender.exe"
            executable.write_bytes(b"fake")
            with patch.object(blender_tools.subprocess, "run", side_effect=__import__("subprocess").TimeoutExpired("blender", 5)):
                with self.assertRaises(TimeoutError):
                    blender_tools.create_scene(scene(), root / "workspace", blender_executable=executable, timeout_seconds=5)

    def test_missing_blender_is_reported_before_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(blender_tools.subprocess, "run") as run:
                with self.assertRaises(FileNotFoundError):
                    blender_tools.create_scene(scene(), Path(temp) / "workspace", blender_executable=Path(temp) / "missing.exe")
                run.assert_not_called()

    def test_output_root_symlink_cannot_escape_workspace(self):
        with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryDirectory() as outside:
            root = Path(temp)
            executable = root / "blender.exe"
            executable.write_bytes(b"fake")
            workspace = root / "workspace"
            workspace.mkdir()
            try:
                (workspace / "blender").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Directory symlink creation unavailable")
            with patch.object(blender_tools.subprocess, "run") as run:
                with self.assertRaises(ValueError):
                    blender_tools.create_scene(scene(), workspace, blender_executable=executable)
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
