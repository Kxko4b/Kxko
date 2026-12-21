"""Durable task memory, failure lessons and conversation compaction."""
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


class AgentMemoryMixin:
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
