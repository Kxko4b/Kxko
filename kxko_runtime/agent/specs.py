"""Tool schema projection and the action-registry adapter."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
import copy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Iterable, Mapping

from ..cycle_workspace import CycleWorkspace
from ..activity import record_tool_activity
from ..work_budget import WorkBudget

from .types import ToolSpec


def _blender_vector_schema():
    return {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}


def _blender_object_schema():
    """Expose the actual Blender object contract to small local tool-call models."""
    vector = _blender_vector_schema()
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "type": {"type": "string", "enum": [
                "cube", "uv_sphere", "ico_sphere", "cylinder", "cone", "torus",
                "plane", "mesh", "curve", "text",
            ]},
            "location": vector, "rotation": vector, "dimensions": vector,
            "color": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4},
            "metallic": {"type": "number"}, "roughness": {"type": "number"},
            "smooth": {"type": "boolean"}, "bevel": {"type": "number"},
            "bevel_segments": {"type": "integer"}, "subdivision": {"type": "integer"},
            "parent": {"type": "string"}, "collection": {"type": "string"},
            "vertices": {"type": "array", "items": vector},
            "faces": {"type": "array", "items": {
                "type": "array", "items": {"type": "integer"}, "minItems": 3,
            }},
            "points": {"type": "array", "items": vector},
            "curve_type": {"type": "string", "enum": ["POLY", "BEZIER"]},
            "bevel_depth": {"type": "number"}, "bevel_resolution": {"type": "integer"},
            "curve_resolution": {"type": "integer"}, "cyclic": {"type": "boolean"},
            "text_body": {"type": "string"}, "extrude": {"type": "number"},
            "text_bevel_depth": {"type": "number"},
            "align_x": {"type": "string"}, "align_y": {"type": "string"},
        },
        "required": ["name", "type"],
        "additionalProperties": False,
    }


def _blender_scene_schema():
    vector = _blender_vector_schema()
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "objects": {"type": "array", "items": _blender_object_schema(), "minItems": 1},
            "camera": {"type": "object", "properties": {
                "location": vector, "rotation": vector, "lens": {"type": "number"},
            }, "additionalProperties": False},
            "lights": {"type": "array", "items": {"type": "object", "properties": {
                "type": {"type": "string", "enum": ["POINT", "AREA", "SUN", "SPOT"]},
                "location": vector, "energy": {"type": "number"},
                "color": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4},
                "size": {"type": "number"},
            }, "additionalProperties": False}},
            "world_color": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 4},
            "render": {"type": "object", "properties": {
                "resolution_x": {"type": "integer"}, "resolution_y": {"type": "integer"},
                "samples": {"type": "integer"},
            }, "additionalProperties": False},
        },
        "required": ["name", "objects"],
        "additionalProperties": False,
    }


def tool_specs_from_action_fields(
    action_fields: Mapping[str, Iterable[str]],
    *,
    descriptions: Mapping[str, str] | None = None,
    parallel_safe: Iterable[str] = (),
    required_fields: Mapping[str, Iterable[str]] | None = None,
) -> list[ToolSpec]:
    """Build typed native schemas from the canonical allowed/required action contracts."""
    descriptions = descriptions or {}
    required_contracts = required_fields or {}
    safe_names = set(parallel_safe)
    specs = []
    for name, raw_fields in action_fields.items():
        fields = sorted(set(raw_fields))
        required = sorted(set(required_contracts.get(name, fields)) & set(fields))
        properties: dict[str, Any] = {}
        for field in fields:
            if name == "roblox_studio" and field == "operation":
                properties[field] = {
                    "type": "string",
                    "enum": [
                        "status", "explorer", "read_script", "create_instance",
                        "scenery_batch", "update_instance", "delete_instance",
                        "write_script", "output", "playtest",
                    ],
                    "description": (
                        "Choose only a listed operation. 'execute' and arbitrary "
                        "Lua/code execution are deliberately unsupported."
                    ),
                }
            elif name == "roblox_studio" and field == "arguments":
                properties[field] = {
                    "type": "object",
                    "description": (
                        "Arguments for the selected top-level operation only; NEVER include "
                        "another 'operation' key inside this object. status and playtest take "
                        "an empty object {}. explorer takes {root_path: 'game.ServerScriptService', "
                        "max_depth: 4}. read_script takes {path: 'game.ServerScriptService.ScriptName'} "
                        "and ONLY path; root_path/max_depth belong to explorer. create_instance "
                        "takes {class_name, name, parent_path, properties}. scenery_batch takes "
                        "exactly {name: 'Kxko_Scenery', parent_path: 'game.Workspace', groups: [...]}. "
                        "Each group has a name and parts array. Never mix arguments from different "
                        "operations or place a status alias such as complete_status in this object."
                    ),
                }
            elif field in {
                "id", "task_id", "project_db_id", "x", "y", "timeout_seconds",
                "start_line", "end_line", "max_results", "max_count",
            }:
                properties[field] = {"type": "integer"}
            elif field in {"cached", "replace_all", "list"}:
                properties[field] = {"type": "boolean"}
            elif field == "files":
                properties[field] = {"type": "array", "items": {"type": "string"}}
            elif name in {"add_blender_objects", "add_blender_objects_to_file"} and field == "objects":
                properties[field] = {"type": "array", "items": _blender_object_schema(), "minItems": 1}
            elif name == "create_blender_scene" and field == "scene":
                properties[field] = _blender_scene_schema()
            elif field in {"objects", "tasks", "operations"}:
                properties[field] = {"type": "array", "items": {"type": "object"}}
            elif field in {"scene", "action", "arguments"}:
                properties[field] = {"type": "object"}
            else:
                properties[field] = {"type": "string"}
        schema = {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }
        tool_description = descriptions.get(
            name, "Perform the " + name.replace("_", " ") + " operation."
        )
        if name == "roblox_studio":
            tool_description += (
                " Supported operations are status, explorer, read_script, create_instance, "
                "scenery_batch, update_instance, delete_instance, write_script, output and playtest. "
                "Never call execute: arbitrary Lua/code execution is not supported. "
                "For scenery_batch, the root must be named Kxko_Scenery under game.Workspace; "
                "provide groups beneath that fixed root."
            )
        specs.append(ToolSpec(
            name=name,
            description=tool_description,
            parameters=schema,
            parallel_safe=name in safe_names,
            risk="sensitive" if name in {"delete_instance", "external_interaction", "request_permission"} else "normal",
        ))
    return specs


def filter_action_tools_for_task_scope(action_fields, *, active_scope=None, explicit_scope_request=False):
    """Keep the full capability set visible across task scopes.

    Task scope is planning context, not a cage: a Roblox task may require
    Windows Explorer, repository files, browser research, or another app to
    diagnose a blocker. Actual permissions remain enforced by the host
    dispatcher and each tool's own policy.
    """
    return dict(action_fields)


class ActionToolAdapter:
    """Expose legacy Kxko action handlers as native tools behind host preflight.

    A production binding should pass a preflight callback that applies the
    current task's owner-approval, Roblox/Blender scope and path policies before
    dispatch. This adapter does not invent or bypass those policies.
    """

    DEFAULT_PARALLEL_SAFE = {
        "list_files", "browser_search",
        "browser_open", "list_applications", "get_active_window",
        "observe_desktop", "list_blender_projects",
    }

    def __init__(
        self,
        *,
        action_fields: Mapping[str, Iterable[str]],
        validate_action: Callable[[dict[str, Any]], None],
        execute_action: Callable[[dict[str, Any]], Any],
        preflight: Callable[[dict[str, Any]], Any] | None = None,
        descriptions: Mapping[str, str] | None = None,
        parallel_safe: Iterable[str] | None = None,
        required_fields: Mapping[str, Iterable[str]] | None = None,
        after_execute: Callable[[Mapping[str, Any], dict[str, Any], Any], None] | None = None,
    ):
        self.validate_action = validate_action
        self.execute_action = execute_action
        self.preflight = preflight
        self.after_execute = after_execute
        safe = self.DEFAULT_PARALLEL_SAFE if parallel_safe is None else set(parallel_safe)
        self.tools = tool_specs_from_action_fields(
            action_fields,
            descriptions=descriptions,
            parallel_safe=safe,
            required_fields=required_fields,
        )

    def execute(self, name: str, arguments: dict[str, Any]) -> Any:
        if name not in {tool.name for tool in self.tools}:
            return {"success": False, "error": "Unknown tool: " + str(name)}
        if not isinstance(arguments, dict):
            return {"success": False, "error": "Tool arguments must be an object."}
        action = {"type": name, **arguments}
        # Recover a common small-model wrapper mistake without dropping geometry:
        # create_blender_scene requires {"scene": {...}}, while some local models
        # put the scene's objects directly at the top level.
        if (
            name == "create_blender_scene"
            and "scene" not in action
            and isinstance(action.get("objects"), list)
            and set(action).issubset({
                "type", "objects", "name", "camera", "lights", "world_color", "render"
            })
        ):
            action["scene"] = {
                "name": action.pop("name", "Kxko Blender Scene"),
                "objects": action.pop("objects"),
                **{
                    key: action.pop(key)
                    for key in ("camera", "lights", "world_color", "render")
                    if key in action
                },
            }
        if name == "roblox_studio":
            operation = action.get("operation")
            if operation == "execute":
                return {
                    "success": False,
                    "error_type": "unsupported_operation",
                    "error": (
                        "Roblox Studio deliberately does not expose an 'execute' operation "
                        "or arbitrary Lua/code execution. Do not retry execute. Use only the "
                        "enumerated operations. For geometry-only scenery, use scenery_batch "
                        "with name='Kxko_Scenery', parent_path='game.Workspace', and groups=[...]; "
                        "never send a code field."
                    ),
                }

            # Native tool schemas expose nested objects as JSON objects. The
            # legacy Roblox bridge contract stores arguments as a JSON string.
            raw_arguments = action.get("arguments")
            if isinstance(raw_arguments, str) and operation == "scenery_batch":
                try:
                    parsed_arguments = json.loads(raw_arguments)
                except (TypeError, ValueError):
                    parsed_arguments = None
                if isinstance(parsed_arguments, dict):
                    raw_arguments = parsed_arguments

            if raw_arguments is None:
                raw_arguments = {}
            if not isinstance(raw_arguments, dict):
                return {
                    "success": False,
                    "error_type": "roblox_argument_contract",
                    "error": (
                        "Roblox Studio 'arguments' must be an object. Put operation-specific "
                        "fields inside arguments and keep operation only at the top level."
                    ),
                }
            if "operation" in raw_arguments:
                nested_operation = raw_arguments.get("operation")
                # Some OpenRouter/free tool-call models duplicate the selected
                # operation inside the nested arguments object. If it exactly
                # matches the authoritative top-level operation, safely strip
                # that redundant field and keep the remaining operation fields.
                # A conflicting nested operation is still rejected.
                harmless_aliases = {
                    "status": {"complete_status"},
                    "playtest": {"running_playtest"},
                }
                if nested_operation == operation:
                    raw_arguments = {
                        key: value for key, value in raw_arguments.items()
                        if key != "operation"
                    }
                elif (
                    set(raw_arguments) == {"operation"}
                    and nested_operation in harmless_aliases.get(operation, set())
                ):
                    raw_arguments = {}
                else:
                    return {
                        "success": False,
                        "error_type": "roblox_argument_contract",
                        "error": (
                            "The nested Roblox operation conflicts with or does not match "
                            "the top-level operation. Remove the nested operation key and "
                            "provide only the selected operation's fields."
                        ),
                    }
            if (
                operation == "read_script"
                and "path" not in raw_arguments
                and ("root_path" in raw_arguments or "max_depth" in raw_arguments)
            ):
                return {
                    "success": False,
                    "error_type": "roblox_argument_contract",
                    "error": (
                        "These are Explorer arguments, not read_script arguments. "
                        "If you intend to inspect a hierarchy, call roblox_studio with "
                        "operation='explorer' and arguments={root_path, max_depth}. "
                        "If you intend to read a script, call operation='read_script' "
                        "with arguments={path: 'game.Service.ScriptName'}."
                    ),
                }

            if isinstance(raw_arguments, dict):
                # Models inconsistently wrap scenery arguments in payload/data/
                # params/input or repeat the operation one level too deep. Unwrap
                # only known single-key envelopes; never discard arbitrary fields.
                if operation == "scenery_batch":
                    for _ in range(5):
                        if (
                            len(raw_arguments) == 1
                            and next(iter(raw_arguments), None) in {
                                "arguments", "payload", "data", "params", "input", "request"
                            }
                        ):
                            nested = next(iter(raw_arguments.values()))
                            if isinstance(nested, str):
                                try:
                                    nested = json.loads(nested)
                                except (TypeError, ValueError):
                                    nested = None
                            if isinstance(nested, dict):
                                raw_arguments = nested
                                continue
                        if raw_arguments.get("operation") == "scenery_batch":
                            raw_arguments = {
                                key: value for key, value in raw_arguments.items()
                                if key != "operation"
                            }
                            continue
                        break

                    # The only scenery root is game.Workspace.Kxko_Scenery.
                    # Models sometimes describe that root as a child of itself;
                    # accept the exact alias and canonicalize it. Preserve all
                    # geometry groups and leave unexpected keys for strict
                    # bridge validation rather than silently dropping them.
                    parent_path = raw_arguments.get("parent_path")
                    accepted_roots = {
                        None, "", "game.Workspace", "Workspace",
                        "game.Workspace.Kxko_Scenery", "Workspace.Kxko_Scenery",
                    }
                    if parent_path in accepted_roots:
                        raw_arguments = {
                            **raw_arguments,
                            "name": "Kxko_Scenery",
                            "parent_path": "game.Workspace",
                        }

                action["arguments"] = json.dumps(
                    raw_arguments, ensure_ascii=False
                )
        decision_metadata: dict[str, Any] = {}
        if self.preflight is not None:
            decision = self.preflight(action)
            if isinstance(decision, Mapping):
                decision_metadata = dict(decision)
                if decision.get("approval_required") is True or decision.get("status") == "approval_required":
                    return dict(decision)
                if decision.get("proceed") is False:
                    return {
                        "success": False,
                        "error": str(decision.get("reason") or "Host preflight could not authorize this operation."),
                        "error_type": "host_preflight",
                    }
                replacement = decision.get("action")
                if isinstance(replacement, dict):
                    action = replacement
        self.validate_action(action)
        result = self.execute_action(action)
        # A claimed one-time automatic permission must be audited only after the
        # exact protected operation has returned. Never raise from this hook:
        # doing so could make the model retry an operation that already ran.
        if self.after_execute is not None and decision_metadata:
            try:
                self.after_execute(decision_metadata, action, result)
            except Exception as error:
                print(
                    "KXKO TOOL POST-EXECUTION HOOK FAILED:",
                    type(error).__name__,
                    str(error)[:240],
                )
        return result
