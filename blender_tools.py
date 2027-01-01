"""Constrained Blender scene creation for Kxko.

The model supplies JSON scene data only. It never supplies Python, shell
commands, executable paths, or output paths.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import uuid
from pathlib import Path

BLENDER_EXECUTABLE = Path(r"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe")
RUNNER_FILENAME = "blender_scene_runner.py"
# A whole train is many separate parts (body shells, bogies, wheels, pantograph,
# doors, windows, livery trim, ...). These limits are sized so one coherent
# project can hold a complete train, while still bounding an untrusted payload.
MAX_SCENE_BYTES = 200_000_000
MAX_OBJECTS = 1500
MAX_MESH_VERTICES = 100_000_000
MAX_MESH_FACES = 100_000_000
MAX_LIGHTS = 60
MAX_SCENE_SECONDS = 900

OBJECT_TYPES = {"cube", "uv_sphere", "ico_sphere", "cylinder", "cone", "torus", "plane", "mesh", "curve", "text"}
LIGHT_TYPES = {"POINT", "AREA", "SUN", "SPOT"}
OBJECT_FIELDS = {
    "name", "type", "location", "rotation", "dimensions", "color",
    "metallic", "roughness", "vertices", "faces", "points", "curve_type",
    "bevel_depth", "bevel_resolution", "curve_resolution", "cyclic",
    "text_body", "extrude", "text_bevel_depth", "align_x", "align_y",
    # Quality and organisation controls for deliberate modelling.
    "smooth", "bevel", "bevel_segments", "subdivision", "parent", "collection",
}


def _number(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number.")
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{label} must be between {low} and {high}.")
    return value


def _vector(value, label, low, high, *, positive=False):
    if not isinstance(value, list) or len(value) != 3:
        raise ValueError(f"{label} must be an array of three numbers.")
    bounds = (0.001, high) if positive else (low, high)
    return [_number(v, f"{label}[{i}]", *bounds) for i, v in enumerate(value)]


def _color(value, label):
    if not isinstance(value, list) or len(value) not in (3, 4):
        raise ValueError(f"{label} must have three or four components.")
    result = [_number(v, label, 0, 1) for v in value]
    if len(result) == 3:
        result.append(1.0)
    return result


def _boolean(value, label):
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be true or false.")
    return value


def _optional_name(value, label):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 80:
        raise ValueError(f"{label} must be a non-empty string up to 80 characters.")
    return value.strip()


def validate_scene(scene):
    if not isinstance(scene, dict):
        raise ValueError("scene must be a JSON object.")
    allowed = {"name", "objects", "camera", "lights", "world_color", "render"}
    if set(scene) - allowed:
        raise ValueError("Unsupported scene fields: " + ", ".join(sorted(set(scene) - allowed)) + ". Put vertices and faces inside an object with type mesh. Allowed scene fields: " + ", ".join(sorted(allowed)))
    if not isinstance(scene.get("name"), str) or not scene["name"].strip() or len(scene["name"]) > 80:
        raise ValueError("Scene name must be a non-empty string of at most 80 characters.")
    objects = scene.get("objects")
    if not isinstance(objects, list) or not 1 <= len(objects) <= MAX_OBJECTS:
        raise ValueError(f"objects must contain between 1 and {MAX_OBJECTS} entries.")
    clean_objects = []
    for i, obj in enumerate(objects):
        label = f"objects[{i}]"
        if not isinstance(obj, dict):
            raise ValueError(f"{label} must be an object.")
        if set(obj) - OBJECT_FIELDS:
            raise ValueError(f"{label} has unsupported fields: " + ", ".join(sorted(set(obj) - OBJECT_FIELDS)) + ". Allowed fields: " + ", ".join(sorted(OBJECT_FIELDS)))
        if not isinstance(obj.get("type"), str) or obj["type"] not in OBJECT_TYPES:
            raise ValueError(f"{label}.type is unsupported. Use one of: " + ", ".join(sorted(OBJECT_TYPES)))
        name = obj.get("name", f"Object {i + 1}")
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ValueError(f"{label}.name must be a non-empty string up to 80 characters.")
        clean_object = {
            "name": name,
            "type": obj["type"],
            "location": _vector(obj.get("location", [0, 0, 0]), label + ".location", -100, 100),
            "rotation": _vector(obj.get("rotation", [0, 0, 0]), label + ".rotation", -360, 360),
            "dimensions": _vector(obj.get("dimensions", [2, 2, 2]), label + ".dimensions", 0, 100, positive=True),
            "color": _color(obj.get("color", [0.65, 0.25, 0.08, 1]), label + ".color"),
            "metallic": _number(obj.get("metallic", 0), label + ".metallic", 0, 1),
            "roughness": _number(obj.get("roughness", 0.5), label + ".roughness", 0, 1),
            "smooth": _boolean(obj.get("smooth", False), label + ".smooth"),
            "bevel": _number(obj.get("bevel", 0), label + ".bevel", 0, 2),
            "bevel_segments": int(_number(
                obj.get("bevel_segments", 2), label + ".bevel_segments", 1, 16
            )),
            "subdivision": int(_number(obj.get("subdivision", 0), label + ".subdivision", 0, 3)),
            "parent": _optional_name(obj.get("parent"), label + ".parent"),
            "collection": _optional_name(obj.get("collection"), label + ".collection"),
        }

        if obj["type"] == "mesh":
            vertices = obj.get("vertices")
            faces = obj.get("faces")
            if not isinstance(vertices, list) or not 3 <= len(vertices) <= MAX_MESH_VERTICES:
                raise ValueError(
                    label + f".vertices must contain 3 to {MAX_MESH_VERTICES} vertices."
                )
            if not isinstance(faces, list) or not 1 <= len(faces) <= MAX_MESH_FACES:
                raise ValueError(
                    label + f".faces must contain 1 to {MAX_MESH_FACES} faces."
                )

            clean_vertices = []
            for vi, vertex in enumerate(vertices):
                clean_vertices.append(
                    _vector(vertex, f"{label}.vertices[{vi}]", -100, 100)
                )

            clean_faces = []
            for fi, face in enumerate(faces):
                if not isinstance(face, list) or not 3 <= len(face) <= 64:
                    raise ValueError(f"{label}.faces[{fi}] must contain 3 to 64 indices.")
                if any(
                    isinstance(index, bool) or not isinstance(index, int)
                    or index < 0 or index >= len(clean_vertices)
                    for index in face
                ):
                    raise ValueError(f"{label}.faces[{fi}] contains an invalid vertex index.")
                if len(set(face)) < 3:
                    raise ValueError(f"{label}.faces[{fi}] needs at least 3 unique vertices.")
                clean_faces.append(face)

            clean_object["vertices"] = clean_vertices
            clean_object["faces"] = clean_faces
        elif obj["type"] == "curve":
            if "vertices" in obj or "faces" in obj or "text_body" in obj:
                raise ValueError(label + " curve geometry requires points, not mesh or text fields.")
            points = obj.get("points")
            if not isinstance(points, list) or not 2 <= len(points) <= 20000:
                raise ValueError(label + ".points must contain 2 to 20000 three-dimensional points.")
            clean_object["points"] = [
                _vector(point, f"{label}.points[{index}]", -100, 100)
                for index, point in enumerate(points)
            ]
            curve_type = obj.get("curve_type", "BEZIER")
            if curve_type not in {"POLY", "BEZIER"}:
                raise ValueError(label + ".curve_type must be POLY or BEZIER.")
            clean_object["curve_type"] = curve_type
            clean_object["bevel_depth"] = _number(obj.get("bevel_depth", 0.05), label + ".bevel_depth", 0, 10)
            clean_object["bevel_resolution"] = int(_number(obj.get("bevel_resolution", 3), label + ".bevel_resolution", 0, 16))
            clean_object["curve_resolution"] = int(_number(obj.get("curve_resolution", 12), label + ".curve_resolution", 1, 64))
            clean_object["cyclic"] = _boolean(obj.get("cyclic", False), label + ".cyclic")
        elif obj["type"] == "text":
            if any(key in obj for key in ("vertices", "faces", "points")):
                raise ValueError(label + " text objects cannot contain mesh or curve geometry.")
            body = obj.get("text_body")
            if not isinstance(body, str) or not body.strip() or len(body) > 1000:
                raise ValueError(label + ".text_body must contain 1 to 1000 characters.")
            clean_object["text_body"] = body
            clean_object["extrude"] = _number(obj.get("extrude", 0), label + ".extrude", 0, 10)
            clean_object["text_bevel_depth"] = _number(obj.get("text_bevel_depth", 0), label + ".text_bevel_depth", 0, 1)
            align_x = obj.get("align_x", "CENTER")
            align_y = obj.get("align_y", "CENTER")
            if align_x not in {"LEFT", "CENTER", "RIGHT", "JUSTIFY", "FLUSH"}:
                raise ValueError(label + ".align_x is unsupported.")
            if align_y == "BASELINE":
                align_y = "BOTTOM_BASELINE"
            if align_y not in {"TOP_BASELINE", "TOP", "CENTER", "BOTTOM_BASELINE", "BOTTOM"}:
                raise ValueError(label + ".align_y is unsupported.")
            clean_object["align_x"] = align_x
            clean_object["align_y"] = align_y
        elif any(key in obj for key in ("vertices", "faces", "points", "text_body")):
            raise ValueError(label + " geometry fields are only valid for mesh, curve or text objects.")

        clean_objects.append(clean_object)
    lights = scene.get("lights", [{"type": "AREA", "location": [4, -4, 7], "energy": 1200, "color": [1, 1, 1], "size": 5}])
    if not isinstance(lights, list) or len(lights) > MAX_LIGHTS:
        raise ValueError(f"lights must be an array with at most {MAX_LIGHTS} entries.")
    clean_lights = []
    for i, light in enumerate(lights):
        if not isinstance(light, dict) or set(light) - {"type", "location", "energy", "color", "size"}:
            raise ValueError(f"lights[{i}] has an invalid structure.")
        kind = light.get("type", "AREA")
        if kind not in LIGHT_TYPES:
            raise ValueError(f"lights[{i}].type is unsupported.")
        clean_lights.append({
            "type": kind,
            "location": _vector(light.get("location", [4, -4, 7]), f"lights[{i}].location", -100, 100),
            "energy": _number(light.get("energy", 1000), f"lights[{i}].energy", 0.1, 100_000),
            "color": _color(light.get("color", [1, 1, 1]), f"lights[{i}].color"),
            "size": _number(light.get("size", 4), f"lights[{i}].size", 0.01, 100),
        })
    camera = scene.get("camera", {})
    if not isinstance(camera, dict) or set(camera) - {"location", "rotation", "lens"}:
        raise ValueError("camera has an invalid structure.")
    clean_camera = {
        "location": _vector(camera.get("location", [8, -10, 7]), "camera.location", -200, 200),
        "rotation": _vector(camera.get("rotation", [63, 0, 38]), "camera.rotation", -360, 360),
        "lens": _number(camera.get("lens", 50), "camera.lens", 10, 200),
    }
    render = scene.get("render", {})
    if not isinstance(render, dict) or set(render) - {"resolution_x", "resolution_y", "samples"}:
        raise ValueError("render has an invalid structure.")
    clean_render = {
        "resolution_x": int(_number(render.get("resolution_x", 900), "render.resolution_x", 64, 1600)),
        "resolution_y": int(_number(render.get("resolution_y", 700), "render.resolution_y", 64, 1600)),
        "samples": int(_number(render.get("samples", 32), "render.samples", 1, 64)),
    }
    clean = {
        "name": scene["name"].strip(), "objects": clean_objects,
        "camera": clean_camera, "lights": clean_lights,
        "world_color": _color(scene.get("world_color", [0.035, 0.035, 0.045]), "world_color"),
        "render": clean_render,
    }
    encoded = json.dumps(clean, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_SCENE_BYTES:
        raise ValueError("Scene description exceeds the size limit.")
    return clean



def _run_with_progress(command, cwd, timeout, progress_file, progress_callback=None):
    """Run Blender and monitor its progress file while it executes."""
    import threading

    result = {}
    finished = threading.Event()

    def run_process():
        try:
            result["completed"] = subprocess.run(
                command,
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=False,
                check=False
            )
        except BaseException as exc:
            result["error"] = exc
        finally:
            finished.set()

    worker = threading.Thread(target=run_process, daemon=True)
    worker.start()

    last_content = None

    while not finished.wait(0.1):
        try:
            if progress_file.is_file():
                content = progress_file.read_text(encoding="utf-8")
                if content != last_content:
                    last_content = content
                    message = json.loads(content).get("message")
                    if isinstance(message, str) and progress_callback:
                        try:
                            progress_callback(message)
                        except Exception:
                            pass
        except (OSError, ValueError):
            pass

    worker.join()

    if "error" in result:
        raise result["error"]

    try:
        if progress_file.is_file():
            content = progress_file.read_text(encoding="utf-8")
            if content != last_content:
                message = json.loads(content).get("message")
                if isinstance(message, str) and progress_callback:
                    try:
                        progress_callback(message)
                    except Exception:
                        pass
    except (OSError, ValueError):
        pass

    return result["completed"]


def create_scene(scene, workspace, *, blender_executable=None, timeout_seconds=None, progress_callback=None):
    clean = validate_scene(scene)
    workspace = Path(workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    executable = Path(blender_executable or BLENDER_EXECUTABLE)
    if not executable.is_file():
        raise FileNotFoundError(f"Blender was not found at the configured location: {executable}")
    runner = Path(__file__).resolve().with_name(RUNNER_FILENAME)
    if not runner.is_file():
        raise FileNotFoundError("The trusted Blender scene runner is missing.")
    output_root = workspace / "blender"
    output_root.mkdir(parents=True, exist_ok=True)
    if not output_root.resolve().is_relative_to(workspace):
        raise ValueError("Blender output directory resolves outside Kxko's workspace.")
    output_dir = output_root / ("scene_" + uuid.uuid4().hex[:12])
    output_dir.mkdir(parents=True, exist_ok=False)
    scene_file = output_dir / "scene.json"
    result_file = output_dir / "result.json"
    blend_file = output_dir / "scene.blend"
    render_file = output_dir / "render.png"
    progress_file = output_dir / "progress.json"
    scene_file.write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")
    timeout = min(float(MAX_SCENE_SECONDS), max(0.1, float(timeout_seconds if timeout_seconds is not None else MAX_SCENE_SECONDS)))
    command = [
        str(executable), "--background", "--factory-startup",
        "--python", str(runner), "--",
        str(scene_file), str(blend_file), str(render_file), str(result_file),
        "--progress-file", str(progress_file)
    ]
    try:
        completed = _run_with_progress(
            command, output_dir, timeout, progress_file, progress_callback
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"Blender scene creation exceeded its {timeout}-second limit.") from exc
    finally:
        progress_file.unlink(missing_ok=True)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "No Blender error output.")[-4000:]
        raise RuntimeError("Blender failed to create the scene: " + detail)
    if not blend_file.is_file() or not render_file.is_file() or not result_file.is_file():
        missing = [
            str(item.name)
            for item in (blend_file, render_file, result_file)
            if not item.is_file()
        ]
        detail = (completed.stderr or completed.stdout or "No Blender output.")[-4000:]
        raise RuntimeError(
            "Blender exited without producing expected files. "
            f"Missing: {', '.join(missing)}. Blender output: {detail}"
        )
    try:
        result = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("Blender produced an invalid result report.") from exc
    return {
        "status": "created", "scene": clean["name"],
        "project_id": output_dir.name,
        "objects": len(clean["objects"]),
        "blend_file": str(blend_file.relative_to(workspace)),
        "render_file": str(render_file.relative_to(workspace)),
        "details": result.get("details", "Scene saved and rendered."),
    }


def _existing_blend_examples(root, limit=6):
    """Return a short list of real workspace .blend paths for corrective hints."""
    examples = []
    try:
        candidates = list(Path(root).glob("*.blend"))
        candidates.extend(Path(root).glob("blender/**/*.blend"))
        for item in sorted(candidates, key=lambda path: str(path).casefold()):
            if item.is_file():
                relative = str(item.relative_to(root))
                if relative not in examples:
                    examples.append(relative)
            if len(examples) >= limit:
                break
    except OSError:
        return []
    return examples


def _invalid_blend_path_message(root, relative_path, reason):
    examples = _existing_blend_examples(root)
    hint = (
        " Existing workspace .blend files: " + ", ".join(examples) + "."
        if examples else " Call list_blender_projects to discover an existing .blend path."
    )
    return (
        reason + " Received path " + repr(relative_path) + ". "
        "inspect_blender_file, blender_edit and add_blender_objects_to_file only accept "
        "an existing workspace-relative .blend file discovered with list_blender_projects; "
        "Roblox paths, object names and non-.blend files are never valid here."
        + hint
    )


def _existing_workspace_blend(relative_path, workspace):
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise ValueError(
            "A workspace-relative .blend filename is required. "
            "Call list_blender_projects to discover an exact .blend path first."
        )
    candidate = Path(relative_path)
    if candidate.is_absolute():
        raise ValueError("Use a workspace-relative .blend path returned by list_blender_projects.")
    root = Path(workspace).resolve()
    target = (root / candidate).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Blender file path escapes the approved workspace.")
    if target.suffix.casefold() != ".blend":
        raise ValueError(
            _invalid_blend_path_message(
                root, relative_path,
                "Only existing .blend files can be inspected or updated.",
            )
        )
    if not target.is_file():
        raise FileNotFoundError(
            _invalid_blend_path_message(
                root, relative_path,
                "The requested .blend file does not exist in the workspace.",
            )
        )
    return root, target


def pin_action_to_existing_project(action, project_id, workspace):
    """Pin Blender file actions to one verified existing project.

    This is an execution-boundary guard: model-supplied paths and project IDs
    are replaced with the task's already-resolved project target.
    """
    if not isinstance(action, dict):
        raise ValueError("Blender action must be an object.")
    if not isinstance(project_id, str) or not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise ValueError("A valid pinned Blender project ID is required.")
    kind = action.get("type")
    corrected = dict(action)
    if kind in {"inspect_blender_file", "add_blender_objects_to_file", "blender_edit"}:
        expected = str(Path("blender") / project_id / "scene.blend")
        # Validate that the pinned file still exists before redirecting work.
        _existing_workspace_blend(expected, workspace)
        supplied = corrected.get("path")
        if supplied != expected:
            corrected["path"] = expected
        return corrected
    if kind == "save_blender_project":
        corrected["blender_project_id"] = project_id
        return corrected
    if kind == "create_blender_scene":
        raise ValueError(
            "A Blender project is already pinned for this task. "
            "Do not create a replacement scene; continue editing " + project_id + "."
        )
    return corrected


def inspect_existing_file(relative_path, workspace, *, blender_executable=None, timeout_seconds=None):
    """Inspect an existing workspace .blend file and render a preview without saving it."""
    root, blend_file = _existing_workspace_blend(relative_path, workspace)
    executable = Path(blender_executable or BLENDER_EXECUTABLE)
    if not executable.is_file():
        raise FileNotFoundError(f"Blender was not found at: {executable}")
    runner = Path(__file__).resolve().with_name("blender_file_inspector.py")
    if not runner.is_file():
        raise FileNotFoundError("The trusted Blender file inspector is missing.")

    blender_root = root / "blender"
    blender_root.mkdir(parents=True, exist_ok=True)
    if not blender_root.resolve().is_relative_to(root):
        raise ValueError("Inspection output resolves outside the workspace.")
    token = uuid.uuid4().hex[:12]
    output_dir = blender_root / ("scene_" + token)
    output_dir.mkdir(parents=True, exist_ok=False)
    render_file = output_dir / (blend_file.stem + "_inspection_" + token + ".png")
    result_file = output_dir / (blend_file.stem + "_inspection_" + token + ".json")
    timeout = min(
        float(MAX_SCENE_SECONDS),
        max(0.1, float(timeout_seconds if timeout_seconds is not None else MAX_SCENE_SECONDS))
    )
    command = [
        str(executable), "--background", str(blend_file),
        "--python", str(runner), "--", str(render_file), str(result_file)
    ]
    completed = subprocess.run(
        command, cwd=str(root), capture_output=True, text=True,
        timeout=timeout, shell=False, check=False
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "No Blender inspection output.")[-4000:]
        raise RuntimeError("Blender file inspection failed: " + detail)
    if not result_file.is_file():
        detail = (completed.stderr or completed.stdout or "No inspection report was created.")[-2000:]
        raise RuntimeError("Blender did not produce an inspection report. " + detail)
    try:
        inspection = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise RuntimeError("Blender produced an invalid inspection report.") from error
    inspection["status"] = "inspected"
    inspection["blend_file"] = str(blend_file.relative_to(root))
    inspection["render_file"] = (
        str(render_file.relative_to(root)) if render_file.is_file() else None
    )
    inspection["inspection_file"] = str(result_file.relative_to(root))
    return inspection


def add_objects_to_file(relative_path, objects, workspace, *, blender_executable=None,
                        timeout_seconds=None, progress_callback=None):
    """Append validated geometry to an existing workspace .blend, retaining a recovery backup."""
    root, blend_file = _existing_workspace_blend(relative_path, workspace)
    if not isinstance(objects, list) or not 1 <= len(objects) <= MAX_OBJECTS:
        raise ValueError(f"objects must contain between 1 and {MAX_OBJECTS} entries.")
    clean_objects = validate_scene({
        "name": "Kxko incremental validation",
        "objects": objects,
        "camera": {},
        "lights": [],
        "render": {},
    })["objects"]

    executable = Path(blender_executable or BLENDER_EXECUTABLE)
    if not executable.is_file():
        raise FileNotFoundError(f"Blender was not found at: {executable}")
    runner = Path(__file__).resolve().with_name(RUNNER_FILENAME)
    if not runner.is_file():
        raise FileNotFoundError("The trusted Blender scene runner is missing.")

    blender_root = root / "blender"
    blender_root.mkdir(parents=True, exist_ok=True)
    if not blender_root.resolve().is_relative_to(root):
        raise ValueError("Blender output directory resolves outside the workspace.")

    token = uuid.uuid4().hex[:12]
    output_dir = blender_root / ("scene_" + token)
    output_dir.mkdir(parents=True, exist_ok=False)
    backup_file = blend_file.with_name(
        blend_file.stem + "_kxko_backup_" + token + blend_file.suffix
    )
    shutil.copy2(blend_file, backup_file)

    payload = {
        "name": "Incremental update",
        "objects": clean_objects,
        "camera": {"location": [8, -10, 7], "rotation": [63, 0, 38], "lens": 50},
        "lights": [],
        "world_color": [0.035, 0.035, 0.045],
        "render": {"resolution_x": 1200, "resolution_y": 900, "samples": 24},
    }
    scene_path = output_dir / ("update_" + token + ".json")
    render_file = output_dir / (blend_file.stem + "_updated_" + token + ".png")
    result_file = output_dir / ("update_result_" + token + ".json")
    progress_file = output_dir / ("progress_" + token + ".json")
    scene_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    timeout = min(
        float(MAX_SCENE_SECONDS),
        max(0.1, float(timeout_seconds if timeout_seconds is not None else MAX_SCENE_SECONDS))
    )
    command = [
        str(executable), "--background", str(blend_file),
        "--python", str(runner), "--",
        str(scene_path), str(blend_file), str(render_file),
        str(result_file), "append", "--progress-file", str(progress_file),
    ]
    try:
        completed = _run_with_progress(
            command, root, timeout, progress_file, progress_callback
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "No Blender update output.")[-4000:]
            raise RuntimeError("Blender failed to update the existing file: " + detail)
        if not blend_file.is_file() or not render_file.is_file() or not result_file.is_file():
            raise RuntimeError("Blender update did not produce the expected model, render and result files.")
        try:
            report = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise RuntimeError("Blender produced an invalid update report.") from error
    except Exception:
        # Keep the backup for recovery and restore the original file if the update
        # did not complete successfully.
        shutil.copy2(backup_file, blend_file)
        raise
    finally:
        scene_path.unlink(missing_ok=True)
        progress_file.unlink(missing_ok=True)

    return {
        "status": "updated",
        "blend_file": str(blend_file.relative_to(root)),
        "backup_file": str(backup_file.relative_to(root)),
        "render_file": str(render_file.relative_to(root)),
        "objects_added": len(clean_objects),
        "object_count_after_update": report.get("object_count"),
        "details": report.get("details", "Existing Blender file updated and rendered."),
    }


# ---------------- PERSISTENT BLENDER PROJECTS ----------------

PROJECT_ID_PATTERN = re.compile(r"^scene_[0-9a-f]{12}$")


def add_objects(project_id, objects, workspace, *, timeout_seconds=None, progress_callback=None):
    """Append validated geometry to an existing Kxko Blender project."""
    if not isinstance(project_id, str) or not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise ValueError("Invalid Blender project ID.")

    if not isinstance(objects, list) or not 1 <= len(objects) <= MAX_OBJECTS:
        raise ValueError(f"objects must contain between 1 and {MAX_OBJECTS} entries.")

    probe = {
        "name": "Kxko incremental validation",
        "objects": objects,
        "camera": {},
        "lights": [],
        "render": {}
    }
    clean_objects = validate_scene(probe)["objects"]

    root = Path(workspace).resolve()
    blender_root = (root / "blender").resolve()
    project_dir = (blender_root / project_id).resolve()

    if not project_dir.is_relative_to(blender_root):
        raise ValueError("Project path is outside the workspace.")

    blend_file = project_dir / "scene.blend"
    if not project_dir.is_dir() or not blend_file.is_file():
        raise FileNotFoundError("The requested Blender project does not exist.")

    executable = BLENDER_EXECUTABLE
    if not executable.is_file():
        raise FileNotFoundError(f"Blender was not found at: {executable}")

    runner = Path(__file__).resolve().with_name(RUNNER_FILENAME)
    if not runner.is_file():
        raise FileNotFoundError("The trusted Blender scene runner is missing.")

    payload = {
        "name": "Incremental update",
        "objects": clean_objects,
        "camera": {"location": [8, -10, 7], "rotation": [63, 0, 38], "lens": 50},
        "lights": [],
        "world_color": [0.035, 0.035, 0.045],
        "render": {"resolution_x": 900, "resolution_y": 700, "samples": 16}
    }

    scene_path = project_dir / ("update_" + uuid.uuid4().hex[:8] + ".json")
    render_file = project_dir / "latest_render.png"
    result_file = project_dir / "update_result.json"
    progress_file = project_dir / ("progress_" + uuid.uuid4().hex[:8] + ".json")

    scene_path.write_text(json.dumps(payload), encoding="utf-8")

    timeout = min(
        float(MAX_SCENE_SECONDS),
        max(0.1, float(timeout_seconds if timeout_seconds is not None else MAX_SCENE_SECONDS))
    )

    command = [
        str(executable), "--background", str(blend_file),
        "--python", str(runner), "--",
        str(scene_path), str(blend_file), str(render_file),
        str(result_file), "append",
        "--progress-file", str(progress_file)
    ]

    try:
        completed = _run_with_progress(
            command, project_dir, timeout, progress_file, progress_callback
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("Blender project update exceeded its time limit.") from exc
    finally:
        scene_path.unlink(missing_ok=True)
        progress_file.unlink(missing_ok=True)

    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "No Blender error output.")[-4000:]
        raise RuntimeError("Blender failed to update the project: " + detail)

    if not blend_file.is_file() or not render_file.is_file() or not result_file.is_file():
        raise RuntimeError("Blender update did not produce all expected files.")

    return {
        "status": "updated",
        "project_id": project_id,
        "objects_added": len(clean_objects),
        "blend_file": str(blend_file.relative_to(root)),
        "render_file": str(render_file.relative_to(root))
    }
