"""Continuous hosted-model tool-use runtime.

The model owns planning and action selection. This module only transports turns,
executes registered tools, records observations, and returns those observations
to the same conversation. It deliberately has no autonomous planning loop.
"""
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

from .cycle_workspace import CycleWorkspace
from .activity import record_tool_activity
from .work_budget import WorkBudget


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    parallel_safe: bool = False
    risk: str = "normal"

    def as_api_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class AgentResult:
    status: str
    content: str
    model: str | None
    turns: int
    tool_calls: int
    messages: list[dict[str, Any]]
    reason: str | None = None


class ContinuousToolAgent:
    """Run one task as one model conversation with as many tool turns as needed.

    There is no small fixed action-cycle count. The large call/turn ceilings and
    wall clock are emergency runaway guards, not a workflow step budget.
    """

    # Repeated failures are a strategy-change signal, never a reason to end the
    # owner-requested work cycle. Warn, clear the local streak and keep working.
    _FAMILY_WARNING_AT = 3
    _FAMILY_RESET_AT = 6

    def __init__(
        self,
        *,
        transport: Callable[[list[dict[str, Any]], list[dict[str, Any]], str | None], Mapping[str, Any]],
        tools: Iterable[ToolSpec],
        execute_tool: Callable[[str, dict[str, Any]], Any],
        escalate_problem: Callable[[dict[str, Any]], Any] | None = None,
        checkpoint: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        resource_check: Callable[[], Any] | None = None,
        verify_completion: Callable[[list[dict[str, Any]], str], Any] | None = None,
        is_tool_failure: Callable[[Any], bool] | None = None,
        before_tool_execute: Callable[[dict[str, Any]], None] | None = None,
        poll_owner_messages: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
        acknowledge_owner_messages: Callable[[Iterable[str]], Any] | None = None,
        owner_poll_interval_seconds: float = 3.0,
        max_parallel_tools: int = 4,
        max_scenery_batches: int = 24,
        max_tool_calls: int | None = None,
        max_turns: int | None = None,
        max_elapsed_seconds: float | None = None,
        repeat_failure_limit: int = 2,
        repeat_success_limit: int = 3,
        no_progress_window: int = 24,
        result_char_limit: int = 30000,
        max_conversation_messages: int = 180,
        keep_recent_messages: int = 120,
        max_conversation_chars: int = 160000,
        learning_memory_path: str | None = None,
        work_budget: WorkBudget | None = None,
        work_budget_nudge_limit: int = 3,
    ):
        self.transport = transport
        self.tool_specs = {tool.name: tool for tool in tools}
        self.execute_tool = execute_tool
        self._cycle_workspace: CycleWorkspace | None = None
        self.escalate_problem = escalate_problem
        self.checkpoint = checkpoint
        self.should_stop = should_stop or (lambda: False)
        self.resource_check = resource_check
        self.verify_completion = verify_completion
        self.is_tool_failure = is_tool_failure or self._is_failure
        self.before_tool_execute = before_tool_execute
        self.poll_owner_messages = poll_owner_messages
        self.acknowledge_owner_messages = acknowledge_owner_messages
        self.owner_poll_interval_seconds = max(0.25, min(15.0, float(owner_poll_interval_seconds)))
        self._owner_message_buffer: dict[str, Mapping[str, Any]] = {}
        self.max_parallel_tools = max(1, min(16, int(max_parallel_tools)))
        self.max_scenery_batches = max(1, min(24, int(max_scenery_batches)))
        self.max_tool_calls = None if max_tool_calls is None else max(1, int(max_tool_calls))
        self.max_turns = None if max_turns is None else max(1, int(max_turns))
        self.max_elapsed_seconds = None if max_elapsed_seconds is None else max(1.0, float(max_elapsed_seconds))
        self.repeat_failure_limit = max(1, int(repeat_failure_limit))
        self.repeat_success_limit = max(2, int(repeat_success_limit))
        self.no_progress_window = max(self.repeat_success_limit, min(32, int(no_progress_window)))
        self.result_char_limit = max(1000, int(result_char_limit))
        self.max_conversation_messages = max(20, int(max_conversation_messages))
        self.keep_recent_messages = max(10, min(self.max_conversation_messages - 4, int(keep_recent_messages)))
        self.max_conversation_chars = max(20000, int(max_conversation_chars))
        # An owner may require sustained work ("work on this for three hours").
        # The budget is durable and refuses early completion until it elapses.
        self.work_budget = work_budget
        self.work_budget_nudge_limit = max(1, min(50, int(work_budget_nudge_limit)))
        self._premature_completion_nudges = 0
        self._failure_counts: dict[str, int] = {}
        # Signatures that failed during the CURRENT model turn. Failure counts
        # survive a pause/resume, so the repeat check must only look at what was
        # attempted this turn; otherwise a resumed task re-pauses right after any
        # tool batch, even a successful one, because of its old counts.
        self._turn_failure_signatures: set[str] = set()
        state_root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoSync"
        self.learning_memory_path = Path(learning_memory_path) if learning_memory_path else state_root / "failure_lessons.jsonl"
        self.learning_memory_path.parent.mkdir(parents=True, exist_ok=True)
        # Stop observation-only loops before they consume the whole overnight run.
        self._read_only_observation_streak = 0
        # Consecutive calls blocked by the exact-duplicate guard. Guard blocks
        # are control-flow signals (not tool failures), but a model that keeps
        # issuing the same blocked call without doing any new work must not spin
        # forever or flood the activity journal.
        self._repeat_guard_streak = 0
        self._unverified_final_streak = 0
        self._task_requires_concrete_action = False
        self._task_is_new_blender_model = False
        self._successful_blender_mutation_count = 0
        self._no_progress_completion_nudges = 0
        self._concrete_progress_nudges = 0
        self._requires_deliverable_change = False
        self._successful_mutation_count = 0
        # Track recent call signatures so a model cannot repeat the same successful
        # observation or mutation forever without making progress. Entries are
        # (signature, mutating) tuples; a new mutation drops older read-only entries.
        self._recent_call_signatures: list[tuple[str, bool]] = []
        # Suppress duplicate diary writes and cache identical read-only Roblox
        # observations within a run. Invalidate Roblox observations after edits.
        self._idempotent_results: dict[str, Any] = {}
        # The Studio plugin updater only installs/updates KxkoBridge. It is
        # not a general Roblox plugin manager, and repeating it cannot repair
        # unrelated plugins or advance a game-development task.
        self._roblox_bridge_update_result: Any | None = None
        # Capability discovery is read-only. Cache each exact search per run so
        # repeated model requests receive the same catalogue without rerunning
        # discovery; the result explicitly tells the model to invoke a tool.
        self._capability_discovery_results: dict[str, Any] = {}
        # Cache successful read-only Roblox observations so repeated model
        # requests receive the actual prior data instead of a synthetic failure.
        self._observation_results: dict[str, Any] = {}
        self._observation_signatures: set[str] = set()
        # Permit staged modelling, while rejecting exact duplicate batches and runaway churn.
        self._scenery_batch_count = 0
        self._scenery_batch_signatures: set[str] = set()
        self._in_flight_calls: dict[str, dict[str, Any]] = {}
        self._failure_lock = __import__("threading").Lock()
        self._total_tool_calls = 0
        # Durable, bounded working memory. It records what this task has already
        # inspected, built, or had blocked so the model does not rediscover the
        # same facts after context compaction or in a later cycle.
        self._task_memory: list[str] = []
        self._base_system_prompt = ""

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

    def _load_failure_lessons(self, signature: str, limit: int = 5) -> list[dict[str, Any]]:
        """Retrieve persistent, cross-task lessons for a matching failure signature."""
        matches: list[dict[str, Any]] = []
        try:
            with self.learning_memory_path.open("r", encoding="utf-8") as stream:
                for line in stream:
                    try:
                        item = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if item.get("signature") == signature:
                        matches.append(item)
        except OSError:
            return []
        return matches[-limit:]

    def _record_failure_lesson(
        self, *, signature: str, task_id: str | None, tool: str,
        arguments: Mapping[str, Any], result: Any, occurrence: int,
    ) -> dict[str, Any]:
        """Persist a factual incident scar and return an escalating consequence."""
        previous = self._load_failure_lessons(signature, limit=100)
        lifetime_strikes = len(previous) + 1
        if lifetime_strikes >= 3:
            consequence = "cooldown_and_require_a_different_strategy"
            cooldown_seconds = 1800
        elif lifetime_strikes >= 2:
            consequence = "pause_this_task_and_request_a_different_strategy"
            cooldown_seconds = 300
        else:
            consequence = "one_corrective_retry_allowed"
            cooldown_seconds = 0
        error_text = self._json_text(result, 4000)
        lesson = {
            "timestamp": time.time(),
            "signature": signature,
            "task_id": task_id,
            "tool": tool,
            "arguments": dict(arguments),
            "error": error_text,
            "lifetime_strikes": lifetime_strikes,
            "consequence": consequence,
        }
        try:
            with self.learning_memory_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(lesson, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass
        prior = self._load_failure_lessons(signature, limit=5)[:-1]
        return {
            "lesson_type": "persistent_failure_scar",
            "what_happened_last_time": [
                {"tool": item.get("tool"), "error": item.get("error"),
                 "consequence": item.get("consequence")}
                for item in prior[-3:]
            ],
            "current_strike": lifetime_strikes,
            "consequence": consequence,
            "cooldown_seconds": cooldown_seconds,
            "instruction": (
                "Do not repeat this operation or disguise it with changed arguments. "
                "Use the recorded previous failure, choose a materially different supported approach, "
                "or report the blocker honestly."
            ),
        }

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
            if not isinstance(shell, str) or shell.casefold() not in {"powershell", "cmd", "python"}:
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

    def _checkpoint(
        self,
        *,
        task_id: str | None,
        messages: list[dict[str, Any]],
        model: str | None,
        turns: int,
        tool_calls: int,
        status: str,
        reason: str | None = None,
    ) -> None:
        snapshot = {
            "task_id": task_id,
            "messages": messages,
            "model": model,
            "turns": turns,
            "tool_calls": tool_calls,
            "status": status,
            "reason": reason,
            "failure_counts": dict(self._failure_counts),
            "recent_call_signatures": [
                {"signature": signature, "mutating": mutating}
                for signature, mutating in self._recent_call_signatures
            ],
            "in_flight_calls": [dict(item) for item in self._in_flight_calls.values()],
            "task_memory": list(self._task_memory),
            "updated_at": time.time(),
        }
        if self._cycle_workspace is not None:
            try:
                self._cycle_workspace.checkpoint(snapshot)
            except OSError as error:
                print("KXKO CYCLE CHECKPOINT WARNING:", type(error).__name__, str(error)[:300])
        if self.checkpoint is not None:
            self.checkpoint(snapshot)

    _TASK_MEMORY_START = "<!-- KXKO TASK MEMORY START -->"
    _TASK_MEMORY_END = "<!-- KXKO TASK MEMORY END -->"
    _TASK_MEMORY_LIMIT = 40

    def _remember_task_fact(self, fact: str) -> None:
        """Record one durable, bounded fact about this task's real progress."""
        text = " ".join(str(fact or "").split()).strip()
        if not text:
            return
        if len(text) > 360:
            text = text[:357] + "..."
        lowered = text.casefold()
        if any(existing.casefold() == lowered for existing in self._task_memory):
            return
        self._task_memory.append(text)
        if len(self._task_memory) > self._TASK_MEMORY_LIMIT:
            # Keep the earliest established facts (scope, goals) and the most
            # recent state changes so neither end of the task is forgotten.
            self._task_memory = self._task_memory[:10] + self._task_memory[-30:]

    def _task_memory_block(self) -> str:
        if not self._task_memory:
            return ""
        lines = [
            self._TASK_MEMORY_START,
            (
                "TASK MEMORY (durable facts already established in this task; trust these "
                "results, do not repeat the same inspections or failed operations, and build "
                "on them with new concrete work):"
            ),
            *["- " + item for item in self._task_memory],
            self._TASK_MEMORY_END,
        ]
        return "\n".join(lines)

    def _sync_task_memory_prompt(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep the durable memory block current in a short tail system message.

        The large system prompt stays byte-identical across turns so provider
        prompt caching is not invalidated every time a new fact is learned.
        Compaction keeps recent messages, so the tail block is preserved there.
        """
        if not messages:
            return messages
        # Migrate legacy transcripts that embedded the block in messages[0].
        if messages[0].get("role") == "system":
            content = str(messages[0].get("content") or "")
            start = content.find(self._TASK_MEMORY_START)
            end = content.find(self._TASK_MEMORY_END)
            if start != -1 and end > start:
                cleaned = (
                    content[:start].rstrip() + content[end + len(self._TASK_MEMORY_END):]
                ).strip()
                messages[0] = {**messages[0], "content": cleaned}
        # Remove any previous tail memory message before re-appending current.
        for index in range(len(messages) - 1, -1, -1):
            item = messages[index]
            if (
                isinstance(item, Mapping)
                and item.get("role") == "system"
                and str(item.get("content") or "").lstrip().startswith(self._TASK_MEMORY_START)
            ):
                del messages[index]
        block = self._task_memory_block()
        if block:
            # Restore a previous memory block without disturbing the transcript:
            # the first system prompt stays byte-identical for prompt caching, and
            # the memory message sits right after the original user instruction so
            # any trailing tool result remains the last message for the provider.
            insert_at = 2 if len(messages) >= 2 else len(messages)
            if (
                len(messages) >= 3
                and messages[1].get("role") == "system"
                and str(messages[1].get("content") or "").startswith("COMPACTED TASK HISTORY:")
            ):
                insert_at = 3 if messages[2].get("role") == "user" else len(messages)
            messages.insert(insert_at, {"role": "system", "content": block})
        return messages

    def _record_task_memory(
        self,
        name: str,
        arguments: Any,
        operation: Any,
        result: Any,
        failed: bool,
    ) -> None:
        """Turn a tool result into a short fact the model can reuse later."""
        try:
            outcome = result if isinstance(result, Mapping) else {}
            label = name + ("." + str(operation) if operation else "")
            if failed:
                error_type = str(outcome.get("error_type") or "failure")
                error = str(outcome.get("error") or outcome.get("message") or "")[:180]
                self._remember_task_fact(
                    "Already failed; do not repeat unchanged: " + label + " -> "
                    + error_type + (": " + error if error else "")
                )
                return
            details: list[str] = []
            for key in ("message", "summary", "path", "render_file", "scene", "name", "count"):
                value = outcome.get(key)
                if (
                    isinstance(value, (str, int, float))
                    and not isinstance(value, bool)
                    and str(value).strip()
                ):
                    details.append(key + "=" + str(value)[:120])
            for key in ("created", "updated", "instances", "objects", "results", "items"):
                value = outcome.get(key)
                if isinstance(value, list):
                    names = []
                    for entry in value[:8]:
                        if isinstance(entry, Mapping):
                            names.append(
                                str(entry.get("name") or entry.get("path") or entry.get("id") or "?")[:60]
                            )
                        elif isinstance(entry, (str, int, float)) and not isinstance(entry, bool):
                            names.append(str(entry)[:60])
                    if names:
                        details.append(key + "=[" + ", ".join(names) + "]")
            if details:
                self._remember_task_fact("Completed " + label + ": " + "; ".join(details)[:320])
            elif self._is_mutating_call(name, operation, arguments):
                self._remember_task_fact("Completed a " + label + " action successfully.")
        except Exception:
            # Memory capture must never interfere with tool execution.
            pass

    def _compact_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep the original instruction and complete recent tool turns within a size budget."""
        def encoded_size(items: list[dict[str, Any]]) -> int:
            return sum(len(json.dumps(item, ensure_ascii=False, default=str)) + 1 for item in items)

        if (
            len(messages) <= self.max_conversation_messages
            and encoded_size(messages) <= self.max_conversation_chars
        ):
            return messages

        # A previous compaction inserts a summary system message between the
        # original system prompt and original user task. Preserve that task
        # verbatim on every later compaction; never let an earlier summary
        # replace the instruction that started the conversation.
        already_compacted = (
            len(messages) >= 3
            and messages[0].get("role") == "system"
            and messages[1].get("role") == "system"
            and str(messages[1].get("content", "")).startswith("COMPACTED TASK HISTORY:")
            and messages[2].get("role") == "user"
        )
        if already_compacted:
            initial = [messages[0], messages[2]]
            previous_summary = str(messages[1].get("content", ""))
            history_start = 3
        else:
            initial = messages[:2]
            previous_summary = ""
            history_start = 2

        cutoff = max(history_start, len(messages) - self.keep_recent_messages)
        # Retained history must start at a turn boundary, never with an orphaned tool result.
        while cutoff < len(messages) and messages[cutoff].get("role") == "tool":
            cutoff += 1

        # Prefer discarding complete older turns over sending a prompt that is
        # likely to overflow the selected model's context window.
        size_probe = [initial[0], {"role": "system", "content": ""}, initial[1]] + messages[cutoff:]
        while cutoff < len(messages) and (
            len(size_probe) > self.max_conversation_messages
            or encoded_size(size_probe) > self.max_conversation_chars
        ):
            cutoff += 1
            while cutoff < len(messages) and messages[cutoff].get("role") == "tool":
                cutoff += 1
            size_probe = [initial[0], {"role": "system", "content": ""}, initial[1]] + messages[cutoff:]

        discarded = messages[history_start:cutoff]
        tool_results = {
            str(item.get("tool_call_id")): str(item.get("content", ""))
            for item in discarded
            if item.get("role") == "tool"
        }
        summary_lines = []
        if previous_summary:
            # Carry forward the earlier summary body without re-wrapping it in
            # another "COMPACTED TASK HISTORY" header. Older code nested the
            # whole previous summary as one bullet, duplicating the header and
            # description on every compaction.
            earlier = previous_summary.removeprefix("COMPACTED TASK HISTORY:").strip()
            earlier_lines = earlier.splitlines()
            if earlier_lines:
                # Drop the repeated explanatory header paragraph, keep evidence.
                header_prefix = "Older turns were summarised to preserve context length."
                if earlier_lines and earlier_lines[0].startswith(header_prefix):
                    remainder = earlier_lines[0][len(header_prefix):].strip()
                    earlier_lines = ([remainder] if remainder else []) + earlier_lines[1:]
                summary_lines.extend(line for line in earlier_lines if line.strip())
        for item in discarded:
            if item.get("role") != "assistant":
                continue
            for call in item.get("tool_calls") or []:
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function")
                if not isinstance(function, Mapping):
                    continue
                call_id = str(call.get("id") or "")
                name = str(function.get("name") or "unknown_tool")
                arguments = function.get("arguments", "{}")
                if not isinstance(arguments, str):
                    arguments = self._json_text(arguments, 600)
                result = tool_results.get(call_id, "result not retained")
                summary_lines.append(
                    "- " + name + "(" + arguments[:600] + ") => " + result[:900]
                )
            if isinstance(item.get("content"), str) and item["content"].strip():
                summary_lines.append("- Assistant update: " + item["content"][:500])

        summary_header = (
            "COMPACTED TASK HISTORY: Older turns were summarised to preserve context length. "
            "These are completed operations and their recorded results; do not assume any "
            "operation succeeded beyond the result shown. Re-inspect current state when needed."
        )
        summary_limit = min(24000, max(1000, self.max_conversation_chars // 4))
        remaining = max(0, summary_limit - len(summary_header) - 1)
        # Keep the newest observations first when the summary itself is capped.
        # Older results are less useful than the most recent state of the task.
        selected_summary_lines = []
        for line in reversed(summary_lines):
            cost = len(line) + (1 if selected_summary_lines else 0)
            if cost > remaining:
                continue
            selected_summary_lines.append(line)
            remaining -= cost
        summary = summary_header + "\n" + "\n".join(reversed(selected_summary_lines))
        compacted = [
            initial[0],
            {"role": "system", "content": summary},
            initial[1],
        ] + messages[cutoff:]

        # A single large observation, including the newest one, can exceed the
        # remaining context budget. Trim only display payloads, never tool-call
        # argument JSON, IDs, or the user's original instruction.
        while encoded_size(compacted) > self.max_conversation_chars and len(compacted) > 3:
            removed = False
            for index in range(3, len(compacted)):
                item = compacted[index]
                if item.get("role") == "tool":
                    content = str(item.get("content", ""))
                    if len(content) > 1000:
                        marker = "\n[tool output truncated to fit context]\n"
                        # The replacement must be below the same threshold checked
                        # on the next pass, otherwise compaction can spin forever.
                        compacted[index] = {
                            **item,
                            "content": content[:600] + marker + content[-200:],
                        }
                        removed = True
                        break
                elif item.get("role") == "assistant" and isinstance(item.get("content"), str):
                    content = item["content"]
                    if len(content) > 1500:
                        marker = "\n[assistant text truncated to fit context]\n"
                        compacted[index] = {
                            **item,
                            "content": content[:900] + marker + content[-400:],
                        }
                        removed = True
                        break
            if not removed:
                break
        return compacted

    def _restore_scenery_batch_state(self, messages: list[dict[str, Any]]) -> None:
        """Rebuild the per-task scenery budget when a task resumes in a new cycle."""
        tool_results = {
            str(item.get("tool_call_id")): str(item.get("content", ""))
            for item in messages
            if isinstance(item, Mapping) and item.get("role") == "tool" and item.get("tool_call_id")
        }
        for message in messages:
            if not isinstance(message, Mapping) or message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or []:
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function")
                if not isinstance(function, Mapping) or function.get("name") != "roblox_studio":
                    continue
                raw_arguments = function.get("arguments", {})
                if isinstance(raw_arguments, str):
                    try:
                        arguments = json.loads(raw_arguments)
                    except (TypeError, ValueError):
                        continue
                else:
                    arguments = raw_arguments
                if not isinstance(arguments, Mapping):
                    continue
                arguments = self._canonical_roblox_arguments(arguments)
                if arguments.get("operation") != "scenery_batch":
                    continue
                result_text = tool_results.get(str(call.get("id") or ""))
                if not result_text:
                    continue
                try:
                    result = json.loads(result_text)
                    # Tool results are sometimes JSON text wrapped in the outer
                    # JSON serialization used by the transcript.
                    if isinstance(result, str):
                        result = json.loads(result)
                except (TypeError, ValueError):
                    continue
                if not isinstance(result, Mapping) or result.get("success") is not True:
                    continue
                if result.get("scenery_batch_blocked") or result.get("duplicate_suppressed"):
                    continue
                signature = hashlib.sha256(
                    json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
                ).hexdigest()
                if signature not in self._scenery_batch_signatures:
                    self._scenery_batch_signatures.add(signature)
                    self._scenery_batch_count += 1

    def _execute_one(self, call: dict[str, Any]) -> tuple[dict[str, Any], Any]:
        name = call["name"]
        arguments = call.get("arguments")
        preflight_error = self._preflight_tool_arguments(name, arguments)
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
        repeat_blocked = repeat_occurrences >= self.repeat_success_limit - 1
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
        blender_observation_blocked = (
            self._task_is_new_blender_model
            and self._successful_blender_mutation_count == 0
            and self._is_blender_observation_action(name, arguments)
        )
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

        if preflight_error is not None:
            result = preflight_error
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

        guard_blocked = (
            isinstance(result, Mapping)
            and result.get("error_type") == "repeated_tool_call_no_progress"
        )
        task_guidance_blocked = (
            isinstance(result, Mapping)
            and result.get("error_type") == "new_blender_asset_requires_creation"
        )
        control_flow_blocked = guard_blocked or task_guidance_blocked
        if guard_blocked:
            self._repeat_guard_streak += 1
        else:
            self._repeat_guard_streak = 0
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
                    if message_id and message_id not in pending:
                        pending[message_id] = {
                            "message_id": message_id[:100],
                            "conversation_id": conversation_id[:100],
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
        return [row for message_id, row in pending.items() if message_id not in replied_ids]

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

    def run(
        self,
        *,
        system_prompt: str,
        task: str,
        task_id: str | None = None,
        resume_messages: list[dict[str, Any]] | None = None,
        model: str | None = None,
        resume_turns: int = 0,
        resume_tool_calls: int = 0,
        resume_failure_counts: Mapping[str, int] | None = None,
        resume_recent_call_signatures: Iterable[Mapping[str, Any]] | None = None,
        resume_in_flight_calls: Iterable[Mapping[str, Any]] | None = None,
        resume_task_memory: Iterable[str] | None = None,
    ) -> AgentResult:
        started = time.monotonic()
        repo_root = Path(__file__).resolve().parents[1]
        workspace_root = repo_root / "workspace"
        named_deliverable = self._task_names_one_existing_deliverable(
            task, workspace_root=workspace_root, repo_root=repo_root,
        )
        explicit_single_file = self._task_requests_single_file_output(task)
        creative_deliverable = self._task_requests_single_creative_deliverable(task)
        self._task_is_new_blender_model = self._task_requests_new_blender_model(task)
        single_file_output = explicit_single_file or named_deliverable is not None
        self._task_requires_concrete_action = (
            self._task_requests_concrete_work(task) or single_file_output
        )
        self._requires_deliverable_change = bool(
            single_file_output or named_deliverable is not None
        )
        # A named file means the completion check needs a real change, but it
        # does not forbid supporting edits unless the owner asked for one file.
        self._no_progress_completion_nudges = 0
        self._concrete_progress_nudges = 0
        self._successful_mutation_count = 0
        self._repeat_guard_streak = 0
        self._unverified_final_streak = 0
        self._owner_reply_stall_turns = 0
        messages = list(resume_messages or [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": task},
        ])
        cycle_task_id = str(task_id or ("task-" + str(time.time_ns())))
        self._cycle_workspace = CycleWorkspace(
            cycle_task_id,
            workspace_root=workspace_root,
            repo_root=repo_root,
            max_mutated_files=1 if explicit_single_file else None,
            implementation_task=self._task_requires_concrete_action,
            creative_deliverable=creative_deliverable,
            task_text=" ".join(self._task_owner_texts(task)),
        )
        if messages and messages[0].get("role") == "system":
            system_content = str(messages[0].get("content") or "")
            if "ACTIVE CYCLE WORKSPACE:" not in system_content:
                messages[0] = {
                    **messages[0],
                    "content": system_content + self._cycle_workspace.prompt_context(),
                }
        if (
            self.work_budget is not None
            and messages
            and messages[0].get("role") == "system"
        ):
            system_content = str(messages[0].get("content") or "")
            if "OWNER WORK DURATION:" not in system_content:
                info = self.work_budget.describe()
                messages[0] = {
                    **messages[0],
                    "content": system_content + (
                        "\n\nOWNER WORK DURATION: the owner asked for sustained work: "
                        + repr(self.work_budget.source)
                        + ". Requested "
                        + str(info["requested_minutes"])
                        + " minutes, ending at "
                        + str(info["ends_at_local"])
                        + " local time. Completion is not accepted before that window "
                          "elapses. Keep making concrete, verifiable progress; do not "
                          "return a status summary as the final answer while time remains. "
                          "If the main deliverable is finished early, use the remaining "
                          "time for real verification, edge cases, polish and the most "
                          "valuable outstanding improvement instead of filler work."
                    ),
                }
        if not messages:
            raise ValueError("An agent session needs an initial conversation.")
        turns = max(0, int(resume_turns))
        tool_calls_total = max(0, int(resume_tool_calls))
        self._restore_scenery_batch_state(messages)
        self._failure_counts = {
            str(signature): max(0, int(count))
            for signature, count in (resume_failure_counts or {}).items()
            if isinstance(signature, str) and isinstance(count, int) and not isinstance(count, bool)
        }
        self._restore_recent_call_signatures(messages)
        self._restore_read_only_observation_streak(messages)
        self._successful_blender_mutation_count = self._restore_successful_blender_mutation_count(messages)
        self._task_memory = [
            " ".join(str(item).split()).strip()[:360]
            for item in (resume_task_memory or [])
            if str(item or "").strip()
        ][-self._TASK_MEMORY_LIMIT:]
        messages = self._sync_task_memory_prompt(messages)
        restored_signatures = [
            (str(item.get("signature")), bool(item.get("mutating")))
            for item in (resume_recent_call_signatures or [])
            if isinstance(item, Mapping) and item.get("signature")
        ]
        if restored_signatures:
            self._recent_call_signatures = restored_signatures[-self.no_progress_window:]
        last_content = next(
            (
                str(message.get("content") or "")
                for message in reversed(messages)
                if message.get("role") == "assistant"
            ),
            "",
        )
        self._in_flight_calls = {
            str(item.get("id")): dict(item)
            for item in (resume_in_flight_calls or [])
            if isinstance(item, Mapping) and item.get("id")
        }
        tools = [spec.as_api_tool() for spec in self.tool_specs.values()]
        messages = self._recover_interrupted_tool_calls(
            task_id=task_id,
            messages=messages,
            model=model,
            turns=turns,
            tool_calls=tool_calls_total,
        )

        while True:
            dynamic_parallel_limit = self.max_parallel_tools
            if self.should_stop():
                reason = "cancelled_by_owner"
                self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                 tool_calls=tool_calls_total, status="cancelled", reason=reason)
                return AgentResult("cancelled", last_content, model, turns, tool_calls_total, messages, reason)

            if self.max_elapsed_seconds is not None and time.monotonic() - started >= self.max_elapsed_seconds:
                reason = "emergency_elapsed_time_limit"
                self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                 tool_calls=tool_calls_total, status="paused", reason=reason)
                return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)

            if self.resource_check is not None:
                resource_state = self.resource_check()
                # A critical-resource wait must not block the owner inbox. Keep
                # this exact conversation alive, checkpoint new messages, and
                # re-sample resources between short waits. Other resource
                # denials remain ordinary pause conditions.
                while (
                    isinstance(resource_state, Mapping)
                    and resource_state.get("allow_work") is False
                    and resource_state.get("wait_for_recovery") is True
                ):
                    messages = self._inject_live_owner_messages(
                        task_id=task_id, messages=messages, model=model,
                        turns=turns, tool_calls=tool_calls_total,
                    )
                    if self.should_stop():
                        reason = "cancelled_by_owner"
                        self._checkpoint(
                            task_id=task_id, messages=messages, model=model, turns=turns,
                            tool_calls=tool_calls_total, status="cancelled", reason=reason,
                        )
                        return AgentResult(
                            "cancelled", last_content, model, turns, tool_calls_total, messages, reason
                        )
                    if (
                        self.max_elapsed_seconds is not None
                        and time.monotonic() - started >= self.max_elapsed_seconds
                    ):
                        reason = "emergency_elapsed_time_limit_while_waiting_for_resources"
                        self._checkpoint(
                            task_id=task_id, messages=messages, model=model, turns=turns,
                            tool_calls=tool_calls_total, status="paused", reason=reason,
                        )
                        return AgentResult(
                            "paused", last_content, model, turns, tool_calls_total, messages, reason
                        )
                    time.sleep(max(1.0, self.owner_poll_interval_seconds))
                    resource_state = self.resource_check()

                if resource_state is False or (
                    isinstance(resource_state, Mapping) and resource_state.get("allow_work") is False
                ):
                    detail = (
                        resource_state.get("reason", "resource pressure; task will resume when resources recover")
                        if isinstance(resource_state, Mapping) else "resource pressure"
                    )
                    reason = "resource_guard: " + str(detail)[:500]
                    self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                     tool_calls=tool_calls_total, status="paused", reason=reason)
                    return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)
                if isinstance(resource_state, Mapping):
                    try:
                        dynamic_parallel_limit = max(
                            1,
                            min(self.max_parallel_tools, int(resource_state.get("max_parallel_tools", self.max_parallel_tools))),
                        )
                    except (TypeError, ValueError):
                        dynamic_parallel_limit = self.max_parallel_tools

            if self.max_turns is not None and turns >= self.max_turns:
                reason = "emergency_model_turn_limit"
                self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                 tool_calls=tool_calls_total, status="paused", reason=reason)
                return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)

            messages = self._inject_live_owner_messages(
                task_id=task_id, messages=messages, model=model,
                turns=turns, tool_calls=tool_calls_total,
            )
            # A stop command may arrive during the inbox poll itself.
            if self.should_stop():
                reason = "cancelled_by_owner"
                self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                 tool_calls=tool_calls_total, status="cancelled", reason=reason)
                return AgentResult("cancelled", last_content, model, turns, tool_calls_total, messages, reason)

            try:
                messages = self._sync_task_memory_prompt(messages)
                messages = self._compact_messages(messages)
                response = self._transport_with_owner_poll(messages, tools, model)
                assistant, returned_model, finish_reason = self._extract_message(response)
                model = returned_model or model
            except Exception as error:
                failure = {
                    "kind": "model_transport_failure",
                    "error": type(error).__name__ + ": " + str(error),
                    "task_id": task_id,
                    "model": model,
                    "recent_messages": messages[-8:],
                }
                diagnosis = None
                if self.escalate_problem is not None:
                    try:
                        diagnosis = self.escalate_problem(failure)
                    except Exception as escalation_error:
                        diagnosis = {
                            "error": type(escalation_error).__name__ + ": " + str(escalation_error)
                        }
                if diagnosis is not None:
                    messages.append({
                        "role": "system",
                        "content": "The model transport failed. NVIDIA diagnosis follows; use it to recover the API route without changing the owner's task: "
                                   + self._json_text(diagnosis, self.result_char_limit),
                    })
                    self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                     tool_calls=tool_calls_total, status="active", reason="nvidia_transport_diagnosis")
                    # Give the configured transport one further chance with the diagnostic.
                    try:
                        response = self._transport_with_owner_poll(messages, tools, model)
                        assistant, returned_model, finish_reason = self._extract_message(response)
                        model = returned_model or model
                    except Exception as retry_error:
                        diagnostic = str(retry_error)[:2200]
                        print("KXKO PROVIDER DIAGNOSTICS:", diagnostic)
                        reason = "model_transport_failed_after_nvidia_escalation: " + diagnostic
                        self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                         tool_calls=tool_calls_total, status="paused", reason=reason)
                        return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)
                else:
                    diagnostic = str(error)[:2200]
                    print("KXKO PROVIDER DIAGNOSTICS:", diagnostic)
                    reason = "model_transport_failed: " + diagnostic
                    self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                     tool_calls=tool_calls_total, status="paused", reason=reason)
                    return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)

            turns += 1
            last_content = str(assistant.get("content") or "")
            try:
                calls = self._tool_calls(assistant)
                if finish_reason == "tool_calls" and not calls:
                    raise ValueError("The provider declared tool_calls but returned no native tool calls.")
                if finish_reason == "function_call" and not calls:
                    raise ValueError("The provider returned a legacy function_call instead of the native tools schema.")
            except Exception as error:
                # A malformed native function call is a model-output failure,
                # not a reason to crash the Windows host. Preserve the assistant
                # text, remove the invalid call envelope, escalate the actual
                # parse failure to NVIDIA, and let the primary model repair it.
                assistant_without_calls = dict(assistant)
                assistant_without_calls.pop("tool_calls", None)
                messages.append(assistant_without_calls)
                raw_calls = assistant.get("tool_calls")
                signature = self._failure_signature(
                    "<assistant_tool_calls>",
                    {"tool_calls": raw_calls},
                    type(error).__name__ + ": " + str(error),
                )
                with self._failure_lock:
                    self._failure_counts[signature] = self._failure_counts.get(signature, 0) + 1
                    occurrence = self._failure_counts[signature]

                diagnosis: Any = {
                    "error": "NVIDIA escalation is not configured for this agent session."
                }
                if self.escalate_problem is not None:
                    try:
                        diagnosis = self.escalate_problem({
                            "kind": "invalid_model_tool_call",
                            "model": model,
                            "error": type(error).__name__ + ": " + str(error),
                            "raw_tool_calls": raw_calls,
                            "failure_signature": signature,
                            "occurrence": occurrence,
                        })
                    except Exception as escalation_error:
                        diagnosis = {
                            "error": type(escalation_error).__name__ + ": " + str(escalation_error)
                        }

                messages.append({
                    "role": "system",
                    "content": (
                        "The previous assistant response contained an invalid native tool call. "
                        "No tool was executed. Repair the tool call using the available schemas. "
                        "NVIDIA diagnosis: " + self._json_text(diagnosis, self.result_char_limit)
                    ),
                })
                repeated = occurrence >= self.repeat_failure_limit
                reason = "repeated_identical_invalid_tool_call" if repeated else "invalid_tool_call_repair_requested"
                self._checkpoint(
                    task_id=task_id, messages=messages, model=model, turns=turns,
                    tool_calls=tool_calls_total, status="paused" if repeated else "active",
                    reason=reason,
                )
                if repeated:
                    return AgentResult(
                        "paused", last_content, model, turns, tool_calls_total,
                        messages, reason
                    )
                continue

            messages.append(assistant)

            # The owner may have sent a correction while the provider was
            # generating this response. Poll again before executing any of its
            # proposed actions, not merely at the start of the next model turn.
            owner_message_count_before = len(messages)
            messages = self._inject_live_owner_messages(
                task_id=task_id, messages=messages, model=model,
                turns=turns, tool_calls=tool_calls_total,
            )
            if len(messages) > owner_message_count_before:
                for call in calls:
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": call["name"],
                        "content": self._json_text({
                            "success": False,
                            "status": "deferred",
                            "error_type": "new_owner_message",
                            "reason": "A new owner message arrived after this model response. This proposed action was not executed; read the owner message and reconsider.",
                        }, self.result_char_limit),
                    })
                self._checkpoint(
                    task_id=task_id, messages=messages, model=model, turns=turns,
                    tool_calls=tool_calls_total, status="active",
                    reason="new_owner_message_before_action",
                )
                continue

            pending_before_action = self._unreplied_owner_messages(messages)
            if pending_before_action and not any(
                call.get("name") == "phone_reply" for call in calls
            ):
                self._owner_reply_stall_turns += 1
                if self._owner_reply_stall_turns >= 2:
                    reason = "owner_reply_not_delivered"
                    conversations = sorted({
                        str(row.get("conversation_id") or "")
                        for row in pending_before_action
                        if row.get("conversation_id")
                    })
                    message_ids = [row["message_id"] for row in pending_before_action]
                    messages.append({
                        "role": "system",
                        "content": (
                            "The owner message(s) " + ", ".join(message_ids[:10])
                            + " in conversation(s) " + (", ".join(conversations) or "(unknown)")
                            + " still have no delivered phone_reply. The model did not call phone_reply "
                              "in two consecutive turns, so the task is paused instead of looping. "
                              "Resume by reading the owner message and sending a specific phone_reply "
                              "with the matching conversation_id and message_ids."
                        ),
                    })
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="paused", reason=reason,
                    )
                    return AgentResult(
                        "paused", last_content, model, turns,
                        tool_calls_total, messages, reason,
                    )
            else:
                self._owner_reply_stall_turns = 0

            if not calls:
                pending_owner_messages = self._unreplied_owner_messages(messages)
                if pending_owner_messages:
                    ids = ", ".join(row["message_id"] for row in pending_owner_messages[:10])
                    messages.append({
                        "role": "system",
                        "content": (
                            "You have not yet delivered a phone_reply for owner message IDs: "
                            + ids
                            + ". Do not finish the task or take project actions. Send a specific "
                              "phone_reply to the correct conversation first, then incorporate the "
                              "owner's instruction."
                        ),
                    })
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="active",
                        reason="owner_reply_required_before_completion",
                    )
                    continue

                if self.work_budget is not None and not self.work_budget.satisfied():
                    if self._premature_completion_nudges >= self.work_budget_nudge_limit:
                        reason = "owner_work_duration_unmet_no_progress"
                        self._checkpoint(
                            task_id=task_id, messages=messages, model=model, turns=turns,
                            tool_calls=tool_calls_total, status="paused", reason=reason,
                        )
                        return AgentResult(
                            "paused", last_content, model, turns, tool_calls_total,
                            messages, reason,
                        )
                    self._premature_completion_nudges += 1
                    info = self.work_budget.describe()
                    messages.append({
                        "role": "system",
                        "content": (
                            "OWNER WORK DURATION NOT MET. The owner explicitly asked for "
                            "sustained work: " + repr(self.work_budget.source) + ". "
                            + str(info["elapsed_minutes"]) + " minutes have been worked and "
                            + str(info["remaining_minutes"]) + " remain (until "
                            + str(info["ends_at_local"]) + " local time). The host does not "
                            "accept completion yet. Do not answer with a plan, summary, status "
                            "report or repeated confirmation. Take the next concrete step with a "
                            "tool now. If the main deliverable appears finished, verify it against "
                            "the owner's acceptance criteria, test realistic edge cases, fix the "
                            "highest-value weakness you can actually observe, and improve quality. "
                            "If a real blocker prevents further progress, state the exact blocker "
                            "and what the owner must decide."
                        ),
                    })
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="active",
                        reason="owner_work_duration_not_met",
                    )
                    continue

                if self._task_requires_concrete_action and self._read_only_observation_streak >= 4:
                    if self._no_progress_completion_nudges < 1:
                        self._no_progress_completion_nudges += 1
                        messages.append({
                            "role": "system",
                            "content": (
                                "You are about to finish an implementation task after observations only. "
                                "The requested artifact has not been changed or verified. Use the evidence "
                                "already collected to perform one concrete implementation action, then test "
                                "it. Do not repeat reads, listings, searches, or capability discovery. If no "
                                "authorized action is possible, state the precise blocker instead of claiming completion."
                            ),
                        })
                        self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                         tool_calls=tool_calls_total, status="active",
                                         reason="implementation_task_needs_concrete_progress")
                        continue
                    reason = "task_stalled_after_observation_only"
                    self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                     tool_calls=tool_calls_total, status="paused", reason=reason)
                    return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)
                if finish_reason == "length":
                    reason = "model_output_truncated"
                    messages.append({
                        "role": "system",
                        "content": (
                            "Your previous response reached the model output-token limit before the turn ended. "
                            "Continue from the partial response, use tools to carry out any remaining work, "
                            "and do not report the task complete until the full outcome is verified."
                        ),
                    })
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="active", reason=reason,
                    )
                    continue

                if finish_reason in {"content_filter", "error"}:
                    reason = "model_finish_reason_" + str(finish_reason)
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="paused", reason=reason,
                    )
                    return AgentResult(
                        "paused", last_content, model, turns, tool_calls_total, messages, reason
                    )

                if self._requires_deliverable_change:
                    cycle_changed = bool(
                        self._cycle_workspace is not None
                        and getattr(self._cycle_workspace, "_mutated_file_keys", None)
                    )
                    has_mutation = (
                        cycle_changed
                        or self._successful_mutation_count > 0
                        or self._has_successful_mutation_evidence(messages)
                    )
                    if not has_mutation:
                        if self._concrete_progress_nudges < 1:
                            self._concrete_progress_nudges += 1
                            messages.append({
                                "role": "system",
                                "content": (
                                    "The owner requested a concrete implementation, but this session "
                                    "has not yet made a confirmed change to any project file or live "
                                    "application state. Do not finish with a plan, feature list, notes, "
                                    "status report or documentation file. Make the actual change in the "
                                    "canonical target, then verify it with an existing test or a one-off "
                                    "command. If a real blocker prevents this, state that exact blocker."
                                ),
                            })
                            self._checkpoint(
                                task_id=task_id, messages=messages, model=model, turns=turns,
                                tool_calls=tool_calls_total, status="active",
                                reason="concrete_implementation_required",
                            )
                            continue
                        reason = "concrete_implementation_missing"
                        self._checkpoint(
                            task_id=task_id, messages=messages, model=model, turns=turns,
                            tool_calls=tool_calls_total, status="paused", reason=reason,
                        )
                        return AgentResult(
                            "paused", last_content, model, turns, tool_calls_total,
                            messages, reason,
                        )

                if self.verify_completion is not None:
                    try:
                        verification = self.verify_completion(messages, last_content)
                    except Exception as error:
                        verification = {
                            "verified": False,
                            "reason": type(error).__name__ + ": " + str(error),
                        }
                    verified = verification is True or (
                        isinstance(verification, Mapping) and verification.get("verified") is True
                    )
                    if not verified:
                        self._unverified_final_streak += 1
                        if self._unverified_final_streak >= self.repeat_failure_limit:
                            reason = "completion_not_verified_no_progress"
                            messages.append({
                                "role": "system",
                                "content": (
                                    "COMPLETION CHECK STALL: the host-side completion check rejected "
                                    + str(self._unverified_final_streak)
                                    + " consecutive final answers with no intervening tool work. "
                                    "Pausing this task instead of spinning. Verification: "
                                    + self._json_text(verification, self.result_char_limit)
                                ),
                            })
                            self._checkpoint(
                                task_id=task_id, messages=messages, model=model, turns=turns,
                                tool_calls=tool_calls_total, status="paused", reason=reason,
                            )
                            return AgentResult(
                                "paused", last_content, model, turns, tool_calls_total,
                                messages, reason,
                            )
                        messages.append({
                            "role": "system",
                            "content": "The host-side completion check did not verify the requested outcome. "
                                       "Inspect this evidence and continue the task with tools. Verification: "
                                       + self._json_text(verification, self.result_char_limit),
                        })
                        self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                         tool_calls=tool_calls_total, status="active",
                                         reason="completion_not_verified")
                        continue
                if self._cycle_workspace is not None:
                    try:
                        commit_result = self._cycle_workspace.finalize()
                    except Exception as error:
                        commit_result = {
                            "success": False,
                            "error": type(error).__name__ + ": " + str(error),
                        }
                    if commit_result.get("success") is not True:
                        reason = "cycle_workspace_commit_conflict"
                        messages.append({
                            "role": "system",
                            "content": (
                                "The task work is otherwise verified, but staged files were NOT copied back. "
                                "A cycle commit conflict or write error occurred: "
                                + self._json_text(commit_result, self.result_char_limit)
                                + ". Do not claim the source files were updated. Preserve the staged work "
                                "and ask for owner guidance if the conflict cannot be safely resolved."
                            ),
                        })
                        self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                         tool_calls=tool_calls_total, status="paused", reason=reason)
                        return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)
                self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                 tool_calls=tool_calls_total, status="completed")
                return AgentResult("completed", last_content, model, turns, tool_calls_total, messages)

            if self.max_tool_calls is not None and tool_calls_total + len(calls) > self.max_tool_calls:
                reason = "emergency_tool_call_limit"
                self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                 tool_calls=tool_calls_total, status="paused", reason=reason)
                return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)

            # Persist the assistant's tool-call envelope before executing anything.
            # A host crash after this point can therefore be reconciled without
            # blindly replaying a write, launch, delete or other side effect.
            tool_calls_total += len(calls)
            # Real tool work resets the premature-completion counter used by the
            # owner work-duration gate and the unverified-final-answer streak.
            self._premature_completion_nudges = 0
            self._unverified_final_streak = 0
            with self._failure_lock:
                self._turn_failure_signatures.clear()
            self._checkpoint(
                task_id=task_id, messages=messages, model=model, turns=turns,
                tool_calls=tool_calls_total, status="tool_calls_ready",
            )

            specs = [self.tool_specs.get(call["name"]) for call in calls]
            can_parallelise = (
                dynamic_parallel_limit > 1
                and len(calls) > 1
                and not self._unreplied_owner_messages(messages)
                and all(spec is not None and spec.parallel_safe for spec in specs)
            )
            approval_required = False
            tool_guidance: list[str] = []

            if can_parallelise:
                # Parallel batches are restricted to explicitly read-only tools.
                # Treat all operations as in-flight until every result is saved.
                self._in_flight_calls = {
                    call["id"]: {
                        "id": call["id"],
                        "name": call["name"],
                        "arguments": call["arguments"],
                        "started_at": time.time(),
                    }
                    for call in calls
                }
                self._checkpoint(
                    task_id=task_id, messages=messages, model=model, turns=turns,
                    tool_calls=tool_calls_total, status="executing_tools",
                )
                results: dict[str, Any] = {}
                with ThreadPoolExecutor(max_workers=min(dynamic_parallel_limit, len(calls))) as pool:
                    futures = {pool.submit(self._execute_one, call): call for call in calls}
                    pending_futures = set(futures)
                    while pending_futures:
                        completed, pending_futures = wait(
                            pending_futures,
                            timeout=self.owner_poll_interval_seconds,
                            return_when=FIRST_COMPLETED,
                        )
                        if not completed:
                            self._poll_owner_inbox()
                            continue
                        for future in completed:
                            call = futures[future]
                            try:
                                executed_call, result = future.result()
                            except Exception as error:
                                executed_call = call
                                result = {
                                    "success": False,
                                    "error_type": "executor_thread_failure",
                                    "error": type(error).__name__ + ": " + str(error),
                                }
                                if self.escalate_problem is not None:
                                    try:
                                        result["nvidia_diagnosis"] = self.escalate_problem({
                                            "kind": "parallel_tool_executor_failure",
                                            "tool": call["name"],
                                            "arguments": call["arguments"],
                                            "error": result["error"],
                                        })
                                    except Exception as escalation_error:
                                        result["nvidia_escalation_error"] = (
                                            type(escalation_error).__name__ + ": " + str(escalation_error)
                                        )
                            results[executed_call["id"]] = result
                        # Parallel operations are restricted to safe read-only tools;
                        # capture corrections without interrupting those observations.
                        self._poll_owner_inbox()

                for call in calls:
                    result = results[call["id"]]
                    if isinstance(result, Mapping) and (
                        result.get("approval_required") is True
                        or result.get("status") == "approval_required"
                    ):
                        approval_required = True
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": call["name"],
                        "content": self._json_text(result, self.result_char_limit),
                    })
                    guidance = self._tool_result_guidance(self._guidance_tool_name(call["name"], call.get("arguments")), result)
                    if guidance:
                        tool_guidance.append(call["name"] + ": " + guidance)
                self._in_flight_calls.clear()
                status = "approval_required" if approval_required else "active"
                self._checkpoint(
                    task_id=task_id, messages=messages, model=model, turns=turns,
                    tool_calls=tool_calls_total, status=status,
                    reason="owner_approval_required" if approval_required else None,
                )
            else:
                # State-changing operations run in model order and are checkpointed
                # separately. Only the current call is marked in-flight; later
                # calls remain safely identifiable as not yet started.
                approval_encountered = False
                owner_interrupted_batch = False
                for call_index, call in enumerate(calls):
                    if self.poll_owner_messages is not None:
                        self._poll_owner_inbox()
                        if self._has_unseen_buffered_owner_messages(messages):
                            # Complete the assistant tool-call envelope before appending
                            # the new user message, so providers never receive orphaned calls.
                            for pending_call in calls[call_index:]:
                                messages.append({
                                    "role": "tool",
                                    "tool_call_id": pending_call["id"],
                                    "name": pending_call["name"],
                                    "content": self._json_text({
                                        "success": False,
                                        "status": "deferred",
                                        "error_type": "new_owner_message",
                                        "reason": "A new owner message arrived during this tool batch. This action was not started; read the message and reconsider.",
                                    }, self.result_char_limit),
                                })
                            messages = self._inject_live_owner_messages(
                                task_id=task_id, messages=messages, model=model,
                                turns=turns, tool_calls=tool_calls_total,
                            )
                            owner_interrupted_batch = True
                            self._checkpoint(
                                task_id=task_id, messages=messages, model=model, turns=turns,
                                tool_calls=tool_calls_total, status="active",
                                reason="new_owner_message_between_tool_calls",
                            )
                            break

                    pending_owner_messages = self._unreplied_owner_messages(messages)
                    if pending_owner_messages and call["name"] != "phone_reply":
                        messages.append({
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "name": call["name"],
                            "content": self._json_text(
                                self._owner_reply_required_result(pending_owner_messages),
                                self.result_char_limit,
                            ),
                        })
                        self._checkpoint(
                            task_id=task_id, messages=messages, model=model, turns=turns,
                            tool_calls=tool_calls_total, status="active",
                            reason="owner_reply_required_before_action",
                        )
                        continue

                    if approval_encountered:
                        messages.append({
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "name": call["name"],
                            "content": self._json_text({
                                "success": False,
                                "status": "deferred",
                                "error_type": "owner_approval_pending",
                                "reason": "A previous operation in this batch is waiting for owner approval.",
                            }, self.result_char_limit),
                        })
                        self._checkpoint(
                            task_id=task_id, messages=messages, model=model, turns=turns,
                            tool_calls=tool_calls_total, status="approval_required",
                            reason="owner_approval_required",
                        )
                        continue

                    self._in_flight_calls = {
                        call["id"]: {
                            "id": call["id"],
                            "name": call["name"],
                            "arguments": call["arguments"],
                            "started_at": time.time(),
                        }
                    }
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="executing_tool",
                    )
                    executed_call, result = self._execute_one_with_owner_poll(call)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": executed_call["id"],
                        "name": executed_call["name"],
                        "content": self._json_text(result, self.result_char_limit),
                    })
                    guidance = self._tool_result_guidance(self._guidance_tool_name(executed_call["name"], executed_call.get("arguments")), result)
                    if guidance:
                        tool_guidance.append(executed_call["name"] + ": " + guidance)
                    self._in_flight_calls.clear()
                    if isinstance(result, Mapping) and (
                        result.get("approval_required") is True
                        or result.get("status") == "approval_required"
                    ):
                        approval_encountered = True
                        approval_required = True
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total,
                        status="approval_required" if approval_encountered else "active",
                        reason="owner_approval_required" if approval_encountered else None,
                    )

            if tool_guidance:
                messages.append({
                    "role": "system",
                    "content": (
                        "Deterministic tool-result guidance (use the matched results above; "
                        "do not repeat the failed or successful call):\\n- "
                        + "\\n- ".join(tool_guidance[-8:])
                    ),
                })
                self._checkpoint(
                    task_id=task_id, messages=messages, model=model, turns=turns,
                    tool_calls=tool_calls_total, status="active",
                )

            if approval_required:
                return AgentResult(
                    "approval_required", last_content, model, turns,
                    tool_calls_total, messages, "owner_approval_required"
                )

            # A real tool failure is only a strategy-change signal and never
            # pauses the owner's work cycle. Consecutive calls rejected by the
            # exact-duplicate guard are different: the model is spending turns
            # retrying the same blocked request with no new action at all.
            if self._repeat_guard_streak >= self.repeat_failure_limit:
                reason = "repeated_identical_tool_failure"
                self._repeat_guard_streak = 0
                messages.append({
                    "role": "system",
                    "content": (
                        "REPEATED DUPLICATE-CALL GUARD: the model requested the same already-blocked "
                        "tool call " + str(self.repeat_failure_limit) + " more times without doing "
                        "new work. Pausing this task so it does not spin on an unproductive call."
                    ),
                })
                self._checkpoint(
                    task_id=task_id, messages=messages, model=model, turns=turns,
                    tool_calls=tool_calls_total, status="paused", reason=reason,
                )
                return AgentResult(
                    "paused", last_content, model, turns,
                    tool_calls_total, messages, reason,
                )

            # Stop a model that keeps issuing the exact same failed tool call,
            # or the same tool failing the same way with only its arguments
            # changed. Only signatures that failed during THIS turn count:
            # counts restored from an earlier pause must not re-pause a task
            # whose latest tool batch did not fail.
            with self._failure_lock:
                repeated = [
                    (signature, self._failure_counts.get(signature, 0))
                    for signature in self._turn_failure_signatures
                    if self._failure_counts.get(signature, 0) >= (
                        self._FAMILY_RESET_AT if signature.startswith("family:")
                        else self.repeat_failure_limit
                    )
                ]
            if repeated:
                # This guard is diagnostic only. Reset the exhausted streak so
                # another bad attempt can be surfaced later, but never pause or
                # return from the owner's active work cycle because a tool failed.
                failure_summary = []
                with self._failure_lock:
                    for signature, count in repeated:
                        failure_summary.append(str(count) + " occurrence(s)")
                        self._failure_counts[signature] = 0
                    self._turn_failure_signatures.clear()
                messages.append({
                    "role": "system",
                    "content": (
                        "REPEATED TOOL FAILURE GUARD: " + "; ".join(failure_summary) + ". "
                        "This is NOT a stop condition. Keep the current work cycle active and continue. "
                        "Do not repeat the failed call or make cosmetic argument changes. Inspect the "
                        "actual error and current application state, then use a materially different "
                        "tool or strategy, repair the underlying issue, or clearly record the blocker "
                        "while continuing any remaining useful work. Never mark the task complete just "
                        "because a tool failed. Only an explicit owner stop request or the normal global "
                        "runtime/resource safeguards may end the cycle."
                    ),
                })
                self._checkpoint(
                    task_id=task_id, messages=messages, model=model, turns=turns,
                    tool_calls=tool_calls_total, status="active",
                )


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
            elif field in {"objects", "tasks"}:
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
