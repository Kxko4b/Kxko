"""Action contract registry for Kxko.

Defines the canonical set of action types and their allowed/required fields,
plus the set of dangerous fields that must never be silently dropped during
model-action coercion.  Kept in a dedicated module so the action surface can be
audited and extended without touching the 600 KB host entry point.
"""

from __future__ import annotations

#: All fields allowed per action type (required + optional).  The ``"type"``
#: key is added by validators and is not listed here.
ACTION_FIELDS: dict[str, set[str]] = {
    "write_file": {"path", "content"},
    "edit_file": {"path", "content"},
    "patch_file": {"path", "old_text", "new_text", "replace_all"},
    "read_file_range": {"path", "start_line", "end_line"},
    "search_files": {"path", "query", "file_pattern", "max_results"},
    "preview_website": set(),
    "read_file": {"path"},
    "list_external_files": {"path", "pattern"},
    "list_files": set(),
    "diary": {"content"},
    "create_goal": {"description"},
    "update_goal": {"id", "description"},
    "complete_goal": {"id"},
    "register_project": {"name", "description"},
    "create_project_plan": {
        "name", "description", "completion_criteria", "tasks"
    },
    "update_project_task": {"task_id", "status", "result"},
    "save_blender_project": {
        "project_db_id", "blender_project_id"
    },
    "update_project": {"id", "status"},
    "browser_search": {"query"},
    "browser_open": {"url"},
    "list_applications": set(),
    "open_application": {"name", "reason"},
    "get_active_window": set(),
    "observe_desktop": set(),
    "request_permission": {"action", "summary", "reason"},
    "external_interaction": {"kind", "service", "recipient", "message", "purpose"},
    "create_blender_scene": {"scene"},
    "add_blender_objects": {"project_id", "objects"},
    "inspect_blender_file": {"path"},
    "add_blender_objects_to_file": {"path", "objects"},
    "blender_edit": {"path", "operations"},
    "list_blender_projects": set(),
    "roblox_studio": {"operation", "arguments"},
    "run_shell": {"command", "shell", "cwd", "timeout_seconds"},
    "share_desktop_screenshot": {"title", "description"},
    "git_status": {"path"},
    "git_diff": {"path", "cached"},
    "git_log": {"path", "max_count"},
    "git_branch": {"list", "name"},
    "git_add": {"files"},
    "git_commit": {"message", "files"},
}

#: Required subset of ACTION_FIELDS per action type.  Fields in
#: ACTION_FIELDS but not here are optional (callers must supply defaults).
ACTION_REQUIRED_FIELDS: dict[str, set[str]] = {
    "write_file": {"path", "content"},
    "edit_file": {"path", "content"},
    "patch_file": {"path", "old_text", "new_text", "replace_all"},
    "read_file_range": {"path", "start_line", "end_line"},
    "search_files": {"path", "query", "file_pattern", "max_results"},
    "preview_website": set(),
    "read_file": {"path"},
    "list_external_files": {"path", "pattern"},
    "list_files": set(),
    "diary": {"content"},
    "create_goal": {"description"},
    "update_goal": {"id", "description"},
    "complete_goal": {"id"},
    "register_project": {"name", "description"},
    "create_project_plan": {
        "name", "description", "completion_criteria", "tasks"
    },
    "update_project_task": {"task_id", "status", "result"},
    "save_blender_project": {
        "project_db_id", "blender_project_id"
    },
    "update_project": {"id", "status"},
    "browser_search": {"query"},
    "browser_open": {"url"},
    "list_applications": set(),
    "open_application": {"name", "reason"},
    "get_active_window": set(),
    "observe_desktop": set(),
    "request_permission": {"action", "summary", "reason"},
    "external_interaction": {"kind", "service", "recipient", "message", "purpose"},
    "create_blender_scene": {"scene"},
    "add_blender_objects": {"project_id", "objects"},
    "inspect_blender_file": {"path"},
    "add_blender_objects_to_file": {"path", "objects"},
    "blender_edit": {"path", "operations"},
    "list_blender_projects": set(),
    "roblox_studio": {"operation", "arguments"},
    "run_shell": {"command", "shell", "cwd", "timeout_seconds"},
    "share_desktop_screenshot": {"title", "description"},
    "git_status": set(),
    "git_diff": {"path"},
    "git_log": {"path"},
    "git_branch": set(),
    "git_add": {"files"},
    "git_commit": {"message", "files"},
}

#: Fields that must never be silently stripped by coerce_model_action.  If a
#: model supplies one of these, the action is returned unchanged so the caller
#: can reject or handle it explicitly instead of silently losing a permission
#: or security-relevant key.
DANGEROUS_ACTION_FIELDS: set[str] = {
    "permission", "permissions", "allow", "approved", "approved_path",
    "bypass", "role", "secret", "endpoint",
}

__all__ = ["ACTION_FIELDS", "ACTION_REQUIRED_FIELDS", "DANGEROUS_ACTION_FIELDS"]
