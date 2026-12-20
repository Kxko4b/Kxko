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

    def test_accepts_quality_and_organisation_fields(self):
        detailed = {
            "name": "Train",
            "objects": [{
                "name": "Nose",
                "type": "mesh",
                "vertices": [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                "faces": [[0, 1, 2]],
                "smooth": True,
                "bevel": 0.05,
                "bevel_segments": 6,
                "subdivision": 2,
                "parent": "Body",
                "collection": "ICMm3",
            }],
        }
        result = blender_tools.validate_scene(detailed)
        obj = result["objects"][0]
        self.assertTrue(obj["smooth"])
        self.assertEqual(obj["bevel"], 0.05)
        self.assertEqual(obj["bevel_segments"], 6)
        self.assertEqual(obj["subdivision"], 2)
        self.assertEqual(obj["parent"], "Body")
        self.assertEqual(obj["collection"], "ICMm3")

    def test_accepts_bezier_curves_and_extruded_text(self):
        result = blender_tools.validate_scene({
            "name": "Architectural detail",
            "objects": [
                {
                    "name": "Cable",
                    "type": "curve",
                    "points": [[0, 0, 0], [1, 2, 0], [3, 2, 1]],
                    "curve_type": "BEZIER",
                    "bevel_depth": 0.08,
                    "bevel_resolution": 5,
                    "cyclic": False,
                },
                {
                    "name": "Station Sign",
                    "type": "text",
                    "text_body": "BUSECK",
                    "extrude": 0.04,
                    "text_bevel_depth": 0.005,
                    "align_x": "CENTER",
                },
            ],
        })
        self.assertEqual(result["objects"][0]["type"], "curve")
        self.assertEqual(len(result["objects"][0]["points"]), 3)
        self.assertEqual(result["objects"][1]["text_body"], "BUSECK")
        self.assertEqual(result["objects"][1]["extrude"], 0.04)

    def test_accepts_ngons_with_more_than_eight_vertices(self):
        vertices = [[float(i), 0, 0] for i in range(12)]
        result = blender_tools.validate_scene({
            "name": "Large polygon",
            "objects": [{"type": "mesh", "vertices": vertices, "faces": [list(range(12))]}],
        })
        self.assertEqual(len(result["objects"][0]["faces"][0]), 12)

    def test_accepts_blender_text_baseline_alignment(self):
        result = blender_tools.validate_scene({
            "name": "Text alignment",
            "objects": [{
                "type": "text",
                "text_body": "Platform 1",
                "align_y": "TOP_BASELINE",
            }],
        })
        self.assertEqual(result["objects"][0]["align_y"], "TOP_BASELINE")

    def test_accepts_a_large_but_bounded_object_count(self):
        objects = [{"name": f"Detail {i}", "type": "cube"} for i in range(1000)]
        result = blender_tools.validate_scene({"name": "Detailed asset", "objects": objects})
        self.assertEqual(len(result["objects"]), 1000)

    def test_rejects_malformed_curve_and_text_geometry(self):
        cases = [
            {"type": "curve", "points": [[0, 0, 0]]},
            {"type": "curve", "points": [[0, 0, 0], [1, 1, 1]], "curve_type": "NURBS"},
            {"type": "text", "text_body": ""},
            {"type": "text", "text_body": "Sign", "align_x": "SIDEWAYS"},
        ]
        for item in cases:
            with self.subTest(item=item), self.assertRaises(ValueError):
                blender_tools.validate_scene({"name": "Invalid", "objects": [item]})

    def test_quality_fields_are_optional_and_defaulted(self):
        result = blender_tools.validate_scene(scene())
        obj = result["objects"][0]
        self.assertFalse(obj["smooth"])
        self.assertEqual(obj["bevel"], 0)
        self.assertEqual(obj["subdivision"], 0)
        self.assertIsNone(obj["parent"])
        self.assertIsNone(obj["collection"])

    def test_rejects_invalid_quality_field_values(self):
        cases = {
            "smooth": "yes",
            "bevel": -1,
            "subdivision": 4,
            "parent": "",
            "collection": 5,
        }
        for field, value in cases.items():
            invalid = scene()
            invalid["objects"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                blender_tools.validate_scene(invalid)

    def test_limits_support_a_complete_train(self):
        objects = [
            {"name": f"Part {i}", "type": "cube"}
            for i in range(60)
        ]
        result = blender_tools.validate_scene({"name": "Full train", "objects": objects})
        self.assertEqual(len(result["objects"]), 60)
        self.assertGreaterEqual(blender_tools.MAX_OBJECTS, 1000)
        self.assertGreaterEqual(blender_tools.MAX_MESH_VERTICES, 2000)

        detailed_mesh = {
            "name": "Shell",
            "type": "mesh",
            "vertices": [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]],
            "faces": [[0, 1, 2], [0, 2, 3]],
        }
        for index in range(1000):
            detailed_mesh["vertices"].append([float(index % 100), 0, 0])
        result = blender_tools.validate_scene({
            "name": "Detailed mesh",
            "objects": [detailed_mesh],
        })
        self.assertEqual(result["objects"][0]["type"], "mesh")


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


class ExistingBlenderFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.blend = self.workspace / "Koploper.blend"
        self.blend.write_bytes(b"original blend")
        self.executable = self.root / "blender.exe"
        self.executable.write_bytes(b"fake blender")

    def test_inspects_existing_blend_and_returns_inventory_and_render(self):
        def fake_run(command, **kwargs):
            render_path = Path(command[command.index("--") + 1])
            result_path = Path(command[command.index("--") + 2])
            render_path.write_bytes(b"png")
            result_path.write_text(json.dumps({
                "scene": "Koploper",
                "object_count": 2,
                "objects": [{"name": "Body", "type": "MESH", "dimensions": [20, 3, 4]}],
                "render_file": str(render_path),
            }), encoding="utf-8")
            return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with patch.object(blender_tools.subprocess, "run", side_effect=fake_run) as run:
            result = blender_tools.inspect_existing_file(
                "Koploper.blend", self.workspace,
                blender_executable=self.executable, timeout_seconds=30,
            )
        self.assertEqual(result["status"], "inspected")
        self.assertEqual(result["object_count"], 2)
        self.assertTrue((self.workspace / result["render_file"]).is_file())
        self.assertTrue(Path(result["render_file"]).parent.name.startswith("scene_"))
        self.assertEqual(self.blend.read_bytes(), b"original blend")
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertIn(str(self.blend), run.call_args.args[0])

    def test_add_objects_updates_same_blend_and_keeps_recovery_backup(self):
        def fake_run(command, cwd, timeout, progress_file, progress_callback):
            args = command[command.index("--") + 1:]
            scene_path, blend_path, render_path, result_path = map(Path, args[:4])
            payload = json.loads(scene_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["objects"][0]["name"], "Nose detail")
            blend_path.write_bytes(b"updated blend")
            render_path.write_bytes(b"png")
            result_path.write_text(json.dumps({
                "details": "Updated existing scene.",
                "object_count": 3,
            }), encoding="utf-8")
            return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with patch.object(blender_tools, "_run_with_progress", side_effect=fake_run):
            result = blender_tools.add_objects_to_file(
                "Koploper.blend",
                [{"name": "Nose detail", "type": "cube", "location": [1, 0, 0]}],
                self.workspace,
                blender_executable=self.executable,
                timeout_seconds=30,
            )
        self.assertEqual(result["status"], "updated")
        self.assertEqual(self.blend.read_bytes(), b"updated blend")
        backup = self.workspace / result["backup_file"]
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), b"original blend")
        self.assertTrue((self.workspace / result["render_file"]).is_file())
        self.assertTrue(Path(result["render_file"]).parent.name.startswith("scene_"))
        self.assertEqual(result["object_count_after_update"], 3)

    def test_failed_add_restores_original_blend_and_retains_backup(self):
        def fake_run(command, cwd, timeout, progress_file, progress_callback):
            args = command[command.index("--") + 1:]
            blend_path = Path(args[1])
            blend_path.write_bytes(b"partially modified")
            return type("Completed", (), {
                "returncode": 1, "stdout": "", "stderr": "simulated Blender failure"
            })()

        with patch.object(blender_tools, "_run_with_progress", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                blender_tools.add_objects_to_file(
                    "Koploper.blend",
                    [{"name": "Nose detail", "type": "cube"}],
                    self.workspace,
                    blender_executable=self.executable,
                    timeout_seconds=30,
                )
        self.assertEqual(self.blend.read_bytes(), b"original blend")
        backups = list(self.workspace.glob("Koploper_kxko_backup_*.blend"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"original blend")

    def test_existing_blend_helpers_reject_traversal_and_non_blend_files(self):
        outside = self.root / "outside.blend"
        outside.write_bytes(b"not allowed")
        for path in ("../outside.blend", "Koploper.txt", "missing.blend"):
            with self.subTest(path=path), self.assertRaises((ValueError, FileNotFoundError)):
                blender_tools.inspect_existing_file(
                    path, self.workspace, blender_executable=self.executable
                )
        with self.assertRaises(ValueError):
            blender_tools.add_objects_to_file(
                "../outside.blend",
                [{"name": "Part", "type": "cube"}],
                self.workspace,
                blender_executable=self.executable,
            )
        self.assertEqual(outside.read_bytes(), b"not allowed")


if __name__ == "__main__":
    unittest.main()
