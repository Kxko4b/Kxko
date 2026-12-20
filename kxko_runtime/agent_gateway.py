"""Client for Kxko's staged multi-provider tool-use gateway."""
from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
import uuid
from typing import Any


class SupabaseToolTransport:
    """Use native OpenRouter tools first, then the multi-provider decision gateway.

    The native tool endpoint currently uses OpenRouter's tool-capable catalogue.
    If that route is unavailable, the secondary AI Assist endpoint can obtain a
    structured next-action decision from the other configured providers. The
    host still validates and executes every returned action exactly as usual.
    API credentials stay server-side.
    """

    def __init__(
        self,
        *,
        url: str | None = None,
        fallback_url: str | None = None,
        agent_secret: str | None = None,
        model: str | None = None,
        profile: str = "fast",
        timeout_seconds: int = 180,
        fallback_timeout_seconds: int = 90,
        local_url: str | None = None,
        local_model: str | None = None,
        local_timeout_seconds: int | None = None,
    ):
        self.url = (
            url
            or os.environ.get(
                "KXKO_AGENT_V2_URL",
                "https://ggewdpazpeoielbqrcgm.supabase.co/functions/v1/kxko-agent-v2",
            )
        ).strip()
        self.fallback_url = (
            fallback_url
            or os.environ.get(
                "KXKO_AI_ASSIST_URL",
                "https://ggewdpazpeoielbqrcgm.supabase.co/functions/v1/kxko-ai-assist",
            )
        ).strip()
        self.agent_secret = (
            agent_secret if agent_secret is not None
            else os.environ.get("KXKO_AGENT_SECRET", "")
        ).strip()
        self.model = (
            model if model is not None
            else os.environ.get("KXKO_AGENT_MODEL", "openrouter/free")
        ).strip() or "openrouter/free"
        self.profile = profile if profile in {"fast", "owner_decision", "engineering", "research", "evaluation"} else "fast"
        self.timeout_seconds = max(10, min(900, int(timeout_seconds)))
        self.fallback_timeout_seconds = max(10, min(180, int(fallback_timeout_seconds)))
        self.local_url = (
            local_url
            or os.environ.get("KXKO_LOCAL_OLLAMA_URL", "http://127.0.0.1:11434")
        ).strip().rstrip("/")
        self.local_model = (
            local_model
            or os.environ.get("KXKO_AGENT_LOCAL_MODEL", "qwen3:4b")
        ).strip()
        self.local_timeout_seconds = None if local_timeout_seconds is None else max(10, int(local_timeout_seconds))
        self._assist_only = False
        self._fallback_turns = 0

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
        items = [dict(item) for item in messages if isinstance(item, dict)]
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
        max_chars = 32_000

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
                if index in protected_indexes:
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
            kept = SupabaseToolTransport._ollama_compatible_messages(kept)
        if len(render()) > max_chars:
            for index, item in enumerate(kept):
                content = item.get("content")
                if index in protected_indexes and isinstance(content, str) and len(content) > 2500:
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
        if len(render()) > 39_000:
            raise RuntimeError(
                "Multi-provider fallback context is too large even after compacting tool schemas and history."
            )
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

    @classmethod
    def _is_local_file_maintenance(cls, messages: list[dict[str, Any]]) -> bool:
        """Route clearly local file/desktop housekeeping away from paid APIs."""
        text = cls._conversation_text(messages)
        local_intent = (
            "file explorer", "windows explorer", "organize my files", "organise my files",
            "sort my files", "sort files", "rename my files", "rename files",
            "move my files", "move files", "clean up my files", "clean up files",
            "organize folders", "organise folders", "folder organization",
            "folder organisation", "desktop cleanup", "downloads folder",
            "documents folder", "local file management", "local files",
        )
        online_intent = (
            "search the web", "web search", "internet", "online research",
            "latest news", "current prices", "github", "browser_search",
            "browser_open", "api integration", "remote server",
        )
        return any(marker in text for marker in local_intent) and not any(
            marker in text for marker in online_intent
        )

    @staticmethod
    def _ollama_compatible_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Convert OpenAI-style tool-call history into Ollama's object arguments format."""
        try:
            copied = json.loads(json.dumps(messages, ensure_ascii=False, default=str))
        except (TypeError, ValueError):
            copied = [dict(item) for item in messages if isinstance(item, dict)]

        cleaned: list[dict[str, Any]] = []
        valid_call_ids: set[str] = set()
        for item in copied:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            if role == "assistant" and isinstance(item.get("tool_calls"), list):
                valid_calls = []
                for call in item["tool_calls"]:
                    if not isinstance(call, dict):
                        continue
                    function = call.get("function")
                    if not isinstance(function, dict):
                        continue
                    arguments = function.get("arguments", {})
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments)
                        except (TypeError, ValueError):
                            # A truncated historical call must not poison the
                            # emergency local request; its orphan tool result is
                            # removed below as well.
                            continue
                    if not isinstance(arguments, dict):
                        continue
                    call["function"]["arguments"] = arguments
                    call_id = call.get("id")
                    if isinstance(call_id, str) and call_id:
                        valid_call_ids.add(call_id)
                    valid_calls.append(call)
                item["tool_calls"] = valid_calls
                if not valid_calls:
                    item.pop("tool_calls", None)
                    if item.get("content") is None:
                        item["content"] = (
                            "[A malformed earlier tool call was omitted during local fallback.]"
                        )
            elif role == "tool":
                call_id = item.get("tool_call_id")
                if call_id and call_id not in valid_call_ids:
                    continue
            cleaned.append(item)
        return cleaned

    def _local_ollama_decision(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Run a local-only tool decision; this method never contacts a hosted API."""
        allowed_local_tools = {
            "list_files", "read_file", "write_file", "edit_file",
            "list_applications", "get_active_window", "observe_desktop",
            "open_application", "roblox_studio",
            "phone_reply", "phone_question", "phone_notification", "phone_thought",
            "browser_search", "browser_open",
            "inspect_blender_file", "add_blender_objects_to_file",
            "list_blender_projects", "create_blender_scene",
            "add_blender_objects", "save_blender_project",
        }
        local_tools = [
            item for item in tools
            if isinstance(item, dict)
            and isinstance(item.get("function"), dict)
            and item["function"].get("name") in allowed_local_tools
        ]
        if not local_tools:
            raise RuntimeError(
                "Local-only task selected, but no approved local file/desktop tools are registered."
            )
        # Local fallback must not inherit the entire hosted transcript, but the
        # tiny local model still needs the original system rules, the owner's
        # task/goal, durable task memory and the newest real tool evidence.
        # Repeated empty assistant turns and completion-check noise previously
        # crowded out every useful observation.
        prepared = self._ollama_compatible_messages(
            [dict(item) for item in messages if isinstance(item, dict)]
        )
        filtered: list[dict[str, Any]] = []
        for item in prepared:
            role = item.get("role")
            content = item.get("content")
            if role == "assistant" and not item.get("tool_calls") and not (
                isinstance(content, str) and content.strip()
            ):
                continue
            if role == "system" and isinstance(content, str) and content.startswith(
                "The host-side completion check did not verify"
            ):
                continue
            filtered.append(item)
        # Keep only the newest copy of identical system reminders.
        deduped: list[dict[str, Any]] = []
        seen_system: set[str] = set()
        for item in reversed(filtered):
            if item.get("role") == "system" and isinstance(item.get("content"), str):
                if item["content"] in seen_system:
                    continue
                seen_system.add(item["content"])
            deduped.append(item)
        deduped.reverse()
        filtered = deduped

        first_system = next(
            (item for item in filtered if item.get("role") == "system"), None
        )
        first_owner = next(
            (item for item in filtered if item.get("role") == "user"), None
        )
        task_memory = [
            item for item in filtered
            if item.get("role") == "system"
            and isinstance(item.get("content"), str)
            and (
                item["content"].startswith("<!-- KXKO TASK MEMORY START -->")
                or item["content"].startswith("TASK MEMORY")
            )
        ][-2:]
        protected_ids = {
            id(item) for item in [first_system, first_owner, *task_memory]
            if item is not None
        }
        remaining_messages = [
            item for item in filtered if id(item) not in protected_ids
        ]
        tail = remaining_messages[-8:]
        tail_ids = {id(item) for item in tail}
        # Include the two most recent successful earlier observations with
        # their assistant tool-call envelopes so the local model knows what
        # already worked (for example discovered .blend project paths).
        earlier_pair_indexes: list[int] = []
        successful_seen = 0
        for index in range(len(remaining_messages) - 1, -1, -1):
            item = remaining_messages[index]
            if id(item) in tail_ids or item.get("role") != "tool":
                continue
            content = item.get("content")
            if not isinstance(content, str):
                continue
            looks_successful = (
                '"success": true' in content.casefold()
                or item.get("name") == "list_blender_projects"
            )
            if not looks_successful:
                continue
            pair = [index]
            if index > 0 and remaining_messages[index - 1].get("role") == "assistant":
                pair.insert(0, index - 1)
            earlier_pair_indexes = pair + earlier_pair_indexes
            successful_seen += 1
            if successful_seen >= 2:
                break
        earlier_selected = [remaining_messages[index] for index in earlier_pair_indexes]
        local_messages = [
            item for item in [first_system, first_owner, *task_memory, *earlier_selected, *tail]
            if item is not None
        ]

        def clip_middle(text: str, limit: int) -> str:
            if len(text) <= limit:
                return text
            if limit <= 100:
                return text[:limit]
            tail_len = min(220, max(40, limit // 4))
            return (
                text[: max(1, limit - tail_len - 38)]
                + "\n[Earlier local context truncated]\n"
                + text[-tail_len:]
            )

        def compact_local_task(content: Any, limit: int = 3000) -> str | None:
            """Keep the authoritative owner goal and relevant task state for the small model."""
            if not isinstance(content, str):
                return None
            try:
                payload = json.loads(content)
            except (TypeError, ValueError):
                return clip_middle(content, limit)
            if not isinstance(payload, dict):
                return clip_middle(content, limit)
            essential: dict[str, Any] = {}
            for key in ("owner_instruction", "owner_messages", "current_goal"):
                if key in payload:
                    value = payload[key]
                    if key == "owner_messages" and isinstance(value, list):
                        essential[key] = value[-3:]
                    else:
                        essential[key] = value
            context = payload.get("current_context")
            if isinstance(context, dict):
                keep_context: dict[str, Any] = {}
                # Do not carry stale unrelated recent_actions into a tiny local
                # context: they can name paths from an older project and derail
                # the current Blender task.
                for key in (
                    "active_and_previous_goals", "preferred_blender_file",
                    "previous_blender_inspection", "active_project_focus",
                    "workspace",
                ):
                    if key in context:
                        keep_context[key] = context[key]
                if keep_context:
                    essential["current_context"] = keep_context
            if not essential:
                return clip_middle(content, limit)
            rendered = json.dumps(essential, ensure_ascii=False, default=str)
            while len(rendered) > limit:
                # Shrink the longest leaf while keeping goal text.
                candidates: list[tuple[int, str, str | None]] = []
                for key, value in list(essential.items()):
                    if isinstance(value, str):
                        candidates.append((len(value), key, None))
                    elif isinstance(value, dict):
                        for subkey, subvalue in value.items():
                            text = json.dumps(subvalue, ensure_ascii=False, default=str)
                            candidates.append((len(text), key, subkey))
                    elif isinstance(value, list):
                        text = json.dumps(value, ensure_ascii=False, default=str)
                        candidates.append((len(text), key, None))
                if not candidates:
                    break
                _, key, subkey = max(candidates, key=lambda entry: entry[0])
                if subkey is None:
                    value = essential[key]
                    if isinstance(value, list):
                        essential[key] = value[-1:] if len(value) > 1 else []
                    else:
                        essential[key] = clip_middle(str(value), max(200, len(str(value)) // 2))
                else:
                    context_map = essential.get(key)
                    if isinstance(context_map, dict) and subkey in context_map:
                        original = json.dumps(context_map[subkey], ensure_ascii=False, default=str)
                        context_map[subkey] = clip_middle(original, max(240, len(original) // 2))
                new_rendered = json.dumps(essential, ensure_ascii=False, default=str)
                if new_rendered == rendered:
                    break
                rendered = new_rendered
            return rendered[:limit]

        def trim_local_arguments(value: Any, limit: int = 700) -> Any:
            if isinstance(value, str):
                return value if len(value) <= limit else value[:limit] + "\n[Argument truncated]"
            if isinstance(value, list):
                return [trim_local_arguments(item, limit) for item in value[:12]]
            if isinstance(value, dict):
                return {
                    key: trim_local_arguments(child, limit)
                    for key, child in list(value.items())[:30]
                }
            return value

        budget = 12_000
        compacted_messages: list[dict[str, Any]] = []
        used = 0
        for index, item in enumerate(local_messages):
            is_first_owner = first_owner is not None and item is first_owner
            item = dict(item)
            content = item.get("content")
            if isinstance(content, str):
                if index == 0 and item.get("role") == "system":
                    head, tail_text = 1500, 400
                    if len(content) <= head + tail_text:
                        clipped = content
                    else:
                        clipped = content[:head] + "\n[Local fallback omitted middle of system rules]\n" + content[-tail_text:]
                elif is_first_owner and item.get("role") == "user":
                    clipped = compact_local_task(content, 3000) or ""
                elif item.get("role") == "system" and (
                    content.startswith("<!-- KXKO TASK MEMORY START -->")
                    or content.startswith("TASK MEMORY")
                ):
                    clipped = clip_middle(content, 1200)
                elif item.get("role") == "system":
                    clipped = clip_middle(content, 900)
                elif item.get("role") == "tool":
                    clipped = clip_middle(content, 1200)
                else:
                    clipped = clip_middle(content, 700)
                item["content"] = clipped
                used += len(clipped)
            if isinstance(item.get("tool_calls"), list):
                calls = []
                for call in item["tool_calls"]:
                    if not isinstance(call, dict):
                        continue
                    function = call.get("function")
                    if isinstance(function, dict):
                        function = dict(function)
                        function["arguments"] = trim_local_arguments(function.get("arguments", {}))
                        call = {**call, "function": function}
                    calls.append(call)
                item["tool_calls"] = calls
                used += len(json.dumps(calls, ensure_ascii=False, default=str))
            compacted_messages.append(item)

        # If the selected context still exceeds the local budget, shorten tool
        # observations first (oldest to newest), then drop the oldest non-core
        # exchange while keeping the system task, owner goal and newest result.
        protected_count = 1 + (1 if first_owner is not None else 0) + len(task_memory)
        for index in range(protected_count, len(compacted_messages)):
            if used <= budget:
                break
            item = compacted_messages[index]
            content = item.get("content")
            if isinstance(content, str) and len(content) > 500:
                trimmed = clip_middle(content, 500)
                used -= len(content) - len(trimmed)
                item["content"] = trimmed
        while used > budget and len(compacted_messages) > protected_count + 2:
            drop_index = protected_count
            removed = compacted_messages.pop(drop_index)
            content = removed.get("content")
            if isinstance(content, str):
                used -= len(content)
            used -= len(json.dumps(removed.get("tool_calls") or [], ensure_ascii=False, default=str))
        while used > budget:
            changed = False
            for index in range(protected_count, len(compacted_messages)):
                item = compacted_messages[index]
                content = item.get("content")
                if isinstance(content, str) and len(content) > 220:
                    trimmed = clip_middle(content, max(200, len(content) // 2))
                    used -= len(content) - len(trimmed)
                    item["content"] = trimmed
                    changed = True
                    if used <= budget:
                        break
            if not changed:
                break
        local_messages = self._ollama_compatible_messages(compacted_messages)
        print(
            "KXKO LOCAL FALLBACK CONTEXT | messages=" + str(len(local_messages))
            + " | chars=" + str(sum(len(json.dumps(item, ensure_ascii=False, default=str)) for item in local_messages))
        )

        def compact_local_schema(value: Any, depth: int = 0) -> Any:
            if depth > 7:
                return {}
            if isinstance(value, dict):
                return {
                    key: (child[:100] if key == "description" and isinstance(child, str)
                          else compact_local_schema(child, depth + 1))
                    for key, child in value.items()
                    if key not in {"examples", "default", "title"}
                }
            if isinstance(value, list):
                return [compact_local_schema(child, depth + 1) for child in value[:24]]
            return value

        for item in local_tools:
            function = item.get("function")
            if isinstance(function, dict):
                function["description"] = str(function.get("description") or "")[:180]
                function["parameters"] = compact_local_schema(function.get("parameters") or {})
        payload = {
            "model": self.local_model,
            "messages": local_messages,
            "tools": local_tools,
            "stream": False,
            "keep_alive": "2m",
            "think": False,
            "options": {
                "temperature": 0.1,
                "num_ctx": 8192,
                "num_predict": 700,
            },
        }
        request = urllib.request.Request(
            self.local_url + "/api/chat",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.local_timeout_seconds) as response:
                result = json.loads(response.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                "Local Ollama HTTP " + str(error.code) + ": " + detail[:1000]
            ) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise RuntimeError(
                "Local Ollama unavailable (" + type(error).__name__ + "): " + str(error)[:700]
            ) from error
        message = result.get("message") if isinstance(result, dict) else None
        if not isinstance(message, dict):
            raise RuntimeError("Local Ollama returned no assistant message.")
        returned_model = str(result.get("model") or self.local_model)
        print(
            "KXKO LOCAL-ONLY ROUTE | provider=ollama | model=" + returned_model
            + " | hosted_api_calls=0"
        )
        return {
            "message": message,
            "model": returned_model,
            "provider": "ollama_local",
            "local_only": True,
        }

    def _multi_provider_fallback(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        reason: str,
    ) -> dict[str, Any]:
        if not self.fallback_url:
            raise RuntimeError("KXKO_AI_ASSIST_URL is not configured for provider fallback.")

        context = self._compact_fallback_context(messages, tools, reason)
        prompt = (
            "You are Kxko's secondary tool-decision model. The primary native-tool "
            "gateway is temporarily unavailable. Plan the most useful batch of "
            "independent next actions from the registered tool catalogue. Return "
            "up to 8 tool calls in one response when they are safe and independent; "
            "combine related reads, inspections, and edits where possible to save "
            "daily request quota. Keep dependent actions in a valid execution order "
            "and do not guess results from actions that have not run. If an action "
            "depends on an earlier result, return only the currently executable "
            "actions. You do not execute tools yourself. The Windows host validates "
            "every tool and argument before execution. Never invent tool names, "
            "bypass permissions, or claim success before results are returned.\n\n"
            "Return ONLY one JSON object in one of these forms:\n"
            '{"kind":"tool_calls","calls":[{"name":"EXACT_REGISTERED_TOOL_NAME","arguments":{}},...]}\n'
            '{"kind":"tool_call","name":"EXACT_REGISTERED_TOOL_NAME","arguments":{}}\n'
            '{"kind":"final","content":"message to the owner"}\n\n'
            "Use tool_calls for batches. Include at most 8 calls, each with an "
            "object-valued arguments field. Select only exact names in available_tools. "
            "Do not batch actions with dependencies or conflicting side effects.\n\n"
            "INPUT JSON:\n" + context
        )
        payload = {"task": "agent_tool_decision", "prompt": prompt}
        request = urllib.request.Request(
            self.fallback_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-kxko-agent-key": self.agent_secret,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.fallback_timeout_seconds) as response:
                raw = response.read().decode("utf-8", errors="replace")
                status = getattr(response, "status", 200)
        except urllib.error.HTTPError as error:
            raw = error.read().decode("utf-8", errors="replace")
            try:
                error_payload = json.loads(raw)
                detail = error_payload.get("error") or error_payload.get("message") or raw[:3000]
                attempts = error_payload.get("attempts")
            except ValueError:
                detail, attempts = raw[:3000], None
            suffix = ""
            if isinstance(attempts, list):
                summary = [
                    f"{item.get('provider', '?')}/{item.get('model', '?')} "
                    f"HTTP {item.get('status', '?')}: {str(item.get('detail') or '')[:180]}"
                    for item in attempts[:12] if isinstance(item, dict)
                ]
                if summary:
                    suffix = " | attempts: " + "; ".join(summary)
            raise RuntimeError(
                "Kxko multi-provider fallback HTTP " + str(error.code)
                + ": " + str(detail)[:2200] + suffix
            ) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise RuntimeError(
                "Kxko multi-provider fallback transport failed: "
                + type(error).__name__ + ": " + str(error)[:1000]
            ) from error

        try:
            result = json.loads(raw)
        except ValueError as error:
            raise RuntimeError(
                "Kxko multi-provider fallback returned invalid JSON (HTTP "
                + str(status) + ")."
            ) from error
        if not isinstance(result, dict) or not isinstance(result.get("text"), str):
            raise RuntimeError("Kxko multi-provider fallback returned no structured text.")

        text = result["text"].strip()
        if text.startswith("```"):
            text = text[3:].strip()
            if text[:4].casefold() == "json":
                text = text[4:].strip()
            if text.endswith("```"):
                text = text[:-3].strip()
        try:
            decision = json.loads(text)
        except ValueError as error:
            raise RuntimeError(
                "Kxko multi-provider fallback did not return valid decision JSON: "
                + text[:1200]
            ) from error
        if not isinstance(decision, dict):
            raise RuntimeError("Kxko multi-provider decision must be a JSON object.")

        kind = decision.get("kind")
        provider = str(result.get("provider") or "unknown")
        selected_model = str(result.get("model") or "unknown")
        attempts = result.get("attempts", [])
        if kind == "final":
            content = decision.get("content")
            if not isinstance(content, str) or not content.strip():
                raise RuntimeError("Multi-provider final decision has no content.")
            message = {"role": "assistant", "content": content}
        elif kind in {"tool_call", "tool_calls"}:
            allowed_names = {
                item.get("function", {}).get("name")
                for item in tools
                if isinstance(item, dict)
                and isinstance(item.get("function"), dict)
            }
            raw_calls = (
                [{"name": decision.get("name"), "arguments": decision.get("arguments")}]
                if kind == "tool_call" else decision.get("calls")
            )
            if not isinstance(raw_calls, list) or not raw_calls or len(raw_calls) > 8:
                raise RuntimeError("Multi-provider tool batch must contain 1 to 8 calls.")
            normalized_calls = []
            for item in raw_calls:
                if not isinstance(item, dict):
                    raise RuntimeError("Every multi-provider tool call must be an object.")
                name = item.get("name")
                arguments = item.get("arguments")
                if not isinstance(name, str) or name not in allowed_names:
                    raise RuntimeError(
                        "Multi-provider model selected an unregistered tool: " + repr(name)
                    )
                if not isinstance(arguments, dict):
                    raise RuntimeError("Multi-provider tool arguments must be a JSON object.")
                normalized_calls.append({
                    "id": "call_" + uuid.uuid4().hex,
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(arguments, ensure_ascii=False),
                    },
                })
            message = {"role": "assistant", "content": None, "tool_calls": normalized_calls}
        else:
            raise RuntimeError(
                "Multi-provider decision kind must be 'tool_calls', 'tool_call' or 'final'."
            )

        print(
            "KXKO MULTI-PROVIDER FALLBACK:",
            "provider=" + provider,
            "| model=" + selected_model,
            "| decision=" + kind,
        )
        if isinstance(attempts, list):
            for attempt in attempts[:12]:
                if isinstance(attempt, dict):
                    print(
                        "KXKO PROVIDER ATTEMPT |",
                        str(attempt.get("provider", "unknown")),
                        "| model=" + str(attempt.get("model", "unknown")),
                        "| HTTP=" + str(attempt.get("status", "unknown")),
                        "| time=" + str(attempt.get("elapsed_ms", 0)) + "ms",
                    )
        return {
            "message": message,
            "model": selected_model,
            "provider": provider,
            "multi_provider_fallback": True,
            "attempts": attempts,
        }

    def __call__(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        model: str | None = None,
    ) -> dict[str, Any]:
        if self._is_local_file_maintenance(messages):
            # A local-only maintenance task must not consume hosted API quota.
            # If Ollama is unavailable, pause with a visible error instead of
            # silently sending private filesystem work to a cloud provider.
            return self._local_ollama_decision(messages, tools)
        if not self.url:
            raise RuntimeError("KXKO_AGENT_V2_URL is not configured.")
        if not self.agent_secret:
            raise RuntimeError("KXKO_AGENT_SECRET is not configured.")

        # Once the native OpenRouter route fails, stay on the multi-provider
        # transport for this conversation. Probe the native route every fifth
        # turn so recovery is detected without wasting a failed request each turn.
        if self._assist_only:
            self._fallback_turns += 1
            if self._fallback_turns % 5 != 0:
                fallback_reason = "native tool gateway is in cooldown after a recent upstream failure"
                try:
                    result = self._multi_provider_fallback(messages, tools, fallback_reason)
                    result["fallback_from"] = "kxko-agent-v2"
                    result["fallback_reason"] = "native_gateway_cooldown"
                    return result
                except Exception as hosted_error:
                    print(
                        "KXKO HOSTED FALLBACK FAILED; switching to local Ollama:",
                        str(hosted_error)[:700],
                    )
                    result = self._local_ollama_decision(messages, tools)
                    result["fallback_from"] = "hosted_ai_assist"
                    result["fallback_reason"] = str(hosted_error)[:700]
                    result["local_fallback"] = True
                    return result
            primary = self.model
        else:
            primary = (model or self.model).strip()

        configured_fallbacks = [
            item.strip()
            for item in os.environ.get("KXKO_AGENT_MODEL_FALLBACKS", "").split(",")
            if item.strip()
        ]
        candidates = list(dict.fromkeys([primary, *configured_fallbacks]))
        last_quota_error = None
        fallback_reason = None

        # Give the provider a stable handle for the pre-generated prefix. The
        # system prompt and tool catalogue are the same on every action, so the
        # gateway can cache them once instead of paying to re-read them for
        # every single tool decision.
        cache_source = json.dumps(
            {
                "system": messages[0].get("content") if messages else "",
                "tools": tools,
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        prompt_cache_key = hashlib.sha256(cache_source.encode("utf-8")).hexdigest()[:40]
        prompt_cache_enabled = (
            os.environ.get("KXKO_AGENT_PROMPT_CACHE", "1").strip().lower()
            not in {"0", "false", "off", "no"}
        )

        for candidate in candidates:
            request_payload = {
                "messages": messages,
                "tools": tools,
                "model": candidate,
                "parallel_tool_calls": True,
                "profile": self.profile,
                "prompt_cache_key": prompt_cache_key,
                "prompt_cache": prompt_cache_enabled,
            }
            request = urllib.request.Request(
                self.url,
                data=json.dumps(request_payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "x-kxko-agent-key": self.agent_secret,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                    status = getattr(response, "status", 200)
            except urllib.error.HTTPError as error:
                raw = error.read().decode("utf-8", errors="replace")
                status = error.code
                try:
                    error_payload = json.loads(raw)
                    detail = error_payload.get("error") or error_payload.get("message") or raw[:4000]
                    upstream_attempts = error_payload.get("attempts")
                    if isinstance(upstream_attempts, list):
                        upstream_details = [
                            str(item.get("detail") or "")[:500]
                            for item in upstream_attempts[:8]
                            if isinstance(item, dict)
                        ]
                        if upstream_details:
                            detail = str(detail)[:1800] + " | upstream attempts: " + " ; ".join(upstream_details)
                except ValueError:
                    detail = raw[:4000]

                if self._is_context_overflow_error(detail):
                    compacted = self._compact_messages_for_context(messages, 22000)
                    if compacted == messages:
                        fallback_reason = (
                            "context overflow; no additional safe compaction was possible: "
                            + str(detail)[:1200]
                        )
                        break

                    before_chars = sum(
                        len(json.dumps(item, ensure_ascii=False, default=str)) for item in messages
                    )
                    after_chars = sum(
                        len(json.dumps(item, ensure_ascii=False, default=str)) for item in compacted
                    )
                    print(
                        "KXKO CONTEXT RECOVERY | provider=" + candidate
                        + " | before_chars=" + str(before_chars)
                        + " | after_chars=" + str(after_chars)
                    )
                    messages = compacted
                    request_payload["messages"] = messages
                    retry_request = urllib.request.Request(
                        self.url,
                        data=json.dumps(request_payload, ensure_ascii=False).encode("utf-8"),
                        headers={
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                            "x-kxko-agent-key": self.agent_secret,
                        },
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(retry_request, timeout=self.timeout_seconds) as retry_response:
                            raw = retry_response.read().decode("utf-8", errors="replace")
                            status = getattr(retry_response, "status", 200)
                    except urllib.error.HTTPError as retry_error:
                        raw = retry_error.read().decode("utf-8", errors="replace")
                        status = retry_error.code
                        try:
                            retry_payload = json.loads(raw)
                            detail = retry_payload.get("error") or retry_payload.get("message") or raw[:4000]
                        except ValueError:
                            detail = raw[:4000]
                        if status in {401, 403}:
                            raise RuntimeError(
                                "Kxko V2 agent gateway HTTP " + str(status)
                                + " after context compaction: " + str(detail)[:2000]
                            ) from retry_error
                        fallback_reason = (
                            "context overflow remained after compaction; HTTP "
                            + str(status) + ": " + str(detail)[:1200]
                        )
                        break
                    except (urllib.error.URLError, TimeoutError, OSError) as retry_error:
                        fallback_reason = (
                            "context overflow after compaction; retry transport failed: "
                            + type(retry_error).__name__ + ": " + str(retry_error)[:700]
                        )
                        break
                    if status >= 400:
                        fallback_reason = (
                            "context recovery retry returned HTTP " + str(status)
                            + ": " + str(raw)[:1200]
                        )
                        break
                    # A successful compacted response continues through the
                    # normal response parser below.
                else:
                    if error.code in {402, 429, 503} and candidate != candidates[-1]:
                        last_quota_error = (
                            "model=" + candidate + " HTTP " + str(error.code) + ": " + str(detail)[:1000]
                        )
                        continue

                    detail_folded = str(detail).casefold()
                    catalogue_unavailable = (
                        error.code == 400
                        and any(marker in detail_folded for marker in (
                            "no currently available free model",
                            "not listed as supporting native tool calls",
                            "paid models are disabled",
                        ))
                    )
                    if error.code in {402, 429, 502, 503, 504} or catalogue_unavailable:
                        fallback_reason = (
                            "primary model=" + candidate + " HTTP " + str(error.code)
                            + ": " + str(detail)[:1500]
                        )
                        break

                    raise RuntimeError(
                        "Kxko V2 agent gateway HTTP " + str(error.code) + " for model "
                        + candidate + ": " + str(detail)[:4000]
                    ) from error
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                fallback_reason = (
                    "primary model=" + candidate + " transport failure: "
                    + type(error).__name__ + ": " + str(error)[:1000]
                )
                break

            try:
                result = json.loads(raw)
            except ValueError as error:
                raise RuntimeError(
                    "Kxko V2 agent gateway returned invalid JSON (HTTP "
                    + str(status) + ")."
                ) from error
            if not isinstance(result, dict):
                raise RuntimeError("Kxko V2 agent gateway returned a non-object response.")
            if result.get("error"):
                raise RuntimeError("Kxko V2 agent gateway: " + str(result["error"])[:4000])
            if not isinstance(result.get("message"), dict):
                raise RuntimeError("Kxko V2 agent gateway response has no assistant message.")
            if candidate != primary:
                result["quota_fallback_from"] = primary
                result["quota_fallback_to"] = candidate
            self._assist_only = False
            self._fallback_turns = 0
            return result

        if fallback_reason:
            try:
                result = self._multi_provider_fallback(messages, tools, fallback_reason)
                result["fallback_from"] = "kxko-agent-v2"
                result["fallback_reason"] = fallback_reason
                self._assist_only = True
                self._fallback_turns = 0
                return result
            except Exception as hosted_error:
                hosted_message = str(hosted_error)
                # Deterministic rejections must surface loudly instead of being
                # masked by a local retry: an unregistered tool call is a hard
                # safety rejection, and 401/403 mean bad credentials that no
                # fallback provider can fix.
                if (
                    "unregistered tool" in hosted_message
                    or "HTTP 401" in hosted_message
                    or "HTTP 403" in hosted_message
                ):
                    raise
                print(
                    "KXKO HOSTED PROVIDERS EXHAUSTED; continuing with local Ollama:",
                    str(hosted_error)[:700],
                )
                result = self._local_ollama_decision(messages, tools)
                result["fallback_from"] = "hosted_ai_assist"
                result["fallback_reason"] = str(hosted_error)[:700]
                result["local_fallback"] = True
                self._assist_only = True
                self._fallback_turns = 0
                return result

        raise RuntimeError(
            "All configured native-tool models exhausted their daily/provider quota. "
            + str(last_quota_error or "")
        )
