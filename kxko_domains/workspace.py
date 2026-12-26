"""Workspace path helpers, summaries and work-instruction text."""

from __future__ import annotations

import os
import re
import uuid

from pathlib import Path



def normalize_workspace_path(relative):
    """Normalize model-supplied paths to be relative to WORKSPACE exactly once."""
    candidate = Path(relative)
    if not candidate.is_absolute() and candidate.parts and candidate.parts[0].casefold() == "workspace":
        candidate = Path(*candidate.parts[1:])
    return candidate


def reject_retired_v2_path(raw_path):
    """No-op: the owner removed the retired-path restriction.

    Kept as a named hook because the executor and several call sites still
    invoke it. The Windows account's own filesystem permissions are the only
    remaining boundary.
    """
    return None


def _atomic_write_text(path: Path, content: str) -> None:
    """Replace a text file atomically without changing existing line endings."""
    temporary = path.with_name(path.name + ".kxko-tmp-" + uuid.uuid4().hex)
    try:
        with temporary.open("x", encoding="utf-8", newline="") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def summarize_workspace(files):
    if not isinstance(files, list):
        return {"file_count": 0, "notable_files": [], "blender_scene_ids": []}
    blender_ids = []
    notable = []
    for raw in files:
        if not isinstance(raw, str):
            continue
        normalized = raw.replace("\\", "/")
        parts = Path(normalized).parts
        if len(parts) >= 2 and parts[0] in {"blender", "blender_incremental_test_3ch3prdw"}:
            scene = parts[1]
            if scene.startswith("scene_") and scene not in blender_ids:
                blender_ids.append(scene)
            continue
        notable.append(normalized)
    return {
        "file_count": len(files),
        "notable_files": notable[:40],
        "blender_scene_ids": blender_ids[:20],
        "already_listed": True,
    }


def compact_memory(rows, limit=8, chars=220):
    compact = []
    for row in rows[:limit]:
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            continue
        compact.append({
            "time": row[0],
            "category": row[1],
            "content": str(row[2])[:chars],
        })
    return compact


def project_work_instruction(focus_items):
    """Balance open-ended autonomy with meaningful progress on existing work."""
    focus_lines = []
    for item in focus_items[:4]:
        task = item.get("task") or {}
        title = str(item.get("project_name") or "Existing project")
        blender_project_id = str(item.get("blender_project_id") or "").strip()
        if blender_project_id:
            title += " (Blender scene: " + blender_project_id + ")"
        task_title = str(task.get("title") or "").strip()
        if task_title:
            focus_lines.append(title + ": " + task_title)
    focus_text = (
        "Potential existing work (choose only if it is the most useful next step): "
        + "; ".join(focus_lines) + ". "
        if focus_lines else ""
    )
    return (
        "Choose the next useful action independently using your knowledge, interests, "
        "recent experience, available tools, and the owner's standing preferences. "
        + focus_text
        + "Balance exploration with revisiting and improving previous work. "
        "Treat active project tasks as context, not commands; do not create duplicate "
        "projects or duplicate plans for work that already has an active project. "
        "For an existing project task, use its exact task ID and call update_project_task "
        "with status=completed only after the requested deliverable and completion criteria "
        "have been implemented and verified. Do not mark a task complete based on a plan or "
        "an unverified claim. "
        "Use previous_evaluations and recent_actions to avoid repeating work or advice. "
        "If research has already answered a question, stop researching and make a concrete "
        "artifact or implementation step. For an existing website/diary project, prefer "
        "creating new files with write_file and updating existing text files with edit_file. "
        "Use read_file to inspect source, then edit_file to replace its complete content; "
        "write_file is only for new paths and never overwrites existing files. "
        "For Roblox Studio work, use the roblox_studio action against the live Place1 session; do not treat standalone Lua files or planning as game completion. Supported operations: status, explorer, read_script, create_instance, scenery_batch, update_instance, delete_instance, write_script, output and playtest. Build and edit the live game directly without additional approval prompts; game root and top-level services are protected from deletion. Every Lua script you write is syntax-validated first (block/end balance, repeat/until, delimiters, unterminated strings/comments); a truncated or malformed script is rejected before it reaches Studio, so write complete scripts and fix the reported problem rather than retrying the same incomplete text. Use visual critique only when the current owner request permits vision; if the owner says no vision, never capture screenshots or call local/cloud vision models, and verify geometry through operation results, Explorer and text Output instead. "
        "For serious Roblox modelling, do not settle for primitive block-outs: establish a reference-backed scale and silhouette, build named hierarchical Models, use wedges and corner wedges for architectural profiles, SpecialMesh/MeshPart assets where available, layered materials and textures, and procedural Studio scripts for repeated or curved geometry. Use scenery_batch for efficient anchored scenery chunks, and write_script for complete reusable procedural builders when geometry is too complex for a flat part list; never attempt the unsupported execute operation. Keep geometry intentional, varied, aligned and performant, avoid overlapping filler parts, and use visual QA plus Explorer/output evidence to identify and correct defects over multiple passes whenever vision is permitted. "
        "For serious Blender modelling, treat the first render as a draft rather than a finished deliverable. Use create_blender_scene for a new scene, then add coherent structured geometry in batches; use add_blender_objects and blender_edit for subsequent geometry and topology work. Plan proportions and silhouette, use custom meshes for designed forms and curves for cables, pipes, rails and trim, use topology operations and non-destructive modifiers, smooth/bevel only where physically appropriate, organise collections and object names, create deliberate UVs and material-node networks, and set a useful camera and lighting rig. Inspect existing .blend files before editing, preserve existing work, render and inspect the result, then make targeted corrections in successive passes; do not claim visual quality without render evidence. The trusted Blender tools accept structured geometry and operations, not arbitrary model-supplied Python; use their supported geometry, curve, text, topology, modifier, UV and shader capabilities instead of trying to bypass the validator. "
        "Prefer complete, coherent assets with strong proportions, clean topology, believable materials, useful detail and good presentation over raw object counts. When a job is large, split it into logical stages and continue across cycles rather than stopping at the first successful batch. "
        "Follow explicit owner instructions first and respect all tool permissions and safety limits."
    )


def clean_previous_work_goal(value, limit=220):
    """Strip repeated autonomous prefixes from a previously generated goal."""
    text = str(value or "").strip()
    prefixes = ("self-directed initiative:",)
    changed = True
    while changed:
        changed = False
        for prefix in prefixes:
            if text.casefold().startswith(prefix):
                text = text[len(prefix):].strip()
                changed = True
    parts = [
        part.strip() for part in text.split(" / ")
        if part.strip()
        and not re.fullmatch(r"(?i)kxko\s+v2\s+autonomous\s+task\s+\d+", part.strip())
    ]
    cleaned = " / ".join(parts) or text
    return cleaned[:limit]


def is_kxko_rail_builder_plugin_edit_target(action):
    """Recognize only Kxko's own installed Roblox Rail Builder plugin source.

    This exact managed plugin is part of the owner's active Roblox development
    workflow. Its source edit does not need a phone approval prompt; the normal
    edit executor still creates and verifies a rollback backup.
    """
    if not isinstance(action, dict) or action.get("type") != "edit_file":
        return False
    local_app_data = os.environ.get("LOCALAPPDATA")
    raw_path = action.get("path")
    if not local_app_data or not isinstance(raw_path, str) or not raw_path.strip():
        return False
    try:
        target = Path(os.path.expandvars(raw_path)).resolve()
        expected = (
            Path(local_app_data) / "Roblox" / "Plugins"
            / "KxkoRailBuilder.plugin.lua"
        ).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return os.path.normcase(str(target)) == os.path.normcase(str(expected))
