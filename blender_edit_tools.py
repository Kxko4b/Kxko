"""Safe, structured editing operations for existing Blender projects.

The model can request allow-listed operations only. No model-supplied Python is executed.
"""
from __future__ import annotations

import hashlib
import json
import math
import subprocess
import uuid
from pathlib import Path

MAX_OPERATIONS = 500
MAX_SECONDS = 900
VECTOR_LIMIT = 10000
ALLOWED_OPERATIONS = {
    "move_object", "rotate_object", "scale_object", "duplicate_object",
    "rename_object", "delete_object", "join_objects", "shade_smooth",
    "set_origin", "add_bevel_modifier", "add_subdivision_modifier", "add_modifier",
    "apply_modifier", "apply_transform",
    "move_vertex", "move_vertices", "move_edge", "move_face", "merge_vertices", "create_face",
    "extrude_vertices", "extrude_edges", "extrude_faces", "inset_faces", "bevel_edges",
    "bevel_vertices", "subdivide_edges", "smooth_vertices", "dissolve_vertices", "delete_vertices",
    "delete_edges", "delete_faces", "triangulate_faces", "recalculate_normals",
    "create_material", "assign_material", "set_material_properties", "set_material_faces",
    "add_node", "set_node_input", "connect_nodes", "remove_node",
    "load_image_texture", "smart_uv_project", "unwrap_uv", "pack_uv",
    "set_object_dimensions",
}
MODIFIER_TYPES = {
    "BEVEL", "SUBSURF", "MIRROR", "ARRAY", "SOLIDIFY", "BOOLEAN",
    "WIREFRAME", "DECIMATE", "DISPLACE", "SIMPLE_DEFORM", "TRIANGULATE",
    "EDGE_SPLIT", "REMESH", "SCREW", "CURVE", "LATTICE",
}
MODIFIER_SETTINGS = {
    "width", "segments", "levels", "render_levels", "thickness", "offset",
    "count", "factor", "merge_threshold", "angle_limit", "limit_method",
    "profile", "subdivisions", "operation", "target_object", "use_self",
    "solid_mode", "deformation_method", "strength", "mid_level", "iterations",
    "ratio", "scale", "use_even_offset", "use_rim", "use_rim_only",
    "use_merge_vertices", "relative_offset_displace", "constant_offset_displace",
    "fit_type", "curve_type", "screw_offset", "axis", "steps", "render_steps",
    "invert_vertex_group", "vertex_group", "use_apply_on_spline", "show_viewport",
    "use_axis_x", "use_axis_y", "use_axis_z", "use_clip", "use_mirror_merge",
}
NODE_TYPES = {
    "ShaderNodeBsdfPrincipled", "ShaderNodeOutputMaterial", "ShaderNodeTexImage",
    "ShaderNodeTexNoise", "ShaderNodeTexVoronoi", "ShaderNodeTexChecker",
    "ShaderNodeTexBrick", "ShaderNodeTexWave", "ShaderNodeBump",
    "ShaderNodeMapping", "ShaderNodeTexCoord", "ShaderNodeValToRGB",
    "ShaderNodeMath", "ShaderNodeMixRGB", "ShaderNodeSeparateXYZ",
    "ShaderNodeCombineXYZ", "ShaderNodeVectorMath", "ShaderNodeRGB",
    "ShaderNodeValue", "ShaderNodeEmission",
}
FIELDS = {
    "move_object": {"object", "location"},
    "rotate_object": {"object", "rotation"},
    "scale_object": {"object", "scale"},
    "duplicate_object": {"object", "new_name", "offset"},
    "rename_object": {"object", "new_name"},
    "delete_object": {"object"},
    "join_objects": {"objects", "name"},
    "shade_smooth": {"object", "smooth"},
    "set_origin": {"object", "mode"},
    "add_bevel_modifier": {"object", "width", "segments", "limit_method", "angle"},
    "add_subdivision_modifier": {"object", "levels", "render_levels", "method"},
    "add_modifier": {"object", "type", "settings", "name", "apply"},
    "apply_modifier": {"object", "modifier"},
    "apply_transform": {"object", "location", "rotation", "scale"},
    "move_vertex": {"object", "index", "position", "offset"},
    "move_vertices": {"object", "indices", "positions", "offset", "near", "radius"},
    "move_edge": {"object", "index", "offset"},
    "move_face": {"object", "index", "offset"},
    "merge_vertices": {"object", "indices", "mode"},
    "create_face": {"object", "indices"},
    "extrude_vertices": {"object", "indices", "offset"},
    "extrude_edges": {"object", "indices", "offset"},
    "extrude_faces": {"object", "indices", "offset"},
    "inset_faces": {"object", "indices", "thickness", "depth"},
    "bevel_edges": {"object", "indices", "width", "segments", "profile"},
    "bevel_vertices": {"object", "indices", "near", "radius", "width", "segments", "profile"},
    "subdivide_edges": {"object", "indices", "cuts", "smoothness"},
    "smooth_vertices": {"object", "indices", "near", "radius", "factor", "iterations"},
    "dissolve_vertices": {"object", "indices", "near", "radius"},
    "delete_vertices": {"object", "indices", "near", "radius"},
    "delete_edges": {"object", "indices"},
    "delete_faces": {"object", "indices"},
    "triangulate_faces": {"object", "indices"},
    "recalculate_normals": {"object", "indices"},
    "create_material": {"name", "color", "metallic", "roughness", "emission_color", "emission_strength"},
    "assign_material": {"object", "material"},
    "set_material_properties": {"material", "color", "metallic", "roughness", "alpha", "emission_color", "emission_strength"},
    "set_material_faces": {"object", "material", "faces"},
    "add_node": {"material", "node_type", "node_name", "label", "location"},
    "set_node_input": {"material", "node", "socket", "value"},
    "connect_nodes": {"material", "from_node", "from_socket", "to_node", "to_socket"},
    "remove_node": {"material", "node"},
    "load_image_texture": {"material", "node", "url", "color_space"},
    "smart_uv_project": {"object", "angle_limit", "island_margin"},
    "unwrap_uv": {"object", "method", "margin"},
    "pack_uv": {"object", "margin"},
    "set_object_dimensions": {"object", "dimensions"},
}
REQUIRED = {
    "move_object": {"object", "location"}, "rotate_object": {"object", "rotation"},
    "scale_object": {"object", "scale"}, "duplicate_object": {"object", "new_name"},
    "rename_object": {"object", "new_name"}, "delete_object": {"object"},
    "join_objects": {"objects"}, "shade_smooth": {"object"}, "set_origin": {"object"},
    "add_bevel_modifier": {"object", "width"}, "add_subdivision_modifier": {"object"},
    "add_modifier": {"object", "type"},
    "apply_modifier": {"object", "modifier"},
    "apply_transform": {"object"},
    "move_vertex": {"object", "index"},
    "move_vertices": {"object"}, "move_edge": {"object", "index", "offset"},
    "move_face": {"object", "index", "offset"}, "merge_vertices": {"object", "indices"}, "create_face": {"object", "indices"},
    "extrude_vertices": {"object", "indices"}, "extrude_edges": {"object", "indices"},
    "extrude_faces": {"object", "indices"}, "inset_faces": {"object", "indices"},
    "bevel_edges": {"object", "indices", "width"}, "bevel_vertices": {"object", "width"},
    "subdivide_edges": {"object", "indices"}, "smooth_vertices": {"object"}, "dissolve_vertices": {"object"},
    "delete_vertices": {"object"}, "delete_edges": {"object", "indices"},
    "delete_faces": {"object", "indices"}, "triangulate_faces": {"object", "indices"},
    "recalculate_normals": {"object", "indices"}, "create_material": {"name"},
    "assign_material": {"object", "material"}, "set_material_properties": {"material"},
    "set_material_faces": {"object", "material", "faces"},
    "add_node": {"material", "node_type"}, "set_node_input": {"material", "node", "socket", "value"},
    "connect_nodes": {"material", "from_node", "from_socket", "to_node", "to_socket"},
    "remove_node": {"material", "node"}, "load_image_texture": {"material", "node", "url"},
    "smart_uv_project": {"object"}, "unwrap_uv": {"object"}, "pack_uv": {"object"},
    "set_object_dimensions": {"object", "dimensions"},
}

MESH_OPERATIONS = {
    "move_vertex", "move_vertices", "move_edge", "move_face", "merge_vertices", "create_face",
    "extrude_vertices", "extrude_edges", "extrude_faces", "inset_faces", "bevel_edges",
    "bevel_vertices", "subdivide_edges", "smooth_vertices", "dissolve_vertices", "delete_vertices",
    "delete_edges", "delete_faces", "triangulate_faces", "recalculate_normals",
}


def _vec(value, label, *, positive=False):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{label} must be a three-number array.")
    result = []
    for part in value:
        if isinstance(part, bool) or not isinstance(part, (int, float)):
            raise ValueError(f"{label} must contain only finite numbers.")
        number = float(part)
        if not math.isfinite(number) or abs(number) > VECTOR_LIMIT:
            raise ValueError(f"{label} values must be finite and within ±{VECTOR_LIMIT}.")
        if positive and number <= 0:
            raise ValueError(f"{label} values must be positive.")
        result.append(number)
    return result


def _indices(value, label, *, minimum=1, maximum=1000000):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f"{label} must contain {minimum} to {maximum} indices.")
    if any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in value):
        raise ValueError(f"{label} must contain non-negative integer indices.")
    if len(set(value)) != len(value):
        raise ValueError(f"{label} cannot contain duplicate indices.")
    return value


def validate_operations(operations):
    if not isinstance(operations, list) or not 1 <= len(operations) <= MAX_OPERATIONS:
        raise ValueError(f"operations must contain 1 to {MAX_OPERATIONS} entries.")
    clean = []
    for n, raw in enumerate(operations):
        # Accept the common "type" spelling only for an exact supported op.
        # Never guess topology or turn an unsupported action into a different edit.
        if isinstance(raw, dict) and "op" not in raw and raw.get("type") in ALLOWED_OPERATIONS:
            raw = dict(raw)
            raw["op"] = raw.pop("type")
        if not isinstance(raw, dict) or raw.get("op") not in ALLOWED_OPERATIONS:
            raise ValueError(
                f"operations[{n}] has an unsupported operation. Use 'op' with one of: "
                + ", ".join(sorted(ALLOWED_OPERATIONS))
                + ". For extrusion use extrude_faces, extrude_edges or extrude_vertices "
                  "with object, indices and offset (a 3-number vector)."
            )
        op = raw["op"]
        if set(raw) - (FIELDS[op] | {"op"}):
            raise ValueError(f"operations[{n}] contains unsupported fields.")
        missing = REQUIRED.get(op, set()) - set(raw)
        if missing:
            missing_text = ", ".join(sorted(missing))
            raise ValueError(f"operations[{n}] is missing required fields: {missing_text}.")
        item = dict(raw)
        for key in ("object", "material", "name", "new_name", "modifier", "node",
                    "node_name", "label", "from_node", "to_node", "from_socket",
                    "to_socket", "socket", "url", "color_space", "type"):
            if key in item and (not isinstance(item[key], str) or not item[key].strip() or len(item[key]) > 500):
                raise ValueError(f"operations[{n}].{key} must be non-empty text up to 500 characters.")
        if op in MESH_OPERATIONS or op in {
            "move_object", "rotate_object", "scale_object", "duplicate_object"
        }:
            if "object" not in item:
                raise ValueError(f"operations[{n}] requires an object name.")
        if op in {"move_object", "rotate_object"}:
            item["location" if op == "move_object" else "rotation"] = _vec(
                item.get("location" if op == "move_object" else "rotation"),
                f"operations[{n}].vector"
            )
        if op == "scale_object":
            item["scale"] = _vec(item.get("scale"), f"operations[{n}].scale", positive=True)
        if op == "duplicate_object":
            item["offset"] = _vec(item.get("offset", [0, 0, 0]), f"operations[{n}].offset")
        if op in {"move_vertex", "move_edge", "move_face"}:
            if isinstance(item.get("index"), bool) or not isinstance(item.get("index"), int) or item["index"] < 0:
                raise ValueError("move_vertex requires a non-negative vertex index.")
            if op == "move_vertex":
                if "position" in item and "offset" in item:
                    raise ValueError("move_vertex accepts either position or offset, not both.")
                if "position" in item:
                    item["position"] = _vec(item["position"], "vertex position")
                elif "offset" in item:
                    item["offset"] = _vec(item["offset"], "vertex offset")
                else:
                    raise ValueError("move_vertex requires a position or an offset.")
            else:
                item["offset"] = _vec(item.get("offset"), "topology offset")
        if op in {"move_vertices", "merge_vertices", "create_face", "extrude_vertices", "extrude_edges",
                  "extrude_faces", "inset_faces", "bevel_edges", "bevel_vertices",
                  "subdivide_edges", "smooth_vertices", "dissolve_vertices", "delete_vertices", "delete_edges",
                  "delete_faces", "triangulate_faces", "recalculate_normals"}:
            selectable = op in {"move_vertices", "bevel_vertices", "smooth_vertices",
                                "dissolve_vertices", "delete_vertices"}
            if selectable and "indices" not in item and "near" in item:
                item["near"] = _vec(item["near"], f"operations[{n}].near")
                item["radius"] = _number(
                    item.get("radius", 0.5), f"operations[{n}].radius", 0.0001, 1000
                )
            elif selectable and "indices" not in item:
                raise ValueError(
                    f"operations[{n}] requires indices or a near+radius vertex selection."
                )
            else:
                item["indices"] = _indices(item.get("indices"), f"operations[{n}].indices",
                                           minimum=3 if op == "create_face" else 1)
            if op == "move_vertices" and "positions" in item:
                if "indices" not in item:
                    raise ValueError("move_vertices positions require matching indices.")
                positions = item["positions"]
                if not isinstance(positions, list) or len(positions) != len(item["indices"]):
                    raise ValueError("move_vertices positions must match the indices length.")
                item["positions"] = [
                    _vec(value, f"operations[{n}].positions[{i}]")
                    for i, value in enumerate(positions)
                ]
        if op == "move_vertices":
            if "positions" not in item:
                item["offset"] = _vec(item.get("offset", [0, 0, 1]), "extrusion offset")
        if op in {"extrude_vertices", "extrude_edges", "extrude_faces"}:
            item["offset"] = _vec(item.get("offset", [0, 0, 1]), "extrusion offset")
        if op == "inset_faces":
            item["thickness"] = _number(item.get("thickness", 0.1), "inset thickness", 0, 100)
            item["depth"] = _number(item.get("depth", 0), "inset depth", -100, 100)
        if op in {"bevel_edges", "bevel_vertices"}:
            item["width"] = _number(item.get("width"), "bevel width", 0.0001, 100)
            item["segments"] = _integer(item.get("segments", 3), "bevel segments", 1, 32)
            item["profile"] = _number(item.get("profile", 0.5), "bevel profile", 0, 1)
        if op == "subdivide_edges":
            item["cuts"] = _integer(item.get("cuts", 1), "subdivision cuts", 1, 100)
            item["smoothness"] = _number(item.get("smoothness", 0), "subdivision smoothness", 0, 1)
        if op == "smooth_vertices":
            item["factor"] = _number(item.get("factor", 0.5), "smooth factor", 0, 1)
            item["iterations"] = _integer(item.get("iterations", 1), "smooth iterations", 1, 50)
        if op == "apply_transform":
            for key in ("location", "rotation", "scale"):
                if key in item and not isinstance(item[key], bool):
                    raise ValueError(f"apply_transform {key} must be true or false.")
        if op == "set_object_dimensions":
            item["dimensions"] = _vec(item.get("dimensions"), "object dimensions", positive=True)
        if op == "set_material_faces":
            item["faces"] = _indices(item.get("faces"), f"operations[{n}].faces", minimum=1)
            if "material" not in item:
                raise ValueError("set_material_faces requires a material name.")
        if op == "merge_vertices" and item.get("mode", "CENTER") not in {"CENTER", "FIRST", "LAST"}:
            raise ValueError("merge_vertices mode must be CENTER, FIRST or LAST.")
        if op == "join_objects":
            names = item.get("objects")
            if not isinstance(names, list) or len(names) < 2 or any(not isinstance(x, str) or not x for x in names):
                raise ValueError("join_objects requires at least two object names.")
        if op == "shade_smooth":
            if not isinstance(item.get("smooth", True), bool):
                raise ValueError("smooth must be true or false.")
        if op == "set_origin" and item.get("mode", "ORIGIN_GEOMETRY") not in {
            "ORIGIN_GEOMETRY", "ORIGIN_CURSOR", "GEOMETRY_ORIGIN"
        }:
            raise ValueError("Unsupported origin mode.")
        if op == "add_bevel_modifier":
            item["width"] = _number(item.get("width"), "bevel width", 0.0001, 100)
            item["segments"] = _integer(item.get("segments", 3), "bevel segments", 1, 32)
            if item.get("limit_method", "ANGLE") not in {"NONE", "ANGLE", "WEIGHT", "VGROUP"}:
                raise ValueError("Unsupported bevel limit method.")
            item["angle"] = _number(item.get("angle", 0.523599), "bevel angle", 0, math.pi)
        if op == "add_subdivision_modifier":
            item["levels"] = _integer(item.get("levels", 2), "subdivision levels", 1, 6)
            item["render_levels"] = _integer(item.get("render_levels", item["levels"]), "render levels", 1, 6)
            if item.get("method", "CATMULL_CLARK") not in {"CATMULL_CLARK", "SIMPLE", "LINEAR"}:
                raise ValueError("Unsupported subdivision method.")
        if op == "add_modifier":
            if item.get("type") not in MODIFIER_TYPES:
                raise ValueError("Unsupported modifier type.")
            settings = item.get("settings", {})
            if not isinstance(settings, dict) or len(settings) > 40:
                raise ValueError("add_modifier settings must be an object with at most 40 keys.")
            unsupported = set(settings) - MODIFIER_SETTINGS
            if unsupported:
                raise ValueError("Unsupported modifier settings: " + ", ".join(sorted(unsupported)))
            for key, value in settings.items():
                if isinstance(value, bool):
                    continue
                if isinstance(value, (int, float)):
                    if not math.isfinite(float(value)):
                        raise ValueError(f"Modifier setting {key} must be finite.")
                    continue
                if isinstance(value, str):
                    if len(value) > 200:
                        raise ValueError(f"Modifier setting {key} is too long.")
                    continue
                if isinstance(value, list) and len(value) == 3 and all(
                    isinstance(part, (int, float)) and not isinstance(part, bool)
                    and math.isfinite(float(part)) for part in value
                ):
                    continue
                raise ValueError(f"Modifier setting {key} must be a scalar, boolean or 3-number vector.")
            item["settings"] = settings
            item["apply"] = _booleanish(item.get("apply", False), "apply modifier")
        if op == "create_material":
            if "name" not in item:
                raise ValueError("create_material requires a name.")
            item["color"] = _color(item.get("color", [0.8, 0.8, 0.8, 1]), "material color")
            item["metallic"] = _number(item.get("metallic", 0), "metallic", 0, 1)
            item["roughness"] = _number(item.get("roughness", 0.5), "roughness", 0, 1)
            if "emission_color" in item:
                item["emission_color"] = _color(item["emission_color"], "emission color")
            if "emission_strength" in item:
                item["emission_strength"] = _number(item["emission_strength"], "emission strength", 0, 1000)
        if op == "set_material_properties":
            if "material" not in item:
                raise ValueError("set_material_properties requires a material name.")
            if "color" in item: item["color"] = _color(item["color"], "material color")
            if "metallic" in item: item["metallic"] = _number(item["metallic"], "metallic", 0, 1)
            if "roughness" in item: item["roughness"] = _number(item["roughness"], "roughness", 0, 1)
            if "alpha" in item: item["alpha"] = _number(item["alpha"], "alpha", 0, 1)
            if "emission_color" in item:
                item["emission_color"] = _color(item["emission_color"], "emission color")
            if "emission_strength" in item:
                item["emission_strength"] = _number(item["emission_strength"], "emission strength", 0, 1000)
        if op == "assign_material" and not all(item.get(k) for k in ("object", "material")):
            raise ValueError("assign_material requires object and material.")
        if op == "add_node" and item.get("node_type") not in NODE_TYPES:
            raise ValueError("Node type is not in the supported Blender node allow-list.")
        if op == "add_node" and "location" in item:
            loc = item["location"]
            if not isinstance(loc, list) or len(loc) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) or abs(float(v)) > 100000 for v in loc):
                raise ValueError("Node location must contain two finite numbers.")
        if op == "set_node_input":
            if "value" not in item or not isinstance(item.get("value"), (str, int, float, bool, list)):
                raise ValueError("Node input value must be a JSON scalar or array.")
            if isinstance(item["value"], float) and not math.isfinite(item["value"]):
                raise ValueError("Node input value must be finite.")
        if op == "load_image_texture":
            if not str(item.get("url", "")).startswith("https://"):
                raise ValueError("Image texture URLs must use HTTPS.")
            if item.get("color_space", "sRGB") not in {"sRGB", "Non-Color"}:
                raise ValueError("Image texture color_space must be sRGB or Non-Color.")
        if op == "smart_uv_project":
            item["angle_limit"] = _number(item.get("angle_limit", math.radians(66)), "UV angle limit", 0, math.pi)
            item["island_margin"] = _number(item.get("island_margin", 0.02), "UV island margin", 0, 1)
        if op in {"unwrap_uv", "pack_uv"}:
            item["margin"] = _number(item.get("margin", 0.02), "UV margin", 0, 1)
        if op == "unwrap_uv" and item.get("method", "ANGLE_BASED") not in {"ANGLE_BASED", "CONFORMAL"}:
            raise ValueError("UV unwrap method must be ANGLE_BASED or CONFORMAL.")
        clean.append(item)
    return clean


def _number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number.")
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f"{label} must be between {low} and {high}.")
    return number


def _integer(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{label} must be an integer between {low} and {high}.")
    return value


def _booleanish(value, label):
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be true or false.")
    return value


def _color(value, label):
    if not isinstance(value, list) or len(value) not in (3, 4):
        raise ValueError(f"{label} must have 3 or 4 components.")
    parts = [_number(v, label, 0, 1) for v in value]
    return parts + ([1.0] if len(parts) == 3 else [])


def _download_textures(operations, workspace):
    if not any(item.get("op") == "load_image_texture" for item in operations):
        return
    import internet_image_tools
    import browser_tools
    root = Path(workspace).resolve()
    blender_root = root / "blender"
    blender_root.mkdir(parents=True, exist_ok=True)
    blender_root = blender_root.resolve()
    if not blender_root.is_relative_to(root):
        raise ValueError("Blender texture root resolves outside the workspace.")
    texture_root = blender_root / "textures"
    texture_root.mkdir(parents=True, exist_ok=True)
    if not texture_root.resolve().is_relative_to(blender_root):
        raise ValueError("Texture directory resolves outside the Blender workspace.")
    for op in operations:
        if op["op"] != "load_image_texture":
            continue
        browser_tools.validate_url(op["url"])
        data, final_url, content_type = internet_image_tools._download_image(op["url"])
        normalized, dimensions = internet_image_tools._normalize_image(data, content_type)
        name = hashlib.sha256(final_url.encode("utf-8")).hexdigest()[:20] + ".png"
        target = (texture_root / name).resolve()
        if not target.is_relative_to(root) or not target.is_relative_to(texture_root.resolve()):
            raise ValueError("Texture destination escaped the workspace.")
        target.write_bytes(normalized)
        op["image_path"] = str(target)
        op.pop("url", None)
        op["downloaded_dimensions"] = list(dimensions)


def edit_file(relative_path, operations, workspace, *, blender_executable=None, timeout_seconds=None):
    from blender_tools import _existing_workspace_blend, BLENDER_EXECUTABLE
    clean = validate_operations(operations)
    root, blend_file = _existing_workspace_blend(relative_path, workspace)
    executable = Path(blender_executable or BLENDER_EXECUTABLE)
    if not executable.is_file():
        raise FileNotFoundError(f"Blender was not found at: {executable}")
    runner = Path(__file__).resolve().with_name("blender_edit_runner.py")
    if not runner.is_file():
        raise FileNotFoundError("The trusted Blender edit runner is missing.")
    _download_textures(clean, root)
    token = uuid.uuid4().hex[:12]
    blender_root = root / "blender"
    blender_root.mkdir(parents=True, exist_ok=True)
    blender_root = blender_root.resolve()
    if not blender_root.is_relative_to(root):
        raise ValueError("Blender edit root escaped the approved workspace.")
    work = blender_root / ("edit_" + token)
    work.mkdir(parents=True, exist_ok=False)
    backup = blend_file.with_name(blend_file.stem + "_kxko_backup_" + token + ".blend")
    import shutil
    shutil.copy2(blend_file, backup)
    ops_file = work / "operations.json"
    result_file = work / "result.json"
    render_file = work / "preview.png"
    ops_file.write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")
    timeout = min(MAX_SECONDS, max(1.0, float(timeout_seconds or MAX_SECONDS)))
    command = [
        str(executable), "--background", str(blend_file),
        "--python", str(runner), "--",
        str(ops_file), str(blend_file), str(render_file), str(result_file),
    ]
    try:
        completed = subprocess.run(
            command, cwd=str(root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            shell=False, check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "No Blender output.")[-5000:]
            raise RuntimeError("Blender edit failed: " + detail)
        if not blend_file.is_file() or not result_file.is_file():
            raise RuntimeError("Blender edit did not save the project or result report.")
        report = json.loads(result_file.read_text(encoding="utf-8"))
    except Exception:
        shutil.copy2(backup, blend_file)
        raise
    return {
        "status": "edited", "blend_file": str(blend_file.relative_to(root)),
        "backup_file": str(backup.relative_to(root)),
        "preview_file": str(render_file.relative_to(root)) if render_file.is_file() else None,
        "operations_completed": report.get("operations_completed", 0),
        "operations_failed": report.get("operations_failed", 0),
        "operation_results": report.get("results", []),
        "operation_errors": report.get("errors", []),
        "object_count": report.get("object_count"),
    }
