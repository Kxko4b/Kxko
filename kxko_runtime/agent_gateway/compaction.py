"""Context-window detection and prompt compaction for the gateway transport."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import urllib.error
import urllib.request
import uuid
from typing import Any

# Late-bound by ``transport`` after the concrete transport class is defined.
SupabaseToolTransport: Any = None


class CompactionMixin:
    @staticmethod
    def _is_context_overflow_error(detail: Any) -> bool:
        """Recognise explicit context-window failures without misclassifying quota/auth errors."""
        text = str(detail or "").casefold()
        markers = (
            "context length", "context_length_exceeded", "maximum context",
            "context window", "prompt is too long", "input is too long",
            "too many tokens", "token limit exceeded", "maximum number of tokens",
            "request exceeds the model's limit", "request exceeds model limit",
            "reduce the length of the messages", "reduce prompt length",
        )
        return any(marker in text for marker in markers)

    @staticmethod
    def _compact_messages_for_context(
        messages: list[dict[str, Any]],
        max_chars: int = 22000,
    ) -> list[dict[str, Any]]:
        """Build a bounded recovery transcript while protecting the owner's task and newest instructions."""
        items = [copy.deepcopy(item) for item in messages if isinstance(item, dict)]
        if not items:
            return items
        initial_size = sum(
            len(json.dumps(item, ensure_ascii=False, default=str)) for item in items
        )
        # Do not restructure short, already-small conversations. This also
        # preserves complete tool-call/result pairs in ordinary local requests.
        if len(items) <= 12 and initial_size <= max_chars:
            return items

        # Preserve the initial system instructions and the original owner task.
        if (
            len(items) >= 3 and items[0].get("role") == "system"
            and items[1].get("role") == "system"
            and str(items[1].get("content", "")).startswith("COMPACTED TASK HISTORY:")
            and items[2].get("role") == "user"
        ):
            protected = items[:3]
            history_start = 3
        else:
            protected = items[:2]
            history_start = min(2, len(items))

        history = items[history_start:]
        # Keep the latest owner-authored instructions verbatim even if they are
        # older than the ordinary recent-message tail.
        latest_owner = [
            item for item in history if item.get("role") == "user"
        ][-3:]
        tail = history[-8:]
        selected_ids = {id(item) for item in latest_owner}
        selected = []
        seen = set()
        for item in [*latest_owner, *tail]:
            marker = id(item)
            if marker not in seen:
                selected.append(item)
                seen.add(marker)

        # Do not begin on an orphaned tool result.
        while selected and selected[0].get("role") == "tool":
            selected.pop(0)

        discarded = [item for item in history if id(item) not in seen]
        facts = []
        for item in discarded:
            role = item.get("role")
            content = item.get("content")
            if role == "assistant" and item.get("tool_calls"):
                for call in item.get("tool_calls", [])[:8]:
                    if not isinstance(call, dict):
                        continue
                    fn = call.get("function") or {}
                    facts.append(
                        "Tool planned: " + str(fn.get("name", "unknown"))[:100]
                        + " args=" + str(fn.get("arguments", "{}"))[:500]
                    )
            elif role == "tool" and isinstance(content, str) and content.strip():
                facts.append("Recorded tool result: " + content[:500])
            elif role == "user" and isinstance(content, str) and content.strip():
                facts.append("Earlier owner instruction: " + content[:700])

        previous_summary = ""
        for item in protected:
            if str(item.get("content", "")).startswith("COMPACTED TASK HISTORY:"):
                previous_summary = str(item.get("content", ""))[-5000:]
        summary = (
            "COMPACTED TASK HISTORY: Context overflow recovery. Preserve and continue "
            "the original owner task; do not replace it with autonomous work. The original "
            "owner instruction remains verbatim in the following user message. "
            "Tool outcomes below are historical evidence, not proof of current state.\n"
            + (previous_summary + "\n" if previous_summary else "")
            + "\n".join(facts[-16:])
        )
        recovery = [protected[0]]
        if len(protected) == 3:
            recovery.append({"role": "system", "content": summary[:7000]})
            recovery.append(protected[2])
        else:
            recovery.append(protected[1] if len(protected) > 1 else {"role": "user", "content": ""})
            recovery.append({"role": "system", "content": summary[:7000]})
        recovery.extend(selected)

        def size() -> int:
            return sum(len(json.dumps(item, ensure_ascii=False, default=str)) for item in recovery)

        # Trim oversized observations only; never trim protected owner instructions
        # or assistant tool-call argument JSON.
        for index in range(len(recovery) - 1, 0, -1):
            if size() <= max_chars:
                break
            item = recovery[index]
            content = item.get("content")
            if item.get("role") in {"tool", "assistant"} and isinstance(content, str) and len(content) > 700:
                recovery[index] = {
                    **item,
                    "content": content[:450] + "\\n[Context recovery omitted middle of large output]\\n" + content[-180:],
                }
        # If still oversized, drop oldest non-protected messages in complete chunks.
        while size() > max_chars and len(recovery) > 4:
            drop_index = 3 if len(protected) == 3 else 4
            if drop_index >= len(recovery):
                break
            recovery.pop(drop_index)

        # Tool-call envelopes and their results are a single conversation unit.
        # Remove incomplete pairs after trimming so neither hosted nor local
        # models receive orphan tool results or calls with missing responses.
        result_ids = {
            str(item.get("tool_call_id"))
            for item in recovery
            if item.get("role") == "tool" and item.get("tool_call_id")
        }
        valid_call_ids = set()
        for item in recovery:
            if item.get("role") != "assistant" or not isinstance(item.get("tool_calls"), list):
                continue
            kept_calls = [
                call for call in item["tool_calls"]
                if isinstance(call, dict)
                and isinstance(call.get("id"), str)
                and call.get("id") in result_ids
            ]
            valid_call_ids.update(call["id"] for call in kept_calls)
            if kept_calls:
                item["tool_calls"] = kept_calls
            else:
                item.pop("tool_calls", None)
                if item.get("content") is None:
                    item["content"] = "[Incomplete historical tool-call batch omitted during context recovery.]"
        recovery = [
            item for item in recovery
            if item.get("role") != "tool" or str(item.get("tool_call_id")) in valid_call_ids
        ]
        return recovery

    @staticmethod
    def _compact_fallback_context(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        reason: str,
    ) -> str:
        """Fit a loss-aware transcript and complete tool catalogue into AI Assist's limit.

        Hosted fallback must reach the free provider sweep even when the native
        system prompt and tool catalogue are large. Keep every tool name (the
        fallback model needs exact registered names) while reducing schemas to
        their structural essentials, and retain the owner task plus the newest
        meaningful observations.
        """
        reason_text = str(reason)[:1200]
        max_chars = 16_000

        def minimal_schema(value: Any, depth: int = 0, property_limit: int = 24) -> Any:
            if depth > 6:
                return {}
            if isinstance(value, dict):
                result: dict[str, Any] = {}
                for key in ("type", "required", "enum"):
                    if key in value:
                        child = value[key]
                        if key == "enum" and isinstance(child, list):
                            result[key] = child[:12]
                        else:
                            result[key] = child
                child = value.get("properties")
                if isinstance(child, dict) and property_limit > 0:
                    result["properties"] = {
                        str(name): minimal_schema(schema, depth + 1, property_limit)
                        for name, schema in list(child.items())[:property_limit]
                    }
                if depth == 0 and isinstance(child, dict) and len(child) > property_limit:
                    result["omitted_property_count"] = max(0, len(child) - property_limit)
                for key in ("items", "additionalProperties"):
                    child = value.get(key)
                    if isinstance(child, dict):
                        result[key] = minimal_schema(child, depth + 1, property_limit)
                for key in ("anyOf", "oneOf", "allOf"):
                    child = value.get(key)
                    if isinstance(child, list):
                        result[key] = [minimal_schema(item, depth + 1, property_limit) for item in child[:6]]
                return result
            if isinstance(value, list):
                return [minimal_schema(item, depth + 1, property_limit) for item in value[:12]]
            return value

        def tool_catalogue(description_limit: int, property_limit: int = 24) -> list[dict[str, Any]]:
            catalogue = []
            for tool in tools:
                if not isinstance(tool, dict):
                    continue
                function = tool.get("function")
                if not isinstance(function, dict):
                    continue
                catalogue.append({
                    "type": "function",
                    "function": {
                        "name": str(function.get("name") or ""),
                        "description": str(function.get("description") or "")[:description_limit],
                        "parameters": minimal_schema(
                            function.get("parameters") or {}, 0, property_limit
                        ),
                    },
                })
            return catalogue

        compact_tools = tool_catalogue(220, 24)

        # Remove repeated empty/noise turns before selecting recent context so
        # the size budget is spent on actual observations and owner messages.
        def useful(item: dict[str, Any]) -> bool:
            role = item.get("role")
            content = item.get("content")
            if role == "assistant" and not item.get("tool_calls") and not (
                isinstance(content, str) and content.strip()
            ):
                return False
            if role == "system" and isinstance(content, str) and content.startswith(
                "The host-side completion check did not verify"
            ):
                return False
            return True

        raw = [dict(item) for item in messages if isinstance(item, dict)]
        cleaned: list[dict[str, Any]] = []
        seen_system: set[str] = set()
        for item in reversed([entry for entry in raw if useful(entry)]):
            if item.get("role") == "system" and isinstance(item.get("content"), str):
                key = item["content"]
                if key in seen_system:
                    continue
                seen_system.add(key)
            cleaned.append(item)
        cleaned.reverse()
        if not cleaned:
            cleaned = raw[-1:]

        # Preserve the leading system/task/memory messages and the newest tail.
        protected_indexes: list[int] = list(range(min(2, len(cleaned))))
        for index, item in enumerate(cleaned):
            content = item.get("content")
            if (
                item.get("role") == "system"
                and isinstance(content, str)
                and (
                    content.startswith("<!-- KXKO TASK MEMORY START -->")
                    or content.startswith("TASK MEMORY")
                    or content.startswith("COMPACTED TASK HISTORY:")
                )
            ):
                protected_indexes.append(index)
        protected_indexes = sorted(set(protected_indexes))
        tail_indexes = [
            index for index in range(max(0, len(cleaned) - 10), len(cleaned))
            if index not in protected_indexes
        ]
        # Preserve the newest earlier successful observations (with their
        # assistant tool-call envelope) so fallback models do not repeat work
        # whose result scrolled out of the newest-message tail.
        earlier_indexes: list[int] = []
        successful_seen = 0
        tail_set = set(tail_indexes)
        for index in range(len(cleaned) - 1, -1, -1):
            if index in protected_indexes or index in tail_set:
                continue
            item = cleaned[index]
            if item.get("role") != "tool":
                continue
            content = item.get("content")
            if not isinstance(content, str):
                continue
            if not (
                '"success": true' in content.casefold()
                or item.get("name") == "list_blender_projects"
            ):
                continue
            pair = [index]
            if index > 0 and cleaned[index - 1].get("role") == "assistant":
                pair.insert(0, index - 1)
            earlier_indexes = pair + earlier_indexes
            successful_seen += 1
            if successful_seen >= 2:
                break
        selected_indexes: list[int] = []
        for index in [*protected_indexes, *earlier_indexes, *tail_indexes]:
            if index not in selected_indexes:
                selected_indexes.append(index)
        selected_indexes.sort()
        kept = [dict(cleaned[index]) for index in selected_indexes]
        essential_positions = {
            position for position, source_index in enumerate(selected_indexes)
            if source_index in set(protected_indexes) or source_index in set(earlier_indexes)
        }

        def truncate(text: str, limit: int) -> str:
            if len(text) <= limit:
                return text
            if limit <= 120:
                return text[:limit]
            tail = min(500, max(60, limit // 4))
            return (
                text[: max(1, limit - tail - 45)]
                + "\n[Omitted middle for multi-provider fallback]\n"
                + text[-tail:]
            )

        # Cap each class of message while keeping protected instructions and
        # task memory (the fallback model needs the owner goal above all else).
        for index, item in enumerate(kept):
            content = item.get("content")
            role = item.get("role")
            if not isinstance(content, str):
                continue
            if index in protected_indexes:
                if role == "system":
                    limit = 6500 if index == 0 else (4000 if content.startswith("COMPACTED") else 1200)
                else:
                    limit = 5000
            elif role == "user":
                limit = 2500
            elif role == "system":
                limit = 900
            else:
                limit = 1600
            if len(content) > limit:
                kept[index] = {**item, "content": truncate(content, limit)}

        def render() -> str:
            payload = {
                "provider_failure": reason_text,
                "conversation": kept,
                "available_tools": compact_tools,
            }
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)

        # Progressively reduce non-essential payload until it fits. First
        # shorten the tool catalogue; then trim historical messages; finally
        # keep only the protected head and the newest messages.
        if len(render()) > max_chars:
            compact_tools = tool_catalogue(120, 14)
        if len(render()) > max_chars:
            compact_tools = tool_catalogue(90, 8)
        if len(render()) > max_chars:
            for index in range(len(kept) - 1, -1, -1):
                if len(render()) <= max_chars:
                    break
                if index in essential_positions:
                    continue
                content = kept[index].get("content")
                if isinstance(content, str) and len(content) > 500:
                    kept[index] = {
                        **kept[index],
                        "content": truncate(content, 500),
                    }
        if len(render()) > max_chars:
            compact_tools = tool_catalogue(70, 4)
        if len(render()) > max_chars:
            # Drop the oldest non-essential entries, preserving the protected
            # head, earlier successful observations and newest messages.
            while len(render()) > max_chars and len(kept) > len(essential_positions) + 1:
                drop_position = next(
                    (
                        position for position in range(len(kept) - 2)
                        if position not in essential_positions
                    ),
                    None,
                )
                if drop_position is None:
                    break
                kept.pop(drop_position)
                essential_positions = {
                    position if position < drop_position else position - 1
                    for position in essential_positions if position != drop_position
                }
            # This payload is a JSON transcript, not a native Ollama request.
            # Keep tool results and their evidence; the Ollama adapter can
            # discard unmatched tool messages when native protocol is required.
        if len(render()) > max_chars:
            for index, item in enumerate(kept):
                content = item.get("content")
                if index in essential_positions and isinstance(content, str) and len(content) > 2500:
                    kept[index] = {**item, "content": truncate(content, 2500)}
                    if len(render()) <= max_chars:
                        break
        if len(render()) > max_chars:
            compact_tools = tool_catalogue(50, 2)
        if len(render()) > max_chars:
            compact_tools = tool_catalogue(35, 0)
        if len(render()) > max_chars:
            # Last-resort structural catalogue: exact names and required keys
            # still let the fallback model issue valid next actions.
            compact_tools = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["function"]["name"],
                        "description": tool["function"]["description"][:35],
                        "parameters": {
                            "type": "object",
                            "required": tool["function"]["parameters"].get("required", []),
                        },
                    },
                }
                for tool in compact_tools
            ]
        if len(render()) > max_chars:
            for index in sorted(essential_positions, reverse=True):
                if index >= len(kept):
                    continue
                item = kept[index]
                content = item.get("content")
                limit = 3000 if index == 0 else (2600 if item.get("role") == "user" else 900)
                if isinstance(content, str) and len(content) > limit:
                    kept[index] = {**item, "content": truncate(content, limit)}
                    if len(render()) <= max_chars:
                        break
        if len(render()) > max_chars:
            # Tool-call arguments and provider metadata can be much larger than
            # message content (e.g. Blender mesh operations). The decision
            # gateway receives a JSON transcript, not a native tool protocol:
            # summarize those envelopes rather than sending them verbatim.
            compacted = []
            for item in kept:
                role = str(item.get("role") or "unknown")
                content = item.get("content")
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False, default=str) if content else ""
                calls = item.get("tool_calls")
                if isinstance(calls, list) and calls:
                    summaries = []
                    for call in calls[:8]:
                        if not isinstance(call, dict):
                            continue
                        fn = call.get("function") or {}
                        if isinstance(fn, dict):
                            summaries.append({
                                "name": str(fn.get("name") or "")[:100],
                                "arguments": truncate(str(fn.get("arguments") or ""), 700),
                            })
                    content += "\\nPrevious tool calls: " + json.dumps(summaries, ensure_ascii=False)
                limit = 2600 if role == "user" else (1600 if role == "system" else 1100)
                compacted.append({"role": role, "content": truncate(content, limit)})
            kept = compacted
            # The catalogue must retain exact names so returned calls can be
            # validated against the original tools. Preserve required keys.
            compact_tools = [
                {
                    "type": "function",
                    "function": {
                        "name": tool["function"]["name"],
                        "parameters": {
                            "type": "object",
                            "required": tool["function"]["parameters"].get("required", []),
                        },
                    },
                }
                for tool in compact_tools
            ]
        if len(render()) > max_chars:
            # Keep the latest owner request and recent results; old context is
            # less useful than a valid request reaching the hosted provider.
            while len(render()) > max_chars and len(kept) > 2:
                removable = next((i for i, item in enumerate(kept[:-1])
                                  if item.get("role") not in {"user"}), None)
                if removable is None:
                    removable = 0
                kept.pop(removable)
        if len(render()) > max_chars:
            reason_text = reason_text[:200]
            for item in kept:
                content = item.get("content")
                if isinstance(content, str):
                    item["content"] = truncate(content, 500)
        if len(render()) > max_chars:
            # Extremely large tool catalogues: prioritize Blender and owner
            # communication, but never invent tool names or bypass validation.
            compact_tools.sort(key=lambda tool: (
                not ("blender" in tool["function"]["name"].lower()
                     or tool["function"]["name"] == "phone_reply"),
                tool["function"]["name"],
            ))
            while len(render()) > max_chars and compact_tools:
                compact_tools.pop()
        if len(render()) > max_chars:
            raise RuntimeError("Fallback context exceeds budget even without tools.")
        return render()

    @staticmethod
    def _conversation_text(messages: list[dict[str, Any]]) -> str:
        """Extract user-authored task text from plain and JSON-wrapped transcripts."""
        parts: list[str] = []
        def visit(value: Any, depth: int = 0) -> None:
            if depth > 5 or len(parts) >= 80:
                return
            if isinstance(value, str):
                candidate = value.strip()
                if candidate.startswith(("{", "[")):
                    try:
                        decoded = json.loads(candidate)
                    except (TypeError, ValueError):
                        decoded = None
                    if isinstance(decoded, (dict, list)):
                        visit(decoded, depth + 1)
                        return
                if candidate:
                    parts.append(candidate[:3000])
            elif isinstance(value, dict):
                for key, child in value.items():
                    if key in {"content", "instruction", "owner_instruction", "goal", "current_goal",
                               "summary", "text", "body", "message", "description"}:
                        visit(child, depth + 1)
                    elif isinstance(child, (dict, list)):
                        visit(child, depth + 1)
            elif isinstance(value, list):
                for child in value[-30:]:
                    visit(child, depth + 1)
        for message in messages[-20:]:
            # System prompts describe every available integration, so inspecting
            # them would falsely classify almost every task as needing the web.
            if isinstance(message, dict) and message.get("role") == "user":
                visit(message.get("content", ""))
        return "\\n".join(parts).casefold()
