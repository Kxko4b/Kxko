"""Continuous tool-use agent session loop."""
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

try:
    from desktop_runtime import publish_runtime_event
except Exception:  # Runtime telemetry must never prevent agent execution.
    publish_runtime_event = None

from .types import AgentResult, ToolSpec
from .policy import AgentPolicyMixin
from .memory import AgentMemoryMixin
from .execution import AgentExecutionMixin


_TOOL_UNAVAILABLE_CLAIM = re.compile(
    r"(?:tools?|functions?|toolset|integrations?).{0,100}"
    r"(?:not available|unavailable|missing|not compatible|not registered|do not support)"
    r"|(?:not available|unavailable|missing|not compatible|not registered)"
    r".{0,100}(?:tools?|functions?|toolset|integrations?)"
    r"|can't proceed.{0,100}(?:tools?|functions?|toolset|integrations?)",
    re.IGNORECASE | re.DOTALL,
)


class ContinuousToolAgent(AgentPolicyMixin, AgentMemoryMixin, AgentExecutionMixin):
    """Run one task as one model conversation with as many tool turns as needed.

    There is no small fixed action-cycle count. The large call/turn ceilings and
    wall clock are emergency runaway guards, not a workflow step budget.
    """

    _FAMILY_WARNING_AT = 3
    _FAMILY_RESET_AT = 6
    _TASK_MEMORY_START = "<!-- KXKO TASK MEMORY START -->"
    _TASK_MEMORY_END = "<!-- KXKO TASK MEMORY END -->"
    _TASK_MEMORY_LIMIT = 40

    def __init__(
        self,
        *,
        transport: Callable[[list[dict[str, Any]], list[dict[str, Any]], str | None], Mapping[str, Any]],
        tools: Iterable[ToolSpec],
        execute_tool: Callable[[str, dict[str, Any]], Any],
        escalate_problem: Callable[[dict[str, Any]], Any] | None = None,
        checkpoint: Callable[[dict[str, Any]], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        stop_reason: Callable[[], str] | None = None,
        resource_check: Callable[[], Any] | None = None,
        verify_completion: Callable[[list[dict[str, Any]], str], Any] | None = None,
        is_tool_failure: Callable[[Any], bool] | None = None,
        before_tool_execute: Callable[[dict[str, Any]], None] | None = None,
        poll_owner_messages: Callable[[], Iterable[Mapping[str, Any]]] | None = None,
        owner_message_pending: Callable[[str], bool] | None = None,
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
        self.stop_reason = stop_reason or (lambda: "cancelled_by_owner")
        self.resource_check = resource_check
        self.verify_completion = verify_completion
        self.is_tool_failure = is_tool_failure or self._is_failure
        self.before_tool_execute = before_tool_execute
        self.poll_owner_messages = poll_owner_messages
        self.owner_message_pending = owner_message_pending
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
    def _publish_progress(summary: str, *, action: str, outcome: str, task_id: str | None = None, call_id: str = "") -> None:
        """Emit bounded, user-safe operational progress (never chain-of-thought)."""
        if publish_runtime_event is None:
            return
        try:
            publish_runtime_event("step", {
                "summary": summary, "action": action, "outcome": outcome,
                "task_id": task_id or "", "call_id": call_id,
            })
        except Exception:
            pass

    @staticmethod
    def _progress_tool_label(name: str) -> str:
        """Turn an internal tool identifier into a readable activity label."""
        value = re.sub(r"[_-]+", " ", str(name or "tool")).strip()
        value = re.sub(r"\s+", " ", value)
        return value[:1].upper() + value[1:] if value else "Tool action"

    @staticmethod
    def _progress_call_label(call: Mapping[str, Any]) -> str:
        """Describe the action and optional target, without exposing command contents."""
        name = str(call.get("name") or "tool")
        label = ContinuousToolAgent._progress_tool_label(name)
        args = call.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                args = {}
        if isinstance(args, Mapping):
            target = args.get("project_name") or args.get("project") or args.get("path") or args.get("file_path")
            if isinstance(target, str) and len(target) < 140 and not any(x in target.lower() for x in ("token", "secret", "password", "sk-")):
                label += " · " + target
        return label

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
        repo_root = Path(__file__).resolve().parents[2]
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
        # A Blender modeling request requires a geometry mutation, not just
        # a plan, an inventory, or an unrelated file write.
        owner_instruction = self._latest_owner_instruction(task).casefold()
        self._requires_blender_geometry = bool(
            self._task_is_new_blender_model
            or (
                ("blender" in owner_instruction or ".blend" in owner_instruction
                 or "br648" in owner_instruction)
                and re.search(r"\b(?:model|modeling|modelling|build|create|continue|edit|modify|improve|refine|add|fix)\b", owner_instruction)
            )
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
        # Recovery nudges live in the durable transcript. Restore their count
        # across process/session restarts so a stalled Blender task does not
        # append the same two instructions on every scheduler dispatch.
        if self._requires_blender_geometry:
            self._concrete_progress_nudges = min(
                2,
                sum(
                    1 for message in messages
                    if isinstance(message, Mapping)
                    and message.get("role") == "system"
                    and "The owner requested Blender modeling, but no successful Blender geometry" in str(message.get("content") or "")
                ),
            )
        # Public work updates are short action summaries, not private reasoning.
        if messages and messages[0].get("role") == "system":
            messages[0] = {
                **messages[0],
                "content": str(messages[0].get("content") or "") + (
                    "\n\nPUBLIC CHAT PROGRESS: When using tools, include a brief user-facing "
                    "commentary sentence in your ordinary assistant content alongside the tool call. "
                    "Describe the concrete action you are about to take and its purpose, e.g. "
                    "'I’ll inspect the BR648 body dimensions before editing the mesh.' "
                    "After results, briefly report meaningful findings and the next action. "
                    "Do not include private reasoning, hidden analysis, secrets, or claims of "
                    "success before verification. Continue the task using tools; give the final "
                    "answer only when finished or genuinely blocked."
                ),
            }
        cycle_task_id = str(task_id or ("task-" + str(time.time_ns())))
        self._publish_progress("V2 agent task started", action="agent_task", outcome="started", task_id=cycle_task_id)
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
        tool_availability_corrections = 0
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
                reason = str(self.stop_reason() or "cancelled_by_owner")[:200]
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
                # A critical-resource wait must be bounded. Keep polling the
                # owner and allow a short recovery window, but never leave a
                # persistent task spinning forever when memory cannot recover.
                resource_wait_checks = 0
                while (
                    isinstance(resource_state, Mapping)
                    and resource_state.get("allow_work") is False
                    and resource_state.get("wait_for_recovery") is True
                ):
                    resource_wait_checks += 1
                    if resource_wait_checks >= 3:
                        resource_state = dict(resource_state)
                        resource_state["wait_for_recovery"] = False
                        resource_state["reason"] = (
                            str(resource_state.get("reason") or "critical resource pressure")
                            + "; recovery was not observed after 3 consecutive samples"
                        )
                        break
                    messages = self._inject_live_owner_messages(
                        task_id=task_id, messages=messages, model=model,
                        turns=turns, tool_calls=tool_calls_total,
                    )
                    if self.should_stop():
                        reason = str(self.stop_reason() or "cancelled_by_owner")[:200]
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
                reason = str(self.stop_reason() or "cancelled_by_owner")[:200]
                self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                 tool_calls=tool_calls_total, status="cancelled", reason=reason)
                return AgentResult("cancelled", last_content, model, turns, tool_calls_total, messages, reason)

            try:
                messages = self._sync_task_memory_prompt(messages)
                messages = self._compact_messages(messages)
                response = self._transport_with_owner_poll(messages, tools, model)
                assistant, returned_model, finish_reason = self._extract_message(response)
                model = returned_model or model
                # The in-flight transport may already have buffered a replacement.
                # Stop before dispatching any tool calls from the stale response.
                if self.should_stop():
                    messages = self._inject_live_owner_messages(
                        task_id=task_id, messages=messages, model=model,
                        turns=turns, tool_calls=tool_calls_total,
                    )
                    reason = str(self.stop_reason() or "cancelled_by_owner")[:200]
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="cancelled", reason=reason,
                    )
                    return AgentResult(
                        "cancelled", last_content, model, turns,
                        tool_calls_total, messages, reason,
                    )
            except Exception as error:
                if self.should_stop():
                    messages = self._inject_live_owner_messages(
                        task_id=task_id, messages=messages, model=model,
                        turns=turns, tool_calls=tool_calls_total,
                    )
                    reason = str(self.stop_reason() or "cancelled_by_owner")[:200]
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="cancelled", reason=reason,
                    )
                    return AgentResult(
                        "cancelled", last_content, model, turns,
                        tool_calls_total, messages, reason,
                    )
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
                        if os.environ.get("KXKO_DEBUG_PROVIDER_ROUTING", "").strip().casefold() in {"1", "true", "yes", "on"}:
                            print("KXKO PROVIDER DIAGNOSTICS:", diagnostic)
                        reason = "model_transport_failed_after_nvidia_escalation"
                        self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                         tool_calls=tool_calls_total, status="paused", reason=reason)
                        return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)
                else:
                    diagnostic = str(error)[:2200]
                    if os.environ.get("KXKO_DEBUG_PROVIDER_ROUTING", "").strip().casefold() in {"1", "true", "yes", "on"}:
                        print("KXKO PROVIDER DIAGNOSTICS:", diagnostic)
                    reason = "model_transport_failed"
                    self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                     tool_calls=tool_calls_total, status="paused", reason=reason)
                    return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)

            turns += 1
            last_content = str(assistant.get("content") or "")
            # Publish observable work status only; never expose model reasoning text.
            self._publish_progress(
                f"Model turn {turns} completed; checking the response and available actions.",
                action="agent_turn", outcome="working", task_id=cycle_task_id,
            )
            try:
                calls = self._tool_calls(assistant)
                # Surface only the assistant's public progress commentary, never
                # provider reasoning fields or hidden reasoning tokens.
                if calls and last_content.strip():
                    try:
                        if publish_runtime_event is not None:
                            publish_runtime_event("plan", {
                                "summary": last_content.strip()[:700],
                                "task_id": cycle_task_id,
                            })
                    except Exception:
                        pass
                if finish_reason == "tool_calls" and not calls:
                    raise ValueError("The provider declared tool_calls but returned no native tool calls.")
                if finish_reason == "function_call" and not calls:
                    raise ValueError("The provider returned a legacy function_call instead of the native tools schema.")
                if calls:
                    names = ", ".join(dict.fromkeys(str(call.get("name") or "tool") for call in calls))[:240]
                    self._publish_progress(
                        f"Using {len(calls)} tool action(s): {names}",
                        action="tool_batch", outcome="started", task_id=cycle_task_id,
                    )
                else:
                    self._publish_progress(
                        "No further tool action was requested; preparing the response.",
                        action="agent_response", outcome="working", task_id=cycle_task_id,
                    )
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

            # Small local models sometimes hallucinate that a required tool is
            # missing even though it is present in the native tool schema. Do not
            # pass that false claim to the owner as a final answer.
            if not calls and _TOOL_UNAVAILABLE_CLAIM.search(last_content):
                owner_text = "\n".join(
                    str(message.get("content") or "")
                    for message in messages
                    if message.get("role") == "user"
                ).casefold()
                blender_tools = sorted(
                    name for name in self.tool_specs
                    if name in {
                        "create_blender_scene", "add_blender_objects",
                        "inspect_blender_file", "add_blender_objects_to_file",
                        "blender_edit", "list_blender_projects",
                    }
                )
                if "blender" in owner_text and blender_tools:
                    messages.append(assistant)
                    tool_availability_corrections += 1
                    if tool_availability_corrections > 2:
                        reason = "repeated_false_tool_unavailable_claim"
                        self._checkpoint(
                            task_id=task_id, messages=messages, model=model, turns=turns,
                            tool_calls=tool_calls_total, status="paused", reason=reason,
                        )
                        return AgentResult(
                            "paused", last_content, model, turns,
                            tool_calls_total, messages, reason,
                        )
                    messages.append({
                        "role": "system",
                        "content": (
                            "TOOL AVAILABILITY CORRECTION: this session's native tool registry "
                            "contains these callable Blender tools: "
                            + ", ".join(blender_tools)
                            + ". They are available now. list_custom_tools is only for "
                            "self-authored tools and is not the native tool inventory. "
                            "Your previous statement that the tools are missing or incompatible "
                            "was unsupported. Do not ask the owner to register tools. Use the "
                            "exact schema: create_blender_scene requires "
                            "{scene:{name,objects:[...]}}; put mesh vertices/faces inside an "
                            "object with type='mesh'. For an existing file, use "
                            "inspect_blender_file then blender_edit on that same file. "
                            "Make a real tool call now, or report a concrete error returned "
                            "by a tool that you actually called."
                        ),
                    })
                    self._checkpoint(
                        task_id=task_id, messages=messages, model=model, turns=turns,
                        tool_calls=tool_calls_total, status="active",
                        reason="correcting_false_tool_unavailable_claim",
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

                if self._requires_blender_geometry and self._successful_blender_mutation_count == 0:
                    if self._concrete_progress_nudges < 2:
                        self._concrete_progress_nudges += 1
                        messages.append({
                            "role": "system",
                            "content": (
                                "The owner requested Blender modeling, but no successful Blender geometry "
                                "write is recorded. Do not claim completion or repeat inspection. Use the "
                                "existing project evidence to make a substantive geometry change with a "
                                "Blender editing tool, save it, and inspect the result. If blocked, identify "
                                "the actual error or missing permission rather than claiming success."
                            ),
                        })
                        self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                         tool_calls=tool_calls_total, status="active",
                                         reason="blender_geometry_required")
                        continue
                    reason = "blender_geometry_not_changed"
                    self._checkpoint(task_id=task_id, messages=messages, model=model, turns=turns,
                                     tool_calls=tool_calls_total, status="paused", reason=reason)
                    return AgentResult("paused", last_content, model, turns, tool_calls_total, messages, reason)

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
                for call in calls:
                    self._publish_progress(
                        self._progress_call_label(call),
                        action="tool", outcome="started", task_id=cycle_task_id, call_id=str(call.get("id") or ""),
                    )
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
                            try:
                                failed = bool(self.is_tool_failure(result))
                            except Exception:
                                failed = isinstance(result, Mapping) and result.get("success") is False
                            self._publish_progress(
                                self._progress_call_label(executed_call) + (" failed" if failed else " completed"),
                                action="tool", outcome="failed" if failed else "completed",
                                task_id=cycle_task_id, call_id=str(executed_call.get("id") or ""),
                            )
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
                    self._publish_progress(
                        self._progress_call_label(call),
                        action="tool", outcome="started", task_id=cycle_task_id, call_id=str(call.get("id") or ""),
                    )
                    executed_call, result = self._execute_one_with_owner_poll(call)
                    try:
                        failed = bool(self.is_tool_failure(result))
                    except Exception:
                        failed = isinstance(result, Mapping) and result.get("success") is False
                    self._publish_progress(
                        self._progress_call_label(executed_call) + (" failed" if failed else " completed"),
                        action="tool", outcome="failed" if failed else "completed",
                        task_id=cycle_task_id, call_id=str(executed_call.get("id") or ""),
                    )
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

            # Repeated duplicate requests are a model-recovery problem, not a
            # reason to abandon the owner's task. The execution guard has already
            # prevented the repeated side effect and returned the prior/block result.
            # Tell the model explicitly to change strategy, checkpoint the live task,
            # and let the next model turn continue. Emergency turn/time limits remain
            # the outer runaway protection; ordinary duplicate loops do not pause work.
            if self._repeat_guard_streak >= self.repeat_failure_limit:
                blocked_count = self._repeat_guard_streak
                self._repeat_guard_streak = 0
                messages.append({
                    "role": "system",
                    "content": (
                        "MANDATORY DUPLICATE-CALL RECOVERY: you have repeatedly requested "
                        + str(blocked_count)
                        + " tool call(s) that the execution guard blocked as duplicates. "
                        "The blocked operation was NOT executed again. Do not call that same "
                        "tool with the same effective arguments, and do not claim the task is "
                        "complete. Continue the owner's original task now: use the existing "
                        "tool result and inspected evidence, choose a genuinely different "
                        "diagnostic or implementation action, or correct the underlying "
                        "arguments/method. If the tool itself is unavailable, try another "
                        "relevant capability. Only ask the owner if a real decision or missing "
                        "input prevents progress. This is a recovery notice, NOT a task stop."
                    ),
                })
                self._checkpoint(
                    task_id=task_id, messages=messages, model=model, turns=turns,
                    tool_calls=tool_calls_total, status="active",
                    reason="duplicate_call_recovery",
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


# Bind the forward reference used by policy mixin staticmethod calls.
from . import policy as _policy  # noqa: E402

_policy.ContinuousToolAgent = ContinuousToolAgent
