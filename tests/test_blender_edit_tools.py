import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import blender_edit_tools


def sample_operations():
    return [
        {"op": "move_object", "object": "Body", "location": [1, 2, 3]},
        {"op": "rotate_object", "object": "Body", "rotation": [0, 90, 0]},
        {"op": "scale_object", "object": "Body", "scale": [1, 2, 1]},
        {"op": "duplicate_object", "object": "Body", "new_name": "Body copy"},
        {"op": "rename_object", "object": "Body", "new_name": "Car body"},
        {"op": "delete_object", "object": "Old detail"},
        {"op": "join_objects", "objects": ["Left", "Right"]},
        {"op": "shade_smooth", "object": "Wheel", "smooth": True},
        {"op": "set_origin", "object": "Body"},
        {"op": "add_bevel_modifier", "object": "Body", "width": 0.03},
        {"op": "add_subdivision_modifier", "object": "Body", "levels": 2},
        {"op": "add_modifier", "object": "Body", "type": "MIRROR", "settings": {"use_axis_x": True, "merge_threshold": 0.01}},
        {"op": "apply_modifier", "object": "Body", "modifier": "Bevel"},
        {"op": "apply_transform", "object": "Body", "location": False},
        {"op": "move_vertex", "object": "Body", "index": 0, "position": [0, 0, 1]},
        {"op": "move_vertices", "object": "Body", "indices": [0, 1], "offset": [0, 0, 1]},
        {"op": "move_edge", "object": "Body", "index": 0, "offset": [0, 0, 1]},
        {"op": "move_face", "object": "Body", "index": 0, "offset": [0, 0, 1]},
        {"op": "merge_vertices", "object": "Body", "indices": [0, 1]},
        {"op": "create_face", "object": "Body", "indices": [0, 1, 2]},
        {"op": "extrude_vertices", "object": "Body", "indices": [0], "offset": [0, 0, 1]},
        {"op": "extrude_edges", "object": "Body", "indices": [0], "offset": [0, 0, 1]},
        {"op": "extrude_faces", "object": "Body", "indices": [0], "offset": [0, 0, 1]},
        {"op": "inset_faces", "object": "Body", "indices": [0], "thickness": 0.1},
        {"op": "bevel_edges", "object": "Body", "indices": [0], "width": 0.1},
        {"op": "bevel_vertices", "object": "Body", "indices": [0], "width": 0.1},
        {"op": "subdivide_edges", "object": "Body", "indices": [0], "cuts": 2},
        {"op": "smooth_vertices", "object": "Body", "indices": [0], "factor": 0.5, "iterations": 2},
        {"op": "dissolve_vertices", "object": "Body", "indices": [0]},
        {"op": "delete_vertices", "object": "Body", "indices": [0]},
        {"op": "delete_edges", "object": "Body", "indices": [0]},
        {"op": "delete_faces", "object": "Body", "indices": [0]},
        {"op": "triangulate_faces", "object": "Body", "indices": [0]},
        {"op": "recalculate_normals", "object": "Body", "indices": [0]},
        {"op": "create_material", "name": "Paint", "color": [0.2, 0.3, 0.4]},
        {"op": "assign_material", "object": "Body", "material": "Paint"},
        {"op": "set_material_properties", "material": "Paint", "metallic": 0.8, "roughness": 0.2},
        {"op": "set_material_faces", "object": "Body", "material": "Paint", "faces": [0, 1]},
        {"op": "set_object_dimensions", "object": "Body", "dimensions": [2, 1, 4]},
        {"op": "add_node", "material": "Paint", "node_type": "ShaderNodeTexNoise", "node_name": "Noise"},
        {"op": "set_node_input", "material": "Paint", "node": "Noise", "socket": "Scale", "value": 8},
        {"op": "connect_nodes", "material": "Paint", "from_node": "Noise", "from_socket": "Fac", "to_node": "Principled BSDF", "to_socket": "Roughness"},
        {"op": "remove_node", "material": "Paint", "node": "Noise"},
        {"op": "load_image_texture", "material": "Paint", "node": "Image Texture", "url": "https://example.com/texture.png"},
        {"op": "smart_uv_project", "object": "Body"},
        {"op": "unwrap_uv", "object": "Body"},
        {"op": "pack_uv", "object": "Body"},
    ]


class BlenderEditValidationTests(unittest.TestCase):
    def test_supports_at_least_twenty_separate_modeling_operations(self):
        self.assertGreaterEqual(len(blender_edit_tools.ALLOWED_OPERATIONS), 30)
        cleaned = blender_edit_tools.validate_operations(sample_operations())
        self.assertEqual(len(cleaned), len(sample_operations()))
        self.assertEqual({item["op"] for item in cleaned}, blender_edit_tools.ALLOWED_OPERATIONS)

    def test_supports_large_multi_stage_modelling_batches(self):
        self.assertGreaterEqual(blender_edit_tools.MAX_OPERATIONS, 500)
        self.assertGreaterEqual(blender_edit_tools.MAX_SECONDS, 900)

    def test_rejects_unknown_operations_and_python_injection(self):
        for bad in (
            [{"op": "run_python", "code": "import os"}],
            [{"op": "move_object", "object": "Body", "location": [0, 0, 0], "python": "x"}],
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                blender_edit_tools.validate_operations(bad)

    def test_rejects_missing_required_fields(self):
        for bad in (
            [{"op": "move_vertex", "object": "Body", "index": 0}],
            [{"op": "connect_nodes", "material": "Paint", "from_node": "A"}],
            [{"op": "create_material"}],
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                blender_edit_tools.validate_operations(bad)

    def test_rejects_invalid_vectors_indices_and_shader_nodes(self):
        cases = [
            [{"op": "move_object", "object": "Body", "location": [float("nan"), 0, 0]}],
            [{"op": "move_vertex", "object": "Body", "index": -1, "position": [0, 0, 0]}],
            [{"op": "create_face", "object": "Body", "indices": [1, 1, 2]}],
            [{"op": "add_node", "material": "Paint", "node_type": "PythonScriptNode"}],
            [{"op": "load_image_texture", "material": "Paint", "node": "Image", "url": "http://example.com/a.png"}],
        ]
        for bad in cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                blender_edit_tools.validate_operations(bad)

    def test_node_allowlist_includes_procedural_and_image_texture_nodes(self):
        self.assertIn("ShaderNodeTexNoise", blender_edit_tools.NODE_TYPES)
        self.assertIn("ShaderNodeTexVoronoi", blender_edit_tools.NODE_TYPES)
        self.assertIn("ShaderNodeTexImage", blender_edit_tools.NODE_TYPES)
        self.assertIn("ShaderNodeBump", blender_edit_tools.NODE_TYPES)

    def test_vertex_edits_support_indices_positions_and_spatial_selection(self):
        cleaned = blender_edit_tools.validate_operations([
            {"op": "move_vertices", "object": "Body", "indices": [0, 1], "positions": [[0, 0, 0], [1, 1, 1]]},
            {"op": "move_vertices", "object": "Body", "near": [0.1, 0.2, 0.3], "radius": 0.25, "offset": [0, 0, 0.1]},
            {"op": "bevel_vertices", "object": "Body", "near": [0, 0, 0], "radius": 0.5, "width": 0.02},
            {"op": "delete_vertices", "object": "Body", "near": [0, 0, 0], "radius": 0.1},
        ])
        self.assertEqual(cleaned[1]["radius"], 0.25)
        self.assertEqual(cleaned[0]["positions"][1], [1.0, 1.0, 1.0])

    def test_vertex_selection_requires_indices_or_near_radius(self):
        with self.assertRaises(ValueError):
            blender_edit_tools.validate_operations([
                {"op": "move_vertices", "object": "Body", "offset": [0, 0, 1]},
            ])
        defaulted = blender_edit_tools.validate_operations([
            {"op": "move_vertices", "object": "Body", "near": [0, 0, 0], "offset": [0, 0, 1]},
        ])
        self.assertEqual(defaulted[0]["radius"], 0.5)
        with self.assertRaises(ValueError):
            blender_edit_tools.validate_operations([
                {"op": "move_vertices", "object": "Body", "indices": [0], "positions": [[0, 0, 0], [1, 1, 1]]},
            ])

    def test_generic_modifiers_and_emission_are_validated(self):
        cleaned = blender_edit_tools.validate_operations([
            {"op": "add_modifier", "object": "Body", "type": "ARRAY", "settings": {"count": 4, "relative_offset_displace": [1, 0, 0]}},
            {"op": "add_modifier", "object": "Body", "type": "BOOLEAN", "settings": {"operation": "DIFFERENCE", "target_object": "Cutter"}},
            {"op": "create_material", "name": "Lamp", "emission_color": [1, 0.8, 0.4], "emission_strength": 12},
        ])
        self.assertTrue(cleaned[0]["apply"] is False)
        self.assertEqual(cleaned[1]["settings"]["target_object"], "Cutter")
        self.assertEqual(cleaned[2]["emission_strength"], 12.0)
        for bad in (
            [{"op": "add_modifier", "object": "Body", "type": "RUN_PYTHON"}],
            [{"op": "add_modifier", "object": "Body", "type": "ARRAY", "settings": {"python": "x"}}],
            [{"op": "add_modifier", "object": "Body", "type": "ARRAY", "settings": {"count": float("nan")}}],
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                blender_edit_tools.validate_operations(bad)

    def test_single_vertex_move_accepts_position_or_offset(self):
        cleaned = blender_edit_tools.validate_operations([
            {"op": "move_vertex", "object": "Body", "index": 3, "offset": [0, 0, 0.25]},
            {"op": "move_vertex", "object": "Body", "index": 3, "position": [1, 2, 3]},
        ])
        self.assertEqual(cleaned[0]["offset"], [0.0, 0.0, 0.25])
        self.assertEqual(cleaned[1]["position"], [1.0, 2.0, 3.0])
        for bad in (
            {"op": "move_vertex", "object": "Body", "index": 3},
            {"op": "move_vertex", "object": "Body", "index": 3, "position": [0, 0, 0], "offset": [0, 0, 1]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                blender_edit_tools.validate_operations([bad])

    def test_smoothing_face_materials_dimensions_and_transform_are_validated(self):
        cleaned = blender_edit_tools.validate_operations([
            {"op": "smooth_vertices", "object": "Body", "near": [0, 0, 0], "radius": 0.4, "factor": 0.6, "iterations": 3},
            {"op": "set_material_faces", "object": "Body", "material": "Paint", "faces": [0, 2, 5]},
            {"op": "set_object_dimensions", "object": "Body", "dimensions": [2, 1, 3]},
            {"op": "apply_transform", "object": "Body", "location": False},
        ])
        self.assertEqual(cleaned[0]["iterations"], 3)
        self.assertEqual(cleaned[1]["faces"], [0, 2, 5])
        self.assertEqual(cleaned[2]["dimensions"], [2.0, 1.0, 3.0])
        self.assertFalse(cleaned[3]["location"])
        for bad in (
            {"op": "set_object_dimensions", "object": "Body", "dimensions": [0, 1, 1]},
            {"op": "set_material_faces", "object": "Body", "material": "Paint", "faces": []},
            {"op": "apply_transform", "object": "Body", "scale": "yes"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                blender_edit_tools.validate_operations([bad])


class BlenderEditExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.blend = self.workspace / "Competition.blend"
        self.blend.write_bytes(b"original blend")
        self.executable = self.root / "blender.exe"
        self.executable.write_bytes(b"fake blender")

    def test_edit_saves_same_file_and_keeps_recovery_backup(self):
        def fake_run(command, **kwargs):
            self.assertFalse(kwargs["shell"])
            self.assertIn(str(self.blend), command)
            ops_path = Path(command[command.index("--") + 1])
            self.assertEqual(len(json.loads(ops_path.read_text(encoding="utf-8"))), 2)
            self.blend.write_bytes(b"updated blend")
            result_path = Path(command[command.index("--") + 4])
            result_path.write_text(json.dumps({
                "operations_completed": 2,
                "operations_failed": 1,
                "results": [{"op": "move_object"}, {"op": "add_bevel_modifier"}],
                "errors": [{"index": 2, "op": "bevel_edges", "error": "bad index"}],
                "object_count": 4,
            }), encoding="utf-8")
            return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        with patch.object(blender_edit_tools.subprocess, "run", side_effect=fake_run):
            result = blender_edit_tools.edit_file(
                "Competition.blend",
                [
                    {"op": "move_object", "object": "Body", "location": [1, 0, 0]},
                    {"op": "add_bevel_modifier", "object": "Body", "width": 0.05},
                ],
                self.workspace,
                blender_executable=self.executable,
                timeout_seconds=90,
            )
        self.assertEqual(result["status"], "edited")
        self.assertEqual(result["operations_completed"], 2)
        self.assertEqual(result["operations_failed"], 1)
        self.assertEqual(result["operation_errors"][0]["op"], "bevel_edges")
        self.assertEqual(self.blend.read_bytes(), b"updated blend")
        backup = self.workspace / result["backup_file"]
        self.assertEqual(backup.read_bytes(), b"original blend")

    def test_failed_edit_restores_original_file(self):
        def fake_run(command, **kwargs):
            self.blend.write_bytes(b"partial output")
            return type("Completed", (), {"returncode": 1, "stdout": "", "stderr": "bad mesh index"})()

        with patch.object(blender_edit_tools.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                blender_edit_tools.edit_file(
                    "Competition.blend",
                    [{"op": "move_object", "object": "Body", "location": [0, 0, 1]}],
                    self.workspace,
                    blender_executable=self.executable,
                )
        self.assertEqual(self.blend.read_bytes(), b"original blend")

    def test_timeout_restores_original_file(self):
        def fake_run(command, **kwargs):
            self.blend.write_bytes(b"partial output")
            raise subprocess.TimeoutExpired(command, 5)

        with patch.object(blender_edit_tools.subprocess, "run", side_effect=fake_run):
            with self.assertRaises(subprocess.TimeoutExpired):
                blender_edit_tools.edit_file(
                    "Competition.blend",
                    [{"op": "move_object", "object": "Body", "location": [0, 0, 1]}],
                    self.workspace,
                    blender_executable=self.executable,
                    timeout_seconds=5,
                )
        self.assertEqual(self.blend.read_bytes(), b"original blend")

    def test_missing_blender_is_rejected_before_launch(self):
        with patch.object(blender_edit_tools.subprocess, "run") as run:
            with self.assertRaises(FileNotFoundError):
                blender_edit_tools.edit_file(
                    "Competition.blend",
                    [{"op": "move_object", "object": "Body", "location": [0, 0, 1]}],
                    self.workspace,
                    blender_executable=self.root / "missing.exe",
                )
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
