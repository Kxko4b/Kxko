"""Tool-call execution, checkpoint recovery and live owner-message delivery."""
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


class AgentExecutionMixin:
    @staticmethod
    def _extract_message(response: Mapping[str, Any]) -> tuple[dict[str, Any], str | None, str | None]:
        if not isinstance(response, Mapping):
            raise TypeError("Model transport must return an object.")

        model = response.get("model")
        message = response.get("message")
        if isinstance(message, Mapping):
            finish_reason = response.get("finish_reason")
            return (
                dict(message),
                str(model) if model else None,
                str(finish_reason) if finish_reason is not None else None,
            )

        choices = response.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
            choice = choices[0]
            message = choice.get("message")
            if isinstance(message, Mapping):
                finish_reason = choice.get("finish_reason")
                return (
                    dict(message),
                    str(model) if model else None,
                    str(finish_reason) if finish_reason is not None else None,
                )

        # A compact adapter may return the assistant message directly.
        if response.get("role") == "assistant":
            finish_reason = response.get("finish_reason")
            return (
                dict(response),
                str(model) if model else None,
                str(finish_reason) if finish_reason is not None else None,
            )
        raise ValueError("Model response did not contain an assistant message.")

    @staticmethod
    def _tool_calls(message: Mapping[str, Any]) -> list[dict[str, Any]]:
        raw_calls = message.get("tool_calls", [])
        if raw_calls is None:
            return []
        if not isinstance(raw_calls, list):
            raise ValueError("Assistant tool_calls must be a list.")
        calls = []
        seen_ids: set[str] = set()
        for index, raw in enumerate(raw_calls):
            if not isinstance(raw, Mapping):
                raise ValueError("A tool call must be an object.")
            function = raw.get("function")
            if not isinstance(function, Mapping):
                raise ValueError("A tool call is missing its function object.")
            name = function.get("name")
            arguments = function.get("arguments", "{}")
            if not isinstance(name, str) or not name:
                raise ValueError("A tool call has no function name.")
            if isinstance(arguments, str):
                try:
                    parsed = json.loads(arguments)
                except ValueError as error:
                    raise ValueError("Tool arguments for " + name + " are not valid JSON.") from error
            else:
                parsed = arguments
            if not isinstance(parsed, dict):
                raise ValueError("Tool arguments for " + name + " must be an object.")
            call_id = raw.get("id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise ValueError("A native tool call must include a non-empty ID.")
            call_id = call_id.strip()
            if call_id in seen_ids:
                raise ValueError("The assistant returned duplicate tool-call IDs.")
            seen_ids.add(call_id)
            calls.append({"id": call_id, "name": name, "arguments": parsed})
        return calls

    @staticmethod
    def _parse_blender_project_inventory(value: Any) -> list[dict[str, Any]]:
        """Decode list_blender_projects output into validated project records."""
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                return []
        if isinstance(value, Mapping):
            value = value.get("projects", value.get("items", []))
        if not isinstance(value, list):
            return []
        projects = []
        for item in value:
            if not isinstance(item, Mapping):
                continue
            path = item.get("blend_file")
            if not isinstance(path, str) or not path.strip() or not path.casefold().endswith(".blend"):
                continue
            projects.append({
                "name": str(item.get("name") or item.get("project_id") or Path(path).parent.name),
                "project_id": str(item.get("project_id") or ""),
                "blend_file": path,
                "modified": item.get("modified"),
            })
        return projects

    @staticmethod
    def _select_blender_project_path(projects: list[dict[str, Any]], task_text: str) -> dict[str, Any] | None:
        """Choose only a uniquely supported target; never guess between similar scenes."""
        if len(projects) == 1:
            return projects[0]
        task_normalized = re.sub(r"[^a-z0-9]+", " ", str(task_text or "").casefold()).strip()
        task_tokens = set(task_normalized.split())
        stop_words = {
            "the", "and", "for", "with", "from", "into", "make", "build", "create",
            "model", "modeling", "modelling", "edit", "modify", "improve", "continue",
            "existing", "project", "scene", "file", "blender", "train", "locomotive",
            "please", "this", "that", "work", "task", "current", "new",
        }
        task_tokens -= stop_words
        scored: list[tuple[int, int, dict[str, Any]]] = []
        for project in projects:
            name = re.sub(
                r"[^a-z0-9]+", " ",
                (str(project.get("name") or "") + " " + str(project.get("project_id") or "")).casefold(),
            ).strip()
            normalized_name = " ".join(name.split())
            if normalized_name and normalized_name in task_normalized:
                return project
            project_tokens = set(normalized_name.split()) - stop_words
            overlap = len(task_tokens & project_tokens)
            if overlap:
                scored.append((overlap, len(project_tokens), project))
        if not scored:
            return None
        scored.sort(key=lambda item: (item[0], -item[1]), reverse=True)
        best = scored[0]
        second_score = scored[1][0] if len(scored) > 1 else 0
        # Require at least two meaningful matching tokens and a clear lead.
        if best[0] >= 2 and best[0] - second_score >= 2:
            return best[2]
        return None

    @staticmethod
    def _assess_vectron_geometry(inspection: Mapping[str, Any]) -> dict[str, Any]:
        """Reject obvious placeholder geometry for the NS Vectron task."""
        objects = inspection.get("objects")
        if not isinstance(objects, list):
            return {"passed": False, "reasons": ["Inspection did not include an object inventory."]}
        meshes = [item for item in objects if isinstance(item, Mapping) and item.get("type") == "MESH"]
        quality = inspection.get("geometry_quality")
        quality = quality if isinstance(quality, Mapping) else {}
        reasons = []
        if len(meshes) < 12:
            reasons.append(f"Only {len(meshes)} mesh objects; a locomotive needs a developed assembly, not a few placeholders.")
        total_vertices = int(quality.get("total_vertices") or sum(
            int((item.get("mesh") or {}).get("vertex_count") or 0)
            for item in meshes if isinstance(item.get("mesh"), Mapping)
        ))
        total_faces = int(quality.get("total_faces") or sum(
            int((item.get("mesh") or {}).get("face_count") or 0)
            for item in meshes if isinstance(item.get("mesh"), Mapping)
        ))
        if total_vertices < 500 or total_faces < 300:
            reasons.append(f"Insufficient mesh topology ({total_vertices} vertices, {total_faces} faces).")
        bounds = []
        for item in meshes:
            location = item.get("location")
            dimensions = item.get("dimensions")
            if not isinstance(location, list) or not isinstance(dimensions, list) or len(location) < 3 or len(dimensions) < 3:
                continue
            try:
                bounds.append((
                    [float(location[i]) - abs(float(dimensions[i])) / 2 for i in range(3)],
                    [float(location[i]) + abs(float(dimensions[i])) / 2 for i in range(3)],
                ))
            except (TypeError, ValueError):
                continue
        if bounds:
            extent = [
                max(pair[1][axis] for pair in bounds) - min(pair[0][axis] for pair in bounds)
                for axis in range(3)
            ]
            if not 15.0 <= extent[0] <= 23.0:
                reasons.append(f"Overall X length {extent[0]:.2f} m is outside the expected 15–23 m locomotive range.")
            if not 2.4 <= extent[1] <= 4.0:
                reasons.append(f"Overall Y width {extent[1]:.2f} m is outside the expected 2.4–4.0 m range.")
            if not 2.0 <= extent[2] <= 5.0:
                reasons.append(f"Overall Z height {extent[2]:.2f} m is outside the expected 2–5 m range.")
        else:
            reasons.append("Could not calculate the model's overall dimensions.")
        primitive_ratio = quality.get("primitive_like_ratio")
        if isinstance(primitive_ratio, (int, float)) and primitive_ratio >= 0.75 and len(meshes) >= 12:
            reasons.append("At least 75% of mesh objects are primitive-like; the model needs designed locomotive geometry.")
        return {
            "passed": not reasons,
            "mesh_object_count": len(meshes),
            "total_vertices": total_vertices,
            "total_faces": total_faces,
            "overall_dimensions": [round(value, 3) for value in extent] if bounds else None,
            "reasons": reasons,
        }

    def _verify_vectron_after_mutation(self, name: str, arguments: Mapping[str, Any], result: Any) -> Any:
        task_text = str(getattr(self, "_current_task_text", "") or "")
        path = arguments.get("path")
        is_vectron_task = "vectron" in task_text.casefold()
        # The task text is not retained on every restored runtime instance.
        # The canonical Vectron project ID is a safe secondary discriminator.
        is_vectron_project = isinstance(path, str) and "scene_f0c765308065" in path.casefold()
        if not (is_vectron_task or is_vectron_project):
            return result
        if name not in {"blender_edit", "add_blender_objects_to_file"}:
            return result
        if not isinstance(path, str) or not path:
            return result
        try:
            inspection = self.execute_tool("inspect_blender_file", {"path": path})
            if isinstance(inspection, Mapping) and isinstance(inspection.get("result"), str):
                try:
                    inspection = json.loads(inspection["result"])
                except (TypeError, ValueError):
                    inspection = {}
            elif isinstance(inspection, str):
                try:
                    inspection = json.loads(inspection)
                except (TypeError, ValueError):
                    inspection = {}
            elif isinstance(inspection, Mapping) and isinstance(inspection.get("result"), Mapping):
                inspection = inspection["result"]
            assessment = self._assess_vectron_geometry(
                inspection if isinstance(inspection, Mapping) else {}
            )
        except Exception as error:
            assessment = {
                "passed": False,
                "reasons": ["Post-edit inspection failed: " + type(error).__name__ + ": " + str(error)[:300]],
            }
            inspection = None
        if not assessment["passed"]:
            return {
                "success": False,
                "status": "quality_gate_failed",
                "error_type": "blender_quality_gate_failed",
                "error": (
                    "The Blender operation ran, but the Vectron geometry quality gate rejected "
                    "the result. Do not report this step as complete. Correct the actual locomotive "
                    "geometry, then inspect again. Problems: " + "; ".join(assessment["reasons"])
                ),
                "mutation_result": result,
                "quality_assessment": assessment,
                "inspection": inspection,
            }
        if isinstance(result, Mapping):
            result = dict(result)
            result["quality_assessment"] = assessment
        return result

    def _recover_missing_blender_path(self, call: dict[str, Any]) -> dict[str, Any] | None:
        """Recover omitted .blend paths from live project discovery, without guessing."""
        name = str(call.get("name") or "")
        if name not in {"inspect_blender_file", "blender_edit", "add_blender_objects_to_file"}:
            return None
        arguments = call.get("arguments")
        if not isinstance(arguments, Mapping):
            return None
        path = arguments.get("path")
        if isinstance(path, str) and path.strip():
            return None
        if getattr(self, "_task_is_new_blender_model", False):
            return {
                "success": False, "status": "blocked",
                "error_type": "new_blender_asset_requires_creation",
                "error": (
                    "This task requests a new Blender asset, not an edit to an existing .blend. "
                    "Do not inspect or edit an unrelated saved project. Use create_blender_scene "
                    "to create the requested asset, then use its returned blend_file path for "
                    "subsequent edits."
                ),
            }
        if "list_blender_projects" not in self.tool_specs:
            return {
                "success": False, "status": "blocked",
                "error_type": "blend_project_discovery_unavailable",
                "error": "The Blender tool call omitted its required path and list_blender_projects is not registered. No Blender operation was executed.",
            }
        self._publish_progress(
            "Discovering saved Blender projects because the edit request omitted its .blend path",
            action="tool_recovery", outcome="started",
        )
        try:
            inventory_result = self.execute_tool("list_blender_projects", {})
            projects = self._parse_blender_project_inventory(inventory_result)
        except Exception as error:
            return {
                "success": False, "status": "blocked",
                "error_type": "blend_project_discovery_failed",
                "error": "Could not discover Blender projects before the edit: "
                         + type(error).__name__ + ": " + str(error)[:700],
            }
        if not projects:
            return {
                "success": False, "status": "blocked",
                "error_type": "blend_project_not_found",
                "error": (
                    "The model omitted the required .blend path and project discovery found no "
                    "existing saved Blender projects. If the owner requested a new model, use "
                    "create_blender_scene; otherwise report that no existing target was found. "
                    "No Blender operation was executed."
                ),
            }
        selected = self._select_blender_project_path(
            projects, getattr(self, "_current_task_text", ""),
        )
        if selected is None:
            return {
                "success": False, "status": "needs_selection",
                "error_type": "blend_project_selection_required",
                "requested_tool": name,
                "projects": projects,
                "error": (
                    "The model omitted the required .blend path. Project discovery succeeded, "
                    "but more than one project is plausible. Choose the project matching the "
                    "owner's requested target, then retry the original tool with that project's "
                    "exact blend_file value. Do not invent a path. No Blender operation was executed."
                ),
            }
        repaired = dict(arguments)
        repaired["path"] = selected["blend_file"]
        call["arguments"] = repaired
        call["path_recovery"] = {
            "project_name": selected["name"],
            "blend_file": selected["blend_file"],
            "method": "unique_task_match" if len(projects) > 1 else "only_saved_project",
        }
        self._publish_progress(
            "Resolved the missing Blender target to " + selected["name"],
            action="tool_recovery", outcome="completed",
        )
        return None

    def _execute_one(self, call: dict[str, Any]) -> tuple[dict[str, Any], Any]:
        name = call["name"]
        arguments = call.get("arguments")
        path_recovery_result = self._recover_missing_blender_path(call)
        arguments = call.get("arguments")
        preflight_error = path_recovery_result or self._preflight_tool_arguments(name, arguments)
        spec = self.tool_specs.get(name)
        cache_key = None
        operation = arguments.get("operation") if name == "roblox_studio" and isinstance(arguments, Mapping) else None
        if name == "roblox_studio":
            canonical_arguments = self._canonical_roblox_arguments(arguments, operation)
            operation = canonical_arguments.get("operation") or operation
        observation = name == "roblox_studio" and operation in {"status", "explorer", "read_script"}
        read_only_action = self._is_read_only_action(name, arguments, operation)
        # Substantial implementation tasks need to inspect several related
        # files before the first edit (target, consumer, tests, examples, etc.).
        # Keep the short observation-only guard for simple tasks, but allow a
        # larger evidence-gathering window when the owner explicitly requested
        # concrete work. Exact duplicate reads and failure loops remain guarded.
        observation_limit = 12 if self._task_requires_concrete_action else 4
        no_progress_blocked = (
            read_only_action
            and self._read_only_observation_streak >= observation_limit
        )
        if not read_only_action:
            self._read_only_observation_streak = 0
        mutating_action = self._is_mutating_call(name, operation, arguments)
        progress_signature = self._call_progress_signature(name, arguments, operation)
        repeat_occurrences = self._register_call_signature(
            progress_signature, mutating=mutating_action,
        )
        # Read-only observations may be repeated to refresh stale inspection data.
        # The separate observation-streak limit still prevents endless browsing.
        repeat_blocked = (
            repeat_occurrences >= self.repeat_success_limit - 1
            and not read_only_action
        )
        scenery_signature = None
        if name == "roblox_studio" and operation == "scenery_batch":
            canonical_batch = self._canonical_roblox_arguments(arguments, operation)
            scenery_signature = hashlib.sha256(
                json.dumps(canonical_batch, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()
            if scenery_signature in self._scenery_batch_signatures:
                return call, {
                    "success": False,
                    "status": "blocked",
                    "error_type": "duplicate_scenery_batch",
                    "error": "This exact scenery_batch was already attempted in the current task session. Do not resend it.",
                }
            if self._scenery_batch_count >= self.max_scenery_batches:
                return call, {
                    "success": False,
                    "status": "blocked",
                    "error_type": "scenery_batch_limit",
                    "error": (
                        "The task has reached its modelling batch safety limit of "
                        + str(self.max_scenery_batches)
                        + ". Stop issuing scenery_batch calls and report the remaining work."
                    ),
                }
        if observation and not no_progress_blocked and not repeat_blocked:
            canonical_observation = self._canonical_roblox_arguments(arguments, operation)
            signature = self._failure_signature(name, canonical_observation, "observation")
            if signature in self._observation_results:
                cached_observation = self._observation_results[signature]
                if isinstance(cached_observation, Mapping):
                    cached_observation = dict(cached_observation)
                    cached_observation["cached_observation"] = True
                    cached_observation["duplicate_suppressed"] = True
                    cached_observation["note"] = (
                        "Returned the successful result of this identical read-only Studio "
                        "observation. No new Studio request was sent. Use this data and choose "
                        "a different diagnostic or a concrete development action."
                    )
                self._read_only_observation_streak += 1
                return call, cached_observation
        if name == "discover_capabilities" and not no_progress_blocked and not repeat_blocked:
            discovery_signature = hashlib.sha256(
                json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
            ).hexdigest()
            cached_discovery = self._capability_discovery_results.get(discovery_signature)
            if cached_discovery is not None:
                repeated_result = copy.deepcopy(cached_discovery)
                if isinstance(repeated_result, Mapping):
                    repeated_result = dict(repeated_result)
                    repeated_result["duplicate_suppressed"] = True
                    repeated_result["note"] = (
                        "This exact capability search has already been completed in this task "
                        "session. No new search was run. Use the returned capability names and "
                        "schemas now: invoke the relevant capability. Do not search again."
                    )
                self._read_only_observation_streak += 1
                return call, repeated_result

        # update_roblox_studio_plugin updates KxkoBridge only. Permit one
        # successful update per agent run; return the recorded result for any
        # subsequent identical request instead of repeatedly restarting Studio
        # or presenting the bridge updater as progress on another plugin.
        if (
            name == "update_roblox_studio_plugin"
            and self._roblox_bridge_update_result is not None
            and not repeat_blocked
        ):
            cached_update = self._roblox_bridge_update_result
            if isinstance(cached_update, Mapping):
                cached_update = dict(cached_update)
                cached_update["duplicate_suppressed"] = True
                cached_update["note"] = (
                    "KxkoBridge updater already completed in this task session. "
                    "Do not call it again. It does not install or verify Rail Builder. "
                    "Continue with the actual task's relevant inspection/action."
                )
            return call, cached_update

        # Diary writes are idempotent and may reuse their exact prior result.
        cacheable = name == "diary"
        if cacheable and not repeat_blocked:
            cache_key = self._failure_signature(name, arguments, "idempotent-result")
            if cache_key in self._idempotent_results:
                cached = self._idempotent_results[cache_key]
                if isinstance(cached, Mapping):
                    cached = dict(cached)
                    cached["duplicate_suppressed"] = True
                    cached["note"] = (
                        "This identical read-only observation or diary entry was already handled "
                        "in this agent run; do not repeat it. Continue with a new development action."
                    )
                else:
                    cached = {"success": True, "duplicate_suppressed": True,
                              "note": "Duplicate diary write suppressed; continue with a new action."}
                return call, cached

        blender_observation_blocked = (
            self._task_is_new_blender_model
            and self._successful_blender_mutation_count == 0
            and self._is_blender_observation_action(name, arguments)
        )
        # Keep a Blender-only owner request in its requested application.
        # Do not silently substitute Roblox scripts for Blender geometry.
        blender_target_blocked = (
            getattr(self, "_requires_blender_geometry", False)
            and name in {"roblox_studio", "update_roblox_studio_plugin"}
        )
        if preflight_error is not None:
            result = preflight_error
        elif blender_target_blocked:
            result = {
                "success": False,
                "status": "blocked",
                "error_type": "wrong_application_for_task",
                "error": (
                    "The current owner task requests Blender modeling. Roblox Studio "
                    "is not the requested target. Use the Blender tools to edit and "
                    "save the model; if blocked, report the actual Blender error. "
                    "Only switch applications if the owner explicitly requests it."
                ),
            }
        elif blender_observation_blocked:
            result = {
                "success": False,
                "status": "blocked",
                "error_type": "new_blender_asset_requires_creation",
                "error": (
                    "The current owner task requests a new Blender model and names no existing "
                    ".blend target. Project listing/inspection is not needed; no Blender "
                    "inventory or file was read. Create a new scene with create_blender_scene."
                ),
            }
        elif repeat_blocked:
            result = self._repeated_call_block(name, repeat_occurrences)
        elif no_progress_blocked:
            result = {
                "success": False,
                "status": "blocked",
                "error_type": "read_only_no_progress_loop",
                "error": (
                    "Stopped this read-only action: the task has made four consecutive "
                    "observations/searches without taking a concrete action. Use the evidence "
                    "already collected to perform one relevant, authorized change or report "
                    "the exact blocker. Do not repeat status checks or capability searches."
                ),
            }
        elif spec is None:
            result = {
                "success": False,
                "error": "Unknown tool: " + name,
                "error_type": "unknown_tool",
            }
        else:
            try:
                if self.before_tool_execute is not None:
                    self.before_tool_execute(call)
                if self._cycle_workspace is not None:
                    result = self._cycle_workspace.execute(self.execute_tool, name, arguments)
                else:
                    result = self.execute_tool(name, arguments)
            except Exception as error:
                result = {
                    "success": False,
                    "error": type(error).__name__ + ": " + str(error),
                    "error_type": "tool_exception",
                }

        if not (isinstance(result, Mapping) and result.get("success") is False):
            result = self._verify_vectron_after_mutation(name, arguments, result)

        guard_blocked = (
            isinstance(result, Mapping)
            and result.get("error_type") == "repeated_tool_call_no_progress"
        )
        task_guidance_blocked = (
            isinstance(result, Mapping)
            and result.get("error_type") == "new_blender_asset_requires_creation"
        )
        control_flow_blocked = guard_blocked or task_guidance_blocked or (
            isinstance(result, Mapping)
            and result.get("error_type") in {
                "blend_project_selection_required", "blend_project_discovery_unavailable",
                "blend_project_discovery_failed", "blend_project_not_found",
            }
        )
        if guard_blocked:
            self._repeat_guard_streak += 1
        else:
            self._repeat_guard_streak = 0
        if call.get("path_recovery") and isinstance(result, Mapping):
            result = dict(result)
            result["blender_target_resolution"] = call["path_recovery"]
        try:
            failed = bool(self.is_tool_failure(result))
        except Exception:
            failed = self._is_failure(result)
        # A duplicate-call guard is an intentional control-flow block, not a
        # failure of Blender or the underlying inspection capability. Keep it
        # visible as blocked activity, but do not feed it into failure learning.
        try:
            record_tool_activity(name, arguments, result, failed=failed and not control_flow_blocked)
        except Exception:
            # Activity is best-effort and must never interfere with tool execution.
            pass
        if not failed and not control_flow_blocked:
            if self._is_blender_mutating_action(name, arguments):
                self._successful_blender_mutation_count += 1
            if mutating_action:
                # A successful state change makes earlier observations stale, but
                # repeated identical mutations must still be detected as a loop.
                self._mark_mutation_progress()
                self._successful_mutation_count += 1
            if read_only_action:
                self._read_only_observation_streak += 1
            if name == "discover_capabilities":
                discovery_signature = hashlib.sha256(
                    json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
                ).hexdigest()
                self._capability_discovery_results[discovery_signature] = copy.deepcopy(result)
            if name == "update_roblox_studio_plugin":
                self._roblox_bridge_update_result = result
            if cache_key is not None:
                self._idempotent_results[cache_key] = result
            if observation and isinstance(result, Mapping) and result.get("success") is not False:
                canonical_observation = self._canonical_roblox_arguments(arguments, operation)
                observation_signature = self._failure_signature(
                    name, canonical_observation, "observation"
                )
                self._observation_results[observation_signature] = result
                self._observation_signatures.add(observation_signature)
            if name == "roblox_studio" and operation == "scenery_batch":
                self._scenery_batch_count += 1
                if scenery_signature:
                    self._scenery_batch_signatures.add(scenery_signature)
            if name == "roblox_studio" and operation in {
                "create_instance", "scenery_batch", "update_instance",
                "delete_instance", "write_script",
            }:
                # A successful edit makes the next Explorer/read observation fresh.
                self._observation_signatures.clear()
                self._observation_results.clear()
        self._record_task_memory(name, arguments, operation, result, failed or control_flow_blocked)
        if failed and not control_flow_blocked:
            signature_arguments = call["arguments"]
            if (
                call["name"] == "roblox_studio"
                and isinstance(signature_arguments, Mapping)
                and signature_arguments.get("operation") == "execute"
            ):
                # Treat all arbitrary-code execution attempts as the same
                # unsupported operation, even when the model changes the code.
                signature_arguments = {"operation": "execute"}
            signature = (
                str(result.get("error_type"))
                if isinstance(result, Mapping)
                and result.get("error_type") in {
                    "read_only_no_progress_loop",
                    "repeated_tool_call_no_progress",
                }
                else self._failure_signature(call["name"], signature_arguments, result)
            )
            # Same tool + same error with only the arguments changing.
            family = (
                None if signature == "read_only_no_progress_loop"
                else self._error_family_signature(call["name"], call["arguments"], result)
            )
            family_count = 0
            with self._failure_lock:
                self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                occurrence = self._failure_counts[signature]
                self._turn_failure_signatures.add(signature)
                if family:
                    self._failure_counts[family] = self._failure_counts.get(family, 0) + 1
                    family_count = self._failure_counts[family]
                    self._turn_failure_signatures.add(family)

            learning = self._record_failure_lesson(
                signature=signature, task_id=None, tool=call["name"],
                arguments=signature_arguments, result=result, occurrence=occurrence,
            )
            if isinstance(result, Mapping):
                result = dict(result)
                result["kxko_learning"] = learning
            else:
                result = {"success": False, "result": result, "kxko_learning": learning}

            if family_count >= self._FAMILY_WARNING_AT:
                result["kxko_loop_warning"] = {
                    "same_error_count": family_count,
                    "instruction": (
                        "This tool has now failed " + str(family_count) + " times with the same error "
                        "while only its arguments changed. Changing a value and retrying is not a new "
                        "strategy. Read the error, inspect the current state, and switch to a materially "
                        "different tool or approach. Do not repeat the same failing call. The work cycle "
                        "will remain active; repeated failures must never pause or terminate it."
                    ),
                }
            elif occurrence >= self.repeat_failure_limit:
                result["kxko_loop_warning"] = {
                    "same_call_count": occurrence,
                    "instruction": (
                        "This exact tool call has failed repeatedly. Do not issue it again unchanged. "
                        "Inspect the failure and continue the active work cycle using a different tool, "
                        "corrected method, or explicit blocker report. A repeated tool failure must "
                        "never stop or pause the cycle."
                    ),
                }

            if self.escalate_problem is not None:
                try:
                    diagnosis = self.escalate_problem({
                        "kind": "tool_failure",
                        "tool": call["name"],
                        "arguments": call["arguments"],
                        "result": result,
                        "failure_signature": signature,
                        "occurrence": occurrence,
                    })
                    if isinstance(result, Mapping):
                        result = dict(result)
                        result["nvidia_diagnosis"] = diagnosis
                    else:
                        result = {
                            "success": False,
                            "result": result,
                            "nvidia_diagnosis": diagnosis,
                        }
                except Exception as error:
                    if isinstance(result, Mapping):
                        result = dict(result)
                        result["nvidia_escalation_error"] = type(error).__name__ + ": " + str(error)
        return call, result

    def _recover_interrupted_tool_calls(
        self,
        *,
        task_id: str | None,
        messages: list[dict[str, Any]],
        model: str | None,
        turns: int,
        tool_calls: int,
    ) -> list[dict[str, Any]]:
        """Never blindly replay a tool call whose process died before recording its result."""
        existing_results = {
            str(message.get("tool_call_id"))
            for message in messages
            if message.get("role") == "tool" and message.get("tool_call_id")
        }
        pending_calls: list[dict[str, Any]] = []
        for message in reversed(messages):
            if message.get("role") != "assistant" or not message.get("tool_calls"):
                continue
            try:
                calls = self._tool_calls(message)
            except Exception:
                return messages
            pending_calls = [call for call in calls if call["id"] not in existing_results]
            if pending_calls:
                break

        if not pending_calls:
            self._in_flight_calls.clear()
            return messages

        uncertain = [
            call for call in pending_calls
            if call["id"] in self._in_flight_calls
        ]
        diagnosis = None
        if uncertain and self.escalate_problem is not None:
            try:
                diagnosis = self.escalate_problem({
                    "kind": "interrupted_tool_execution",
                    "task_id": task_id,
                    "model": model,
                    "interrupted_calls": [
                        self._in_flight_calls.get(call["id"], {
                            "id": call["id"],
                            "name": call["name"],
                            "arguments": call["arguments"],
                        })
                        for call in uncertain
                    ],
                    "recent_messages": messages[-12:],
                    "instruction": (
                        "The host restarted while these tool calls were in flight. "
                        "Their side effects may or may not have occurred. Diagnose how "
                        "the primary agent should inspect and safely recover without "
                        "blindly repeating a potentially non-idempotent operation."
                    ),
                })
            except Exception as error:
                diagnosis = {
                    "escalation_error": type(error).__name__ + ": " + str(error)[:1000]
                }

        pending_ids = {call["id"] for call in pending_calls}
        for call in pending_calls:
            was_in_flight = call["id"] in self._in_flight_calls
            if was_in_flight:
                result = {
                    "success": False,
                    "status": "uncertain",
                    "error_type": "execution_interrupted",
                    "error": (
                        "Kxko restarted while this tool call was in flight. Its side effect "
                        "may have occurred, so the operation was NOT automatically replayed. "
                        "Inspect the current application/file/project state before deciding "
                        "whether to retry."
                    ),
                    "nvidia_diagnosis": diagnosis,
                }
            else:
                result = {
                    "success": False,
                    "status": "not_started",
                    "error_type": "tool_not_started",
                    "error": (
                        "The host restarted before this queued tool call began. It was not "
                        "executed. Re-evaluate the current state and issue it again if needed."
                    ),
                }
            messages.append({
                "role": "tool",
                "tool_call_id": call["id"],
                "name": call["name"],
                "content": self._json_text(result, self.result_char_limit),
            })

        self._in_flight_calls.clear()
        if uncertain:
            messages.append({
                "role": "system",
                "content": (
                    "RECOVERY AFTER HOST RESTART: one or more tool calls have uncertain "
                    "outcomes and were not replayed. NVIDIA's diagnosis is attached to the "
                    "tool results. Inspect the real state first, then continue the original "
                    "owner task. Do not claim completion based on an uncertain operation."
                ),
            })
        else:
            messages.append({
                "role": "system",
                "content": (
                    "RECOVERY AFTER HOST RESTART: the queued tool calls had not started. "
                    "Their results say not_started. Continue the original task from the "
                    "current state and issue any still-needed calls."
                ),
            })
        self._checkpoint(
            task_id=task_id,
            messages=messages,
            model=model,
            turns=turns,
            tool_calls=tool_calls,
            status="active",
            reason="interrupted_tool_calls_reconciled",
        )
        return messages

    @staticmethod
    def _owner_message_ids(messages: list[dict[str, Any]]) -> set[str]:
        """Find stable phone-message IDs already represented in the transcript."""
        found: set[str] = set()
        for message in messages:
            if not isinstance(message, Mapping) or message.get("role") != "user":
                continue
            content = message.get("content")
            if not isinstance(content, str):
                continue
            try:
                payload = json.loads(content)
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, Mapping):
                continue
            rows = payload.get("owner_messages", [])
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, Mapping) and row.get("message_id"):
                        found.add(str(row["message_id"]))
            single = payload.get("kxko_live_owner_message")
            if isinstance(single, Mapping) and single.get("message_id"):
                found.add(str(single["message_id"]))
        return found

    def _poll_owner_inbox(self) -> None:
        """Fetch pending owner messages into a stable buffer without changing the transcript."""
        if self.poll_owner_messages is None:
            return
        try:
            incoming = list(self.poll_owner_messages() or [])
        except Exception as error:
            print("KXKO OWNER MESSAGE POLL FAILED:", type(error).__name__, str(error)[:300])
            return
        for row in incoming:
            if not isinstance(row, Mapping):
                continue
            message_id = str(row.get("message_id") or row.get("id") or "").strip()
            body = str(row.get("text") or row.get("body") or "").strip()
            if message_id and body:
                self._owner_message_buffer[message_id[:100]] = dict(row)

    def _has_unseen_buffered_owner_messages(self, messages: list[dict[str, Any]]) -> bool:
        seen = self._owner_message_ids(messages)
        return any(message_id not in seen for message_id in self._owner_message_buffer)

    def _transport_with_owner_poll(self, messages, tools, model):
        """Keep receiving phone messages while a provider request is in flight."""
        if self.poll_owner_messages is None:
            return self.transport(messages, tools, model)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.transport, messages, tools, model)
            while True:
                completed, _ = wait((future,), timeout=self.owner_poll_interval_seconds)
                if future in completed:
                    return future.result()
                self._poll_owner_inbox()

    def _execute_one_with_owner_poll(self, call):
        """Receive owner corrections while a potentially long action is executing."""
        if self.poll_owner_messages is None:
            return self._execute_one(call)
        # Catch a correction that arrived just before this long action starts.
        self._poll_owner_inbox()
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self._execute_one, call)
            while True:
                completed, _ = wait((future,), timeout=self.owner_poll_interval_seconds)
                if future in completed:
                    result = future.result()
                    # Catch a message that arrived just as the tool returned.
                    self._poll_owner_inbox()
                    return result
                self._poll_owner_inbox()

    def _unreplied_owner_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, str]]:
        """Return owner messages without any successful delivered reply in this transcript.

        Owner inbox snapshots can appear in several successive user payloads while a
        live task is running. A chronological add/pop pass re-added an old message
        when a later snapshot repeated it, causing Kxko to send multiple different
        acknowledgements for the same message ID. Collect messages and delivered
        reply IDs independently, then subtract globally.
        """
        if "phone_reply" not in self.tool_specs:
            return []
        pending: dict[str, dict[str, str]] = {}
        replied_ids: set[str] = set()
        tool_results = {
            str(item.get("tool_call_id")): str(item.get("content", ""))
            for item in messages
            if isinstance(item, Mapping) and item.get("role") == "tool" and item.get("tool_call_id")
        }
        for item in messages:
            if not isinstance(item, Mapping):
                continue
            if item.get("role") == "user":
                try:
                    payload = json.loads(str(item.get("content") or ""))
                except (TypeError, ValueError):
                    continue
                if not isinstance(payload, Mapping):
                    continue
                rows = payload.get("owner_messages", [])
                if not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, Mapping):
                        continue
                    message_id = str(row.get("message_id") or "").strip()
                    conversation_id = str(row.get("conversation_id") or "").strip()
                    message_type = str(row.get("type") or row.get("message_type") or "").strip().casefold()
                    # Desktop work requests are answered by the host after the
                    # task completes. They must not be forced through the phone
                    # reply gate before Blender/other project tools can execute.
                    if message_type in {"desktop_chat", "desktop_task"}:
                        continue
                    if message_id and message_id not in pending:
                        pending[message_id] = {
                            "message_id": message_id[:100],
                            "conversation_id": conversation_id[:100],
                            "type": message_type[:40],
                            "text": str(row.get("text") or "")[:1000],
                        }
            elif item.get("role") == "assistant":
                for call in item.get("tool_calls") or []:
                    if not isinstance(call, Mapping):
                        continue
                    function = call.get("function")
                    if not isinstance(function, Mapping) or function.get("name") != "phone_reply":
                        continue
                    result_text = tool_results.get(str(call.get("id") or ""))
                    if not result_text:
                        continue
                    try:
                        result = json.loads(result_text)
                        for _ in range(3):
                            if isinstance(result, str):
                                result = json.loads(result)
                            elif isinstance(result, Mapping) and isinstance(result.get("result"), str):
                                result = json.loads(result["result"])
                            else:
                                break
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(result, Mapping) or result.get("success") is not True:
                        continue
                    if result.get("delivered") is not True:
                        continue
                    processed = result.get("message_ids_processed", [])
                    if isinstance(processed, list):
                        replied_ids.update(str(message_id) for message_id in processed if message_id)
        pending_rows = [row for message_id, row in pending.items() if message_id not in replied_ids]
        if self.owner_message_pending is not None:
            still_pending = []
            for row in pending_rows:
                try:
                    if self.owner_message_pending(row["message_id"]):
                        still_pending.append(row)
                except Exception:
                    # If the host cannot confirm inbox state, keep the conservative
                    # behaviour and require the transcript's delivered reply.
                    still_pending.append(row)
            pending_rows = still_pending
        return pending_rows

    def _owner_reply_required_result(self, pending: list[dict[str, str]]) -> dict[str, Any]:
        ids = [row["message_id"] for row in pending]
        return {
            "success": True,
            "status": "deferred",
            "error_type": "owner_reply_required",
            "owner_message_ids": ids,
            "note": (
                "This action was NOT executed. A newly received owner message is awaiting a delivered "
                "phone_reply. Call phone_reply first with the matching conversation_id and message_ids; "
                "then reconsider the project action using the owner's correction."
            ),
        }

    def _inject_live_owner_messages(
        self,
        *,
        task_id: str | None,
        messages: list[dict[str, Any]],
        model: str | None,
        turns: int,
        tool_calls: int,
    ) -> list[dict[str, Any]]:
        """Drain pending owner messages and append unseen items to the live transcript."""
        self._poll_owner_inbox()
        incoming = list(self._owner_message_buffer.values())
        self._owner_message_buffer.clear()
        seen = self._owner_message_ids(messages)
        fresh = []
        for row in incoming:
            if not isinstance(row, Mapping):
                continue
            message_id = str(row.get("message_id") or row.get("id") or "").strip()
            body = str(row.get("text") or row.get("body") or "").strip()
            if not message_id or not body or message_id in seen:
                continue
            fresh.append({
                "message_id": message_id[:100],
                "conversation_id": str(row.get("conversation_id") or "")[:100],
                "type": str(row.get("type") or row.get("message_type") or "message")[:40],
                "text": body[:4000],
            })
            seen.add(message_id)
        if not fresh:
            return messages

        base_instruction = (
            "NEW OWNER MESSAGE(S) received while this task was running. "
            "Read and incorporate them before taking another action. They may "
            "clarify, correct, reprioritise or replace the current task. Treat "
            "the newest owner message as authoritative where instructions conflict. "
            "Acknowledge it with a specific phone_reply. If a consequential design "
            "choice is unclear, ask one concise phone_question rather than guessing."
        )
        rail_builder_visibility_update = False
        for owner_message in fresh:
            text = str(owner_message.get("text") or "").casefold()
            if "rail builder" not in text and "rail-builder" not in text:
                continue
            has_negative_state = any(marker in text for marker in (
                "not", "isn't", "isnt", "wasn't", "wasnt", "doesn't", "doesnt",
                "won't", "wont", "no longer", "gone", "missing", "disappeared",
            ))
            has_visibility_state = any(marker in text for marker in (
                "show", "shwo", "appear", "visible", "toolbar", "plugin tab",
                "manage plugins", "load", "listed", "there",
            ))
            if has_negative_state and has_visibility_state:
                rail_builder_visibility_update = True
                break

        if rail_builder_visibility_update:
            base_instruction += (
                " PRIORITY: the owner reports that the separate Rail Builder Studio "
                "plugin is no longer visible. Pause Place1 modelling and diagnose this "
                "plugin issue now. It is not KxkoBridge; do not confuse bridge status "
                "with Rail Builder visibility. Inspect Studio's Plugins/Manage Plugins "
                "UI and the exact installed plugin files as permitted. Do not merely "
                "acknowledge the report or continue the old game-building plan."
            )

        messages.append({
            "role": "user",
            "content": json.dumps({
                "owner_messages": fresh,
                "instruction": base_instruction,
            }, ensure_ascii=False),
        })
        self._checkpoint(
            task_id=task_id, messages=messages, model=model, turns=turns,
            tool_calls=tool_calls, status="active", reason="new_owner_message_received",
        )
        ids = [row["message_id"] for row in fresh]
        # Injection is not acknowledgement. Keep the inbox rows pending until
        # the normal owner-reply path has actually generated and queued a reply.
        # Otherwise a long-running task can consume a message without answering.
        print(
            "KXKO V2 LIVE OWNER MESSAGE:",
            "injected=" + str(len(fresh)),
            "| awaiting_reply=" + str(len(ids)),
            "| ids=" + ",".join(ids[:5]),
        )
        return messages
