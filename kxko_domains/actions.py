"""Action-result classification, coercion and colour normalisation."""

from __future__ import annotations

import json
import re
import hashlib

from kxko_runtime.actions import ACTION_FIELDS, ACTION_REQUIRED_FIELDS, DANGEROUS_ACTION_FIELDS



def _action_payload_failed(payload):
    if not isinstance(payload, dict):
        return False
    if payload.get("success") is False:
        return True
    if payload.get("scenery_batch_blocked") is True:
        return True
    # Roblox output/playtest calls can succeed as bridge transports while
    # reporting Lua/plugin errors inside the returned result envelope.
    try:
        if int(payload.get("errors", 0) or 0) > 0:
            return True
    except (TypeError, ValueError):
        pass
    nested = payload.get("result")
    if isinstance(nested, dict) and _action_payload_failed(nested):
        return True
    return False


def action_result_failed(result):
    if isinstance(result, dict):
        return _action_payload_failed(result)
    if not isinstance(result, str):
        return False

    normalized = result.lstrip()
    # Some tools serialize result envelopes as JSON text. Treat embedded
    # Studio/plugin errors as failures even when the bridge itself returned 200.
    if normalized.startswith("{"):
        try:
            payload = json.loads(normalized)
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict) and _action_payload_failed(payload):
            return True

    failure_prefixes = (
        "Action failed:",
        "Action rejected:",
        "Rejected:",
        "File does not exist.",
        "Directory does not exist.",
        "File exceeds reading limit.",
        "Active goal not found.",
        "Project not found.",
        "Application not found in the Start Menu.",
        "Unsupported application action.",
        "Launch failed",
        "Refused:",
        "Dry run:",
        "Project task not found.",
        "Project plan not found.",
        "Completion blocked:",
        "Goal completion blocked:",
        "Goal completion rejected:",
        "git_branch requires",
        "Project task completion blocked:",
    )
    return normalized.startswith(failure_prefixes)


def action_result_payload(result):
    """Return a structured action result, including JSON envelopes serialized by tool adapters."""
    if isinstance(result, dict):
        return result
    if isinstance(result, str):
        normalized = result.strip()
        if normalized.startswith("{"):
            try:
                payload = json.loads(normalized)
            except (TypeError, ValueError):
                return None
            return payload if isinstance(payload, dict) else None
    return None


def is_read_only_action(action):
    """Return whether an action is read-only without interpreting its arguments payload."""
    if not isinstance(action, dict):
        return False

    kind = action.get("type")
    if kind in {"list_files", "read_file", "search_files"}:
        return True
    if kind != "roblox_studio":
        return False

    # Roblox operation is a top-level action field. The arguments value is
    # commonly a JSON string containing operation-specific parameters.
    operation = action.get("operation")
    return isinstance(operation, str) and operation.casefold() in {
        "status", "explorer", "read_script",
    }


def action_failure_signature(action):
    canonical = json.dumps(action, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_roblox_color_value(value):
    """Convert common model colour formats into values accepted by the Studio bridge."""
    named = {
        "red": "#FF0000", "green": "#008000", "blue": "#0000FF",
        "white": "#FFFFFF", "black": "#000000", "yellow": "#FFFF00",
        "orange": "#FFA500", "purple": "#800080", "pink": "#FFC0CB",
        "grey": "#808080", "gray": "#808080", "brown": "#A52A2A",
        "cyan": "#00FFFF", "magenta": "#FF00FF", "lime": "#00FF00",
        "navy": "#000080", "silver": "#C0C0C0", "maroon": "#800000",
    }
    if isinstance(value, str):
        text = value.strip()
        if text.casefold() in named:
            return named[text.casefold()]
        rgb = re.fullmatch(
            r"rgb\s*\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)",
            text,
            flags=re.IGNORECASE,
        )
        if rgb:
            channels = [max(0, min(255, int(part))) for part in rgb.groups()]
            return "#" + "".join(f"{part:02X}" for part in channels)
        return value
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            channels = [float(part) for part in value]
            if any(part > 1 for part in channels):
                channels = [max(0, min(255, part)) / 255 for part in channels]
            return channels
        except (TypeError, ValueError):
            return value
    if isinstance(value, dict):
        keys = (
            ("r", "g", "b") if all(key in value for key in ("r", "g", "b"))
            else ("R", "G", "B")
        )
        if all(key in value for key in keys):
            try:
                channels = [float(value[key]) for key in keys]
                if any(part > 1 for part in channels):
                    channels = [max(0, min(255, part)) / 255 for part in channels]
                return dict(zip(("r", "g", "b"), channels))
            except (TypeError, ValueError):
                return value
    return value


def coerce_roblox_color_arguments(action):
    if not isinstance(action, dict) or action.get("type") != "roblox_studio":
        return action
    if action.get("operation") not in {"create_instance", "update_instance"}:
        return action
    raw = action.get("arguments", "{}")
    try:
        args = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        return action
    properties = args.get("properties")
    if isinstance(properties, dict):
        for key in (
            "Color", "TextColor3", "ImageColor3", "BackgroundColor3",
            "BorderColor3", "TextStrokeColor3",
        ):
            if key in properties:
                properties[key] = normalize_roblox_color_value(properties[key])
        action["arguments"] = json.dumps(args, separators=(",", ":"), ensure_ascii=False)
    return action


def coerce_model_action(action):
    """Drop harmless extra keys and coerce numeric strings so a small model can act."""
    if not isinstance(action, dict):
        return action
    kind = action.get("type")
    if not isinstance(kind, str) or kind not in ACTION_FIELDS:
        return action
    extra = set(action) - ACTION_FIELDS[kind] - {"type"}
    if extra & DANGEROUS_ACTION_FIELDS:
        return action
    coerced = {"type": kind}
    for field in ACTION_FIELDS[kind]:
        if field not in action:
            continue
        value = action[field]
        if field in {"id", "task_id", "project_db_id", "x", "y"} and isinstance(value, str):
            text = value.strip()
            if text.isdigit():
                value = int(text)
        coerced[field] = value

    if kind == "roblox_studio":
        coerced = coerce_roblox_color_arguments(coerced)

    # Task status is managed by the project database, not accepted as model
    # input during plan creation. Strip harmless status/metadata keys from
    # nested task objects rather than rejecting an otherwise valid plan.
    if kind == "create_project_plan" and isinstance(coerced.get("tasks"), list):
        coerced["tasks"] = [
            {key: task[key] for key in ("title", "description") if key in task}
            if isinstance(task, dict) else task
            for task in coerced["tasks"]
        ]
    return coerced
