"""Task-intent, risk and tool-guidance policy for the continuous agent."""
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

# Late-bound by ``session`` after the concrete agent class is defined; methods
# in this mixin call sibling staticmethods through that class name.
ContinuousToolAgent: Any = None


class AgentPolicyMixin:
    @staticmethod
    def _task_requests_concrete_work(task: str) -> bool:
        """Recognize task wording that promises an implementation or other artifact."""
        text = str(task or "").casefold()
        action_verbs = (
            "implement", "build", "create", "develop", "write", "edit",
            "fix", "update", "modify", "generate", "construct", "make ",
        )
        return any(re.search(r"\b" + re.escape(verb.strip()) + r"\b", text) for verb in action_verbs)

    @classmethod
    def _latest_owner_instruction(cls, task: str) -> str:
        """Return the newest owner-authored instruction from a task payload."""
        source = str(task or "")
        try:
            payload = json.loads(source)
        except (TypeError, ValueError):
            return source
        if not isinstance(payload, Mapping):
            return source

        owner_messages = payload.get("owner_messages")
        if isinstance(owner_messages, list):
            for item in reversed(owner_messages):
                if isinstance(item, Mapping):
                    value = str(item.get("text") or "").strip()
                    if value:
                        return value

        # The active goal is the durable instruction Kxko is still required to
        # complete. It must not be overwritten by a later casual/status message
        # included in the rolling conversation snapshot.
        for key in ("current_goal", "owner_instruction", "instruction"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

        context = payload.get("current_context")
        if isinstance(context, Mapping):
            history = context.get("recent_phone_conversation")
            if isinstance(history, list):
                for item in reversed(history):
                    if (
                        isinstance(item, Mapping)
                        and str(item.get("speaker") or "").casefold() in {"owner", "user"}
                    ):
                        value = str(item.get("text") or "").strip()
                        if value:
                            return value
        return source

    @classmethod
    def _task_requests_new_blender_model(cls, task: str) -> bool:
        """Identify a request to create a new Blender asset, not edit a named file."""
        text = cls._latest_owner_instruction(task).casefold()
        if re.match(r"^\s*(?:how\s+(?:do|can|should)\s+i|what\s+is|why\s+(?:does|is))\b", text):
            return False
        if "blender" not in text:
            return False
        if re.search(r"\.blend\b|\bexisting\s+(?:blender\s+)?(?:file|project|model|scene)\b", text):
            return False
        if re.search(
            r"\b(?:edit|improve|modify|update|continue|refine|repair|inspect|open)\b",
            text,
        ):
            return False
        return bool(re.search(
            r"\b(?:model|modeling|modelling|build|create|generate|construct|design)\b",
            text,
        ))

    @staticmethod
    def _task_owner_texts(task: str) -> list[str]:
        """Extract only the owner's actual instruction, not the whole task payload."""
        source = str(task or "")
        try:
            payload = json.loads(source)
        except (TypeError, ValueError):
            payload = None

        owner_texts: list[str] = []
        if isinstance(payload, Mapping):
            for key in ("owner_instruction", "current_goal", "instruction"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    owner_texts.append(value)
            messages = payload.get("owner_messages")
            if isinstance(messages, list):
                owner_texts.extend(
                    str(item.get("text") or "")
                    for item in messages
                    if isinstance(item, Mapping)
                )
            context = payload.get("current_context")
            if isinstance(context, Mapping):
                history = context.get("recent_phone_conversation")
                if isinstance(history, list):
                    owner_texts.extend(
                        str(item.get("text") or "")
                        for item in history
                        if isinstance(item, Mapping)
                        and str(item.get("speaker") or "").casefold() in {"owner", "user"}
                    )
        else:
            owner_texts.append(source)
        return owner_texts

    @staticmethod
    def _task_requests_single_creative_deliverable(task: str) -> bool:
        """Detect a request for one written creative deliverable (story/poem/etc.)."""
        text = " ".join(ContinuousToolAgent._task_owner_texts(task)).casefold()
        if not text.strip():
            return False
        creative = r"(?:short\s+)?(?:story|stories|tale|poem|poetry|novel|essay|screenplay|fairy\s*tale)"
        code_before = re.compile(
            r"\b(?:python|javascript|typescript|script|html|css|game|app|website|web\s+site|"
            r"program|function|class|api|plugin|code|software|bot|mod|luau|lua|project)\b"
        )
        verb = re.compile(r"\b(?:write|draft|compose|author|create|make|produce|tell)\b")
        for match in verb.finditer(text):
            tail = text[match.end():]
            words = tail.split()
            # Allow a short object phrase ("me a german story", "a short story").
            window = " ".join(words[:7])
            hit = re.search(r"\b" + creative + r"\b", window)
            if not hit:
                continue
            before_creative = window[:hit.start()]
            if code_before.search(before_creative):
                continue
            return True
        return False

    @staticmethod
    def _task_requests_single_file_output(task: str) -> bool:
        """Detect an explicit one-file deliverable constraint in owner messages."""
        text = " ".join(ContinuousToolAgent._task_owner_texts(task)).casefold()
        patterns = (
            r"\bonly\s+(?:make|create|edit|modify|change|deliver|produce)\s+(?:exactly\s+)?one\s+file\b",
            r"\b(?:only|exactly)\s+(?:one|a\s+single)\s+(?:project\s+)?file\b",
            r"\bone\s+(?:result|output|deliverable)\s+file\b",
            r"\bone\s+file\s+(?:for|as)\s+the\s+(?:result|output|deliverable)\b",
            r"\bsingle\s+file\s+(?:only|result|output|deliverable|for\s+the\s+(?:result|output|deliverable))\b",
            r"\bother\s+files\s+(?:are\s+)?excluded\b",
            r"\bdo\s+not\s+(?:create|modify|edit)\s+(?:any\s+)?(?:other|additional)\s+files\b",
            r"\bno\s+(?:extra|additional|sidecar)\s+files\b",
        )
        return any(re.search(pattern, text) for pattern in patterns)

    @classmethod
    def _task_names_one_existing_deliverable(
        cls, task: str, *, workspace_root: Path, repo_root: Path,
    ) -> Path | None:
        """Infer a single primary file when the owner names exactly one existing file."""
        if not cls._task_requests_concrete_work(task):
            return None
        text = " ".join(cls._task_owner_texts(task))
        pattern = re.compile(
            r"(?<![\w/\\])([A-Za-z0-9_.-]+(?:[\\/][A-Za-z0-9_.-]+)*"
            r"\.(?:py|pyw|lua|luau|js|mjs|cjs|ts|tsx|jsx|java|kt|kts|cs|c|cc|cpp|h|hpp|"
            r"rb|go|rs|php|html|htm|css|scss|json|md|txt|rbxmx|rbxm|sh|ps1))",
            re.IGNORECASE,
        )
        found: set[Path] = set()
        for raw in pattern.findall(text):
            cleaned = raw.strip(".,;:()[]{}'\"`")
            if not cleaned:
                continue
            for root in (workspace_root, repo_root):
                try:
                    candidate = (root / cleaned).resolve()
                    if candidate == root or root not in candidate.parents:
                        continue
                except (OSError, RuntimeError, ValueError):
                    continue
                if candidate.is_file():
                    found.add(candidate)
        return next(iter(found)) if len(found) == 1 else None

    @staticmethod
    def _json_text(value: Any, limit: int) -> str:
        try:
            rendered = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            rendered = json.dumps({"result": str(value)}, ensure_ascii=False)
        return rendered[:limit]

    @staticmethod
    def _is_failure(result: Any) -> bool:
        if isinstance(result, BaseException):
            return True
        if isinstance(result, Mapping):
            if result.get("approval_required") is True or result.get("status") == "approval_required":
                return False
            if result.get("success") is False or result.get("ok") is False:
                return True
            if result.get("error"):
                return True
            if str(result.get("status", "")).casefold() in {"error", "failed", "failure"}:
                return True
        if isinstance(result, str):
            text = result.lstrip().casefold()
            return text.startswith((
                "action failed:", "action rejected:", "rejected:",
                "error:", "exception:", "failed:",
            ))
        return False

    @staticmethod
    def _failure_signature(name: str, arguments: Mapping[str, Any], result: Any) -> str:
        payload = {
            "tool": name,
            "arguments": arguments,
            "error": str(result)[:2000],
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _call_progress_signature(
        self, name: str, arguments: Any, operation: str | None = None,
    ) -> str:
        """Identify a concrete tool call, ignoring cosmetic wrapper differences."""
        if name == "roblox_studio":
            canonical: Any = self._canonical_roblox_arguments(arguments, operation)
        else:
            canonical = dict(arguments) if isinstance(arguments, Mapping) else arguments
        raw = json.dumps(
            {"tool": name, "arguments": canonical},
            sort_keys=True, ensure_ascii=False, default=str,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _capability_name(arguments: Any) -> str:
        """Return the nested capability selected by invoke_capability."""
        if not isinstance(arguments, Mapping):
            return ""
        return str(
            arguments.get("name")
            or arguments.get("capability")
            or arguments.get("capability_name")
            or ""
        ).strip()

    @classmethod
    def _is_blender_observation_action(cls, name: str, arguments: Any = None) -> bool:
        """Recognize read-only Blender project discovery and inspection tools."""
        if name in {"list_blender_projects", "inspect_blender_file"}:
            return True
        if name != "invoke_capability":
            return False
        capability = cls._capability_name(arguments).casefold()
        return capability in {
            "blender.list_projects", "blender.list_blender_projects",
            "blender.inspect_file", "blender.inspect_blender_file",
        }

    @classmethod
    def _is_blender_mutating_action(cls, name: str, arguments: Any = None) -> bool:
        """Recognize Blender geometry writes, including wrapped capabilities."""
        if name in {
            "create_blender_scene", "add_blender_objects",
            "add_blender_objects_to_file", "blender_edit",
        }:
            return True
        if name != "invoke_capability":
            return False
        capability = cls._capability_name(arguments).casefold()
        return capability in {
            "blender.create_scene", "blender.add_objects",
            "blender.add_objects_to_file", "blender.edit",
            "blender.blender_edit",
        }

    @classmethod
    def _is_read_only_action(
        cls, name: str, arguments: Any = None, operation: str | None = None
    ) -> bool:
        """Classify wrapped capability calls by the action they actually execute."""
        if name == "discover_capabilities":
            return True
        if cls._is_blender_observation_action(name, arguments):
            return True
        if name == "roblox_studio":
            return str(operation or "").casefold() in {"status", "explorer", "read_script"}
        if name in {
            "observe_desktop", "share_desktop_screenshot",
            "desktop.foreground_application", "list_applications",
            "list_external_files", "read_file", "read_file_range",
            "search_files", "browser_search", "browser_open",
        }:
            return True
        if name != "invoke_capability":
            return False
        capability = cls._capability_name(arguments).casefold()
        leaf = capability.rsplit(".", 1)[-1]
        return capability in {
            "workspace.search_text", "workspace.directory_tree",
            "workspace.file_metadata", "workspace.file_hash",
            "browser.extract_research_brief", "browser.summarize_research",
            "desktop.foreground_application", "list_external_files",
            "read_file", "inspect_blender_file",
        } or leaf in {
            "search_text", "directory_tree", "file_metadata", "file_hash",
            "extract_research_brief", "summarize_research",
        }

    @staticmethod
    def _is_mutating_call(
        name: str, operation: str | None = None, arguments: Any = None
    ) -> bool:
        """Return whether a successful call can change external state."""
        if name == "roblox_studio":
            return str(operation or "").casefold() in {
                "create_instance", "scenery_batch", "update_instance",
                "delete_instance", "write_script", "playtest",
            }
        if name == "invoke_capability":
            capability = ContinuousToolAgent._capability_name(arguments).casefold()
            leaf = capability.rsplit(".", 1)[-1]
            if capability == "roblox_studio":
                nested = arguments.get("arguments", {}) if isinstance(arguments, Mapping) else {}
                nested_operation = nested.get("operation") if isinstance(nested, Mapping) else None
                return ContinuousToolAgent._is_mutating_call("roblox_studio", nested_operation)
            name = leaf or capability
        if name in {"run_shell", "write_file", "patch_file", "self_edit_source", "blender_edit", "edit"}:
            return True
        prefixes = (
            "write_", "create_", "delete_", "remove_", "move_", "rename_",
            "install_", "update_", "uninstall_", "apply_", "set_", "edit_",
            "add_", "upload_", "run_", "execute_",
        )
        return name.startswith(prefixes)

    @staticmethod
    def _preflight_tool_arguments(name: str, arguments: Any) -> dict[str, Any] | None:
        """Reject malformed file/shell calls before they reach a real executor."""
        if not isinstance(arguments, Mapping):
            return {"success": False, "status": "invalid_arguments",
                    "error_type": "tool_arguments_not_object",
                    "error": "Tool arguments must be a JSON object."}

        tool_name = name
        payload: Mapping[str, Any] = arguments
        if name == "invoke_capability":
            capability = ContinuousToolAgent._capability_name(arguments).casefold()
            tool_name = capability.rsplit(".", 1)[-1]
            nested = arguments.get("arguments")
            if tool_name in {
                "read_file", "read_file_range", "search_files",
                "write_file", "edit_file", "patch_file", "run_shell",
            }:
                if not isinstance(nested, Mapping):
                    return {"success": False, "status": "invalid_arguments",
                            "error_type": "wrapped_tool_arguments_not_object",
                            "error": "invoke_capability for this action requires an arguments object."}
                payload = nested

        if tool_name in {"read_file", "read_file_range", "search_files",
                          "write_file", "edit_file", "patch_file"}:
            path = payload.get("path")
            if not isinstance(path, str) or not path.strip():
                return {"success": False, "status": "invalid_arguments",
                        "error_type": "file_path_required",
                        "error": tool_name + " requires a non-empty string path."}
            if tool_name in {"write_file", "edit_file"}:
                if "content" not in payload or not isinstance(payload.get("content"), str):
                    return {"success": False, "status": "invalid_arguments",
                            "error_type": "file_content_must_be_string",
                            "error": tool_name + " requires content as a string. No file operation was executed."}
            if tool_name == "patch_file":
                if not isinstance(payload.get("old_text"), str) or not payload.get("old_text"):
                    return {"success": False, "status": "invalid_arguments",
                            "error_type": "patch_old_text_required",
                            "error": "patch_file requires non-empty old_text. No file was changed."}
                if not isinstance(payload.get("new_text"), str):
                    return {"success": False, "status": "invalid_arguments",
                            "error_type": "patch_new_text_must_be_string",
                            "error": "patch_file requires new_text as a string. No file was changed."}
            if tool_name == "read_file_range":
                for field in ("start_line", "end_line"):
                    value = payload.get(field)
                    if isinstance(value, bool) or not isinstance(value, int):
                        return {"success": False, "status": "invalid_arguments",
                                "error_type": "line_number_required",
                                "error": "read_file_range requires integer " + field + "."}
            if tool_name == "search_files":
                query = payload.get("query")
                if not isinstance(query, str) or not query.strip():
                    return {"success": False, "status": "invalid_arguments",
                            "error_type": "search_query_required",
                            "error": "search_files requires a non-empty query."}

        if tool_name in {"inspect_blender_file", "blender_edit", "add_blender_objects_to_file"}:
            path = payload.get("path")
            if not isinstance(path, str) or not path.strip():
                return {
                    "success": False,
                    "status": "invalid_arguments",
                    "error_type": "blend_path_required",
                    "error": (
                        tool_name + " requires path to an existing workspace-relative .blend "
                        "file. Call list_blender_projects first and pass the exact discovered "
                        ".blend path; Roblox paths and object names are invalid."
                    ),
                }
            if not path.strip().casefold().endswith(".blend"):
                return {
                    "success": False,
                    "status": "invalid_arguments",
                    "error_type": "blend_path_required",
                    "error": (
                        "Only existing workspace .blend files can be inspected or updated. "
                        "Received non-.blend path " + repr(path) + " for " + tool_name + ". "
                        "Call list_blender_projects to discover the exact .blend path and "
                        "do not pass Roblox paths or object names."
                    ),
                }

        if tool_name == "run_shell":
            shell = payload.get("shell")
            # An omitted shell is normalized to PowerShell by validate_action;
            # only an explicitly supplied unsupported value is rejected here.
            if shell is not None and (
                not isinstance(shell, str)
                or shell.casefold() not in {"powershell", "cmd", "python"}
            ):
                return {"success": False, "status": "invalid_arguments",
                        "error_type": "unsupported_shell",
                        "error": "run_shell shell must be exactly powershell, cmd, or python. No command was executed."}
        return None

    def _repeated_call_block(self, name: str, occurrences: int) -> dict[str, Any]:
        return {
            "success": False,
            "status": "blocked",
            "error_type": "repeated_tool_call_no_progress",
            "tool": name,
            "repeat_count": occurrences + 1,
            "reason": (
                "NO-PROGRESS GUARD: this exact tool call has already been requested "
                + str(occurrences) + " time(s) and repeating it cannot advance the task. "
                "Use the observations already recorded to take a materially different "
                "action, change the inputs or target, or report the exact blocker. "
                "Do not repeat the same call."
            ),
        }

    @staticmethod
    def _guidance_tool_name(name: str, arguments: Any) -> str:
        """Resolve invoke_capability wrappers to their actionable leaf tool."""
        if name == "invoke_capability" and isinstance(arguments, Mapping):
            capability = ContinuousToolAgent._capability_name(arguments)
            if capability:
                return capability.rsplit(".", 1)[-1]
        return name

    @staticmethod
    def _tool_result_guidance(name: str, result: Any) -> str | None:
        """Give the next model turn concrete instructions derived from tool outcomes."""
        failed = ContinuousToolAgent._is_failure(result)
        detail = ""
        if isinstance(result, Mapping):
            detail = str(result.get("error") or result.get("message") or "")
        elif isinstance(result, str):
            detail = result[:1200]

        if name == "list_blender_projects" and not failed:
            raw_projects = result
            if isinstance(raw_projects, Mapping):
                raw_projects = raw_projects.get("projects") or raw_projects.get("result") or raw_projects.get("items")
            if isinstance(raw_projects, str):
                try:
                    raw_projects = json.loads(raw_projects)
                except (TypeError, ValueError):
                    raw_projects = []
            if isinstance(raw_projects, list):
                candidates = [
                    item for item in raw_projects
                    if isinstance(item, Mapping)
                    and item.get("blend_file")
                    and "vectron" in str(item.get("name", "")).casefold()
                ]
                ns_candidates = [
                    item for item in candidates
                    if "ns" in str(item.get("name", "")).casefold()
                ]
                # Prefer the explicitly named NS Vectron 193 759 project. The
                # generic ns_vectron_locomotive scene is a known placeholder and
                # must never outrank the already-developed 449-object project.
                def project_rank(item):
                    name = str(item.get("name", "")).casefold()
                    score = 0
                    if "vectron" in name:
                        score += 10
                    if "ns" in name:
                        score += 10
                    if "193 759" in name or "193_759" in name:
                        score += 100
                    if "ms 193 759" in name:
                        score += 50
                    if "local" in name:
                        score += 5
                    if name == "ns_vectron_locomotive":
                        score -= 100
                    return score

                selected = max(ns_candidates, key=project_rank) if ns_candidates else None
                if selected is not None:
                    return (
                        "Blender project discovery succeeded. The owner's target is the NS Siemens "
                        "Vectron, and the matching existing project is "
                        + repr(str(selected.get("name")))
                        + " at the exact workspace-relative path "
                        + repr(str(selected.get("blend_file")))
                        + ". Do NOT call list_blender_projects, list_files, git_status, or browser_search "
                        "again. Immediately call inspect_blender_file with arguments "
                        + json.dumps({"path": str(selected.get("blend_file"))}, ensure_ascii=False)
                        + ". Use that inspection to decide the next concrete Blender edit; do not send "
                        "a progress-only phone reply or claim the model is complete."
                    )
            return (
                "Blender project discovery already succeeded. Do not repeat list_blender_projects "
                "or switch to general file/Git inventory. Use the returned project names and exact "
                "blend_file paths to select the NS Vectron project, then inspect it with "
                "inspect_blender_file. If no Vectron project is present, create a new scene with "
                "create_blender_scene."
            )
        if name == "list_files":
            return (
                "Workspace file inventory is irrelevant to the owner's Blender modelling task. "
                "Do not call list_files again, with or without a path. Use the existing successful "
                "list_blender_projects result and proceed directly to inspect_blender_file or "
                "create_blender_scene."
            )
        if name == "browser_search" and not failed:
            return (
                "The reference search has returned results. Stop repeating browser_search. "
                "Use the available reference information and continue with the actual Blender "
                "project: inspect the selected .blend file, then make a concrete geometry or "
                "material change. Research is not a substitute for modelling."
            )
        if isinstance(result, Mapping) and result.get("error_type") == "new_blender_asset_requires_creation":
            return (
                "The owner asked for a NEW Blender model and did not name an existing .blend file. "
                "Do not list or inspect unrelated saved projects. Create the asset now with "
                "create_blender_scene. Build a substantive first train assembly with a coherent "
                "body, cab ends, windows, doors, bogies, wheels, and roof details; use named "
                "collections and sensible dimensions. Then extend it with add_blender_objects or "
                "blender_edit, and inspect the actual render after the geometry changes. Do not "
                "treat another inventory or inspection call as progress."
            )
        if isinstance(result, Mapping) and result.get("error_type") == "repeated_tool_call_no_progress":
            return (
                "This request was blocked by the duplicate-call guard; the underlying Blender "
                "or inspection tool did NOT fail and no new inspection was performed. Do not "
                "retry this exact call or vary cosmetic arguments. Reuse the earlier successful "
                "inspection result already present in the conversation, identify what it proves, "
                "and continue with a different useful action. If the earlier result is insufficient, "
                "choose a genuinely different supported inspection target or report the precise "
                "missing evidence."
            )
        if (
            isinstance(result, Mapping)
            and result.get("error_type") in {
                "duplicate_deliverable",
                "auxiliary_artifact_not_deliverable",
                "duplicate_file_content",
            }
        ):
            canonical = str(result.get("canonical_path") or "the existing canonical file")
            return (
                "Do not create another copy, version, notes file or status document. "
                "Edit the canonical file at " + canonical + " with edit_file, then verify "
                "the real behavior with an existing test or a one-off command. The rejected "
                "path must not be retried under another name."
            )
        if failed and name in {
            "inspect_blender_file", "blender_edit", "add_blender_objects_to_file",
            "create_blender_scene", "add_blender_objects",
        }:
            lower = detail.casefold()
            if "escapes the approved workspace" in lower or "escapes the workspace" in lower:
                return (
                    "The Blender path was rejected because it resolves outside the approved workspace. "
                    "Do not use an absolute path, parent-directory traversal, '/path/to', or a guessed "
                    "filename. Reuse the exact workspace-relative blend_file string from the successful "
                    "list_blender_projects result, character-for-character. For this task the existing "
                    "NS Vectron project is ns_vectron_locomotive; inspect that exact discovered path. "
                    "Do not create a replacement project or repeat discovery."
                )
            if "unsupported operation" in lower or "operations[" in lower:
                return (
                    "The blender_edit call was rejected: operations must be a list of operation OBJECTS, "
                    "not strings. Each item must use the key 'op' and one exact allow-listed operation. "
                    "Examples include {'op':'create_material','name':'NS Yellow','color':[1.0,0.8,0.0,1.0]} "
                    "or {'op':'add_bevel_modifier','object':'Body','width':0.03,'segments':3}. "
                    "For mesh topology edits, first use the successful inspection's actual object names "
                    "and vertex/edge/face indices; never invent indices or placeholder operation names. "
                    "Correct the arguments and make a real Blender edit."
                )
            if name == "create_blender_scene" and (
                "scene name" in lower or "objects" in lower
            ):
                return (
                    "create_blender_scene requires a scene object with a non-empty descriptive 'name' "
                    "and at least one valid object in 'objects'; an empty objects list is invalid. "
                    "Build a substantive first NS Vectron assembly using actual mesh objects with "
                    "vertices and faces, dimensions in metres, named collections, and a camera. "
                    "Do not send {'objects':[]} or omit the scene name."
                )
            if name == "add_blender_objects" and (
                "project_id" in lower or "invalid blender project id" in lower
            ):
                return (
                    "add_blender_objects requires 'project_id' to be the exact string identifier "
                    "returned by list_blender_projects, such as scene_b863e2cc28b2; it is not a number. "
                    "Use that exact NS Vectron project_id and supply a non-empty list of valid objects. "
                    "Do not guess or convert the identifier."
                )
            if name in {"inspect_blender_file", "blender_edit", "add_blender_objects_to_file"}:
                return (
                    "The Blender action failed validation and made no change. Do not retry with "
                    "placeholder paths such as '/path/to/file.blend' or 'expected/file.blend'. "
                    "Use only the exact existing workspace-relative .blend path from the successful "
                    "project inventory. For edits, use the actual supported schema and real object "
                    "names from inspection; do not invent operations or indices."
                )
        if name == "read_file" and not failed:
            return (
                "The preceding read_file call succeeded. Use the returned file contents "
                "directly in your next step; do not read the same path again. For an "
                "existing file use edit_file with both path and complete updated content. "
                "write_file is only for creating a genuinely new file."
            )
        if name in {"edit_file", "write_file"} and not failed:
            return (
                "The file change succeeded in the active cycle workspace. Do not rewrite "
                "the same file again merely to restate the change. Continue to a meaningful "
                "verification step now: run the relevant syntax/test command, inspect the "
                "result, and fix only a concrete failure. Keep the existing cycle file as "
                "the source of truth; do not create numbered duplicate versions."
            )
        if isinstance(result, Mapping) and result.get("error_type") in {
            "read_only_no_progress_loop", "repeated_tool_loop_diversion",
        }:
            return (
                "The observation loop has been stopped. Do not issue another read, list, "
                "search, status, or capability-discovery call. Use the evidence already in "
                "the conversation to make one relevant implementation change or run a "
                "meaningful test. If neither is possible, report the exact blocker."
            )
        if isinstance(result, Mapping) and result.get("error_type") == "blend_project_selection_required":
            projects = result.get("projects") or []
            choices = [
                str(item.get("name")) + " -> " + str(item.get("blend_file"))
                for item in projects if isinstance(item, Mapping)
            ]
            return (
                "The Blender tool request omitted its required path. The host already discovered "
                "these real projects: " + "; ".join(choices[:12]) + ". Select the one that matches "
                "the owner's requested model and retry the original tool with its exact blend_file. "
                "Do not call Blender with empty arguments or invent a path."
            )
        if isinstance(result, Mapping) and result.get("error_type") in {
            "blend_project_discovery_unavailable", "blend_project_discovery_failed",
            "blend_project_not_found",
        }:
            return (
                "The Blender edit was not run. Resolve the reported project-discovery blocker first. "
                "If the owner requested a new model and no existing target is required, use "
                "create_blender_scene; otherwise do not guess an existing .blend path."
            )
        if name in {"blender_edit", "add_blender_objects_to_file"} and failed:
            if "workspace-relative .blend" in detail.casefold() or "requires path" in detail.casefold():
                return (
                    name + " requires a non-empty path containing the exact workspace-relative .blend "
                    "filename. Call list_blender_projects, select the project matching the owner's "
                    "target, and retry with its exact blend_file value. Do not retry with empty args."
                )
        if name == "inspect_blender_file" and failed:
            if (
                "only existing .blend" in detail.casefold()
                or "does not exist in the workspace" in detail.casefold()
                or "workspace-relative .blend" in detail.casefold()
            ):
                return (
                    "inspect_blender_file accepts only an existing workspace-relative .blend "
                    "file. The requested target is not a .blend file in the workspace (Roblox "
                    "paths and object names are invalid here). Do not retry this path or a "
                    "cosmetic variant. Call list_blender_projects to discover the exact "
                    ".blend path, then inspect that discovered file. Reuse any earlier "
                    "inspection result already present in the conversation instead of "
                    "repeating an identical failed call."
                )
        if name == "write_file" and failed:
            if "missing fields" in detail.casefold() or "malformed write_file" in detail.casefold():
                return (
                    "The write_file call did not execute because its required fields are "
                    "incomplete. Supply BOTH path and content. If the target already exists, "
                    "use edit_file instead; do not repeat the incomplete call."
                )
            if "already exists" in detail.casefold():
                return (
                    "The target already exists. Do not retry write_file; use edit_file with "
                    "the exact path and complete updated content."
                )
        if name == "run_shell" and failed and "shell must be" in detail.casefold():
            return (
                "The shell name was rejected. Use exactly one supported canonical value: "
                "powershell, cmd, or python. Do not send a UI label or add the word console."
            )
        return None

    def _register_call_signature(
        self, signature: str, *, mutating: bool,
    ) -> int:
        """Record a call and return how many identical calls preceded it."""
        with self._failure_lock:
            occurrences = sum(
                1 for existing, _ in self._recent_call_signatures
                if existing == signature
            )
            self._recent_call_signatures.append((signature, mutating))
            if len(self._recent_call_signatures) > self.no_progress_window:
                del self._recent_call_signatures[:-self.no_progress_window]
            return occurrences

    def _mark_mutation_progress(self) -> None:
        """A successful mutation makes older read-only observations stale."""
        with self._failure_lock:
            self._recent_call_signatures = [
                entry for entry in self._recent_call_signatures if entry[1]
            ]

    def _restore_recent_call_signatures(self, messages: list[dict[str, Any]]) -> None:
        """Rebuild the no-progress window from a resumed transcript."""
        restored: list[tuple[str, bool]] = []
        for message in messages:
            if not isinstance(message, Mapping) or message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or []:
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function")
                if not isinstance(function, Mapping):
                    continue
                name = str(function.get("name") or "")
                raw_arguments = function.get("arguments", {})
                if isinstance(raw_arguments, str):
                    try:
                        arguments = json.loads(raw_arguments)
                    except (TypeError, ValueError):
                        arguments = {}
                else:
                    arguments = raw_arguments
                if not isinstance(arguments, Mapping):
                    arguments = {}
                operation = None
                if name == "roblox_studio":
                    canonical = self._canonical_roblox_arguments(arguments)
                    operation = str(canonical.get("operation") or "") or None
                mutating = self._is_mutating_call(name, operation, arguments)
                restored.append((
                    self._call_progress_signature(name, arguments, operation),
                    mutating,
                ))
                if mutating:
                    restored = [entry for entry in restored if entry[1]]
                if len(restored) > self.no_progress_window:
                    del restored[:-self.no_progress_window]
        self._recent_call_signatures = restored

    def _restore_successful_blender_mutation_count(self, messages: list[dict[str, Any]]) -> int:
        """Restore successful Blender geometry writes from a resumed transcript."""
        results = {
            str(message.get("tool_call_id")): message
            for message in messages
            if isinstance(message, Mapping)
            and message.get("role") == "tool"
            and message.get("tool_call_id")
        }
        count = 0
        for message in messages:
            if not isinstance(message, Mapping) or message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or []:
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function")
                if not isinstance(function, Mapping):
                    continue
                name = str(function.get("name") or "")
                raw_arguments = function.get("arguments", {})
                if isinstance(raw_arguments, str):
                    try:
                        arguments = json.loads(raw_arguments)
                    except (TypeError, ValueError):
                        arguments = {}
                else:
                    arguments = raw_arguments
                if not self._is_blender_mutating_action(name, arguments):
                    continue
                result_message = results.get(str(call.get("id") or ""))
                if result_message is None:
                    continue
                raw_result = result_message.get("content")
                try:
                    result = json.loads(raw_result) if isinstance(raw_result, str) else raw_result
                    for _ in range(3):
                        if isinstance(result, str):
                            result = json.loads(result)
                        elif isinstance(result, Mapping) and isinstance(result.get("result"), str):
                            result = json.loads(result["result"])
                        else:
                            break
                except (TypeError, ValueError):
                    result = raw_result
                try:
                    failed = bool(self.is_tool_failure(result))
                except Exception:
                    failed = self._is_failure(result)
                if not failed:
                    count += 1
        return count

    def _restore_read_only_observation_streak(self, messages: list[dict[str, Any]]) -> None:
        """Restore consecutive successful observations after a task resume."""
        results = {
            str(message.get("tool_call_id")): message
            for message in messages
            if isinstance(message, Mapping)
            and message.get("role") == "tool"
            and message.get("tool_call_id")
        }
        streak = 0
        for message in messages:
            if not isinstance(message, Mapping) or message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or []:
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function")
                if not isinstance(function, Mapping):
                    continue
                name = str(function.get("name") or "")
                raw_arguments = function.get("arguments", {})
                if isinstance(raw_arguments, str):
                    try:
                        call_arguments = json.loads(raw_arguments)
                    except (TypeError, ValueError):
                        call_arguments = {}
                else:
                    call_arguments = raw_arguments
                operation = (
                    call_arguments.get("operation")
                    if name == "roblox_studio" and isinstance(call_arguments, Mapping)
                    else None
                )
                if not self._is_read_only_action(name, call_arguments, operation):
                    streak = 0
                    continue
                result_message = results.get(str(call.get("id") or ""))
                if result_message is None:
                    continue
                raw = result_message.get("content")
                try:
                    parsed = json.loads(raw) if isinstance(raw, str) else raw
                except (TypeError, ValueError):
                    parsed = raw
                if isinstance(parsed, Mapping) and parsed.get("success") is False:
                    continue
                streak += 1
        self._read_only_observation_streak = min(streak, 4)

    def _has_successful_mutation_evidence(self, messages: list[dict[str, Any]]) -> bool:
        """Return whether the transcript already contains a confirmed state change."""
        results = {
            str(message.get("tool_call_id")): message.get("content")
            for message in messages
            if isinstance(message, Mapping)
            and message.get("role") == "tool"
            and message.get("tool_call_id")
        }
        for message in messages:
            if not isinstance(message, Mapping) or message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or []:
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function")
                if not isinstance(function, Mapping):
                    continue
                name = str(function.get("name") or "")
                raw_arguments = function.get("arguments", {})
                if isinstance(raw_arguments, str):
                    try:
                        arguments = json.loads(raw_arguments)
                    except (TypeError, ValueError):
                        arguments = {}
                else:
                    arguments = raw_arguments
                if not isinstance(arguments, Mapping):
                    arguments = {}
                operation = arguments.get("operation") if name == "roblox_studio" else None
                if not self._is_mutating_call(name, operation, arguments):
                    continue
                raw_result = results.get(str(call.get("id") or ""))
                if raw_result is None:
                    continue
                try:
                    result = json.loads(raw_result) if isinstance(raw_result, str) else raw_result
                except (TypeError, ValueError):
                    result = raw_result
                try:
                    failed = bool(self.is_tool_failure(result))
                except Exception:
                    failed = self._is_failure(result)
                if not failed:
                    return True
        return False

    @staticmethod
    def _error_family_signature(name: str, arguments: Any, result: Any) -> str | None:
        """Identify the same tool failing the same way regardless of its arguments.

        The exact failure signature includes the arguments, so a model that keeps
        changing one value (an ID, a number, a path) never trips the repeat limit
        even though every attempt fails for the same reason. Numbers are
        normalised so "goal 37 not found" and "goal 38 not found" are one family.
        """
        operation = ""
        if isinstance(arguments, Mapping):
            operation = str(arguments.get("operation") or "")
        if isinstance(result, Mapping):
            error_type = str(result.get("error_type") or "")
            text = str(result.get("error") or result.get("reason") or result.get("status") or "")
        else:
            error_type = ""
            text = str(result)
        text = re.sub(r"\d+", "#", text.casefold())
        text = re.sub(r"\s+", " ", text).strip()[:300]
        if not text and not error_type:
            return None
        raw = json.dumps(
            {"tool": name, "operation": operation, "error_type": error_type, "error": text},
            sort_keys=True, ensure_ascii=False,
        )
        return "family:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _canonical_roblox_arguments(arguments: Any, operation: str | None = None) -> dict[str, Any]:
        """Collapse common wrapper/alias variations before deduplication and resume checks."""
        payload = dict(arguments) if isinstance(arguments, Mapping) else {}
        # The operation selected in the top-level native tool call is authoritative.
        # Older model responses sometimes repeat an unrelated operation inside the
        # nested arguments object (for example scenery_batch + complete_status).
        # Never let that inner value silently replace the real operation.
        detected_operation = str(operation or payload.get("operation") or "") or None
        for _ in range(3):
            nested = payload.get("arguments")
            if isinstance(nested, str):
                try:
                    decoded_nested = json.loads(nested)
                except (TypeError, ValueError):
                    decoded_nested = None
                if isinstance(decoded_nested, Mapping):
                    nested = decoded_nested
            if isinstance(nested, Mapping):
                if detected_operation is None:
                    detected_operation = str(payload.get("operation") or "") or None
                payload = dict(nested)
                continue
            if detected_operation is None and payload.get("operation"):
                detected_operation = str(payload.get("operation"))
            payload.pop("operation", None)
            break
        if detected_operation == "status":
            return {"operation": "status"}
        if detected_operation == "explorer":
            root_path = payload.get("root_path") or payload.get("path") or "game"
            try:
                max_depth = max(1, min(6, int(payload.get("max_depth", 4))))
            except (TypeError, ValueError):
                max_depth = 4
            return {
                "operation": "explorer",
                "root_path": str(root_path),
                "max_depth": max_depth,
            }
        if detected_operation == "read_script":
            path = str(payload.get("path") or "")
            if path and not path.startswith("game."):
                path = "game." + path
            return {"operation": "read_script", "path": path}
        if detected_operation == "scenery_batch":
            payload.setdefault("name", "Kxko_Scenery")
            payload.setdefault("parent_path", "game.Workspace")
            return {"operation": "scenery_batch", "arguments": payload}
        if detected_operation:
            payload["operation"] = detected_operation
        return payload
