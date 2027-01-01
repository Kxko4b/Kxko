"""Local Ollama decision fallback used when hosted gateways are unavailable."""
from __future__ import annotations

import hashlib
import datetime
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import urlparse
from typing import Any


class LocalFallbackMixin:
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

    @staticmethod
    def _is_connection_refused(error: BaseException) -> bool:
        reason = getattr(error, "reason", error)
        code = getattr(reason, "winerror", None) or getattr(reason, "errno", None)
        return code in {10061, 111} or "connection refused" in str(reason).casefold()

    def _start_ollama_server(self, original_error: BaseException) -> None:
        """Start the user's installed Ollama server after a confirmed loopback refusal."""
        parsed_url = urlparse(self.local_url)
        if parsed_url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise RuntimeError(
                "The configured Ollama endpoint is not loopback; Kxko will not "
                "start a local server for a remote endpoint. Check KXKO_LOCAL_OLLAMA_URL."
            ) from original_error
        executable = shutil.which("ollama")
        if not executable:
            local_app_data = Path(
                os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
            )
            candidates = (
                local_app_data / "Programs" / "Ollama" / "ollama.exe",
                Path("C:/Program Files/Ollama/ollama.exe"),
            )
            executable = next((str(path) for path in candidates if path.is_file()), None)
        if not executable:
            raise RuntimeError(
                "Local Ollama is not running and the Ollama executable was not found. "
                "Install Ollama or start it with `ollama serve`, then retry. "
                "Original connection error: " + str(original_error)[:500]
            ) from original_error

        process = getattr(self, "_ollama_server_process", None)
        if process is None or process.poll() is not None:
            try:
                self._ollama_server_process = subprocess.Popen(
                    [executable, "serve"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except OSError as error:
                raise RuntimeError(
                    "Found Ollama at " + str(executable)
                    + " but could not start its server: " + str(error)[:700]
                ) from error

        health_url = self.local_url.rstrip("/") + "/api/tags"
        deadline = time.monotonic() + 12.0
        last_error: BaseException = original_error
        while time.monotonic() < deadline:
            process = getattr(self, "_ollama_server_process", None)
            if process is not None and process.poll() is not None:
                raise RuntimeError(
                    "The Ollama server process exited before its API became ready "
                    "(exit code " + str(process.returncode) + ")."
                )
            try:
                request = urllib.request.Request(
                    health_url, headers={"Accept": "application/json"}, method="GET"
                )
                with urllib.request.urlopen(request, timeout=2) as response:
                    response.read()
                print("KXKO OLLAMA RECOVERY | server_started=true | url=" + self.local_url)
                return
            except urllib.error.HTTPError as error:
                raise RuntimeError(
                    "An HTTP service is listening at the Ollama URL but /api/tags "
                    "returned HTTP " + str(error.code) + "; refusing to send model "
                    "requests to an unverified service."
                ) from error
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                last_error = error
                if isinstance(error, urllib.error.URLError) and not self._is_connection_refused(error):
                    raise RuntimeError(
                        "Ollama server startup probe failed for a reason other than "
                        "connection refusal: " + str(error)[:700]
                    ) from error
                time.sleep(0.4)

        raise RuntimeError(
            "Ollama was started but its local API did not become ready within 12 seconds: "
            + str(last_error)[:700]
        ) from last_error

    @staticmethod
    def _read_ollama_stream(response) -> dict[str, Any]:
        """Collect the final assistant response without exposing private reasoning.

        Ollama's optional thinking channel is intentionally discarded. Kxko can
        show safe task progress and completed tool results, not raw chain-of-thought.
        """
        result: dict[str, Any] = {}
        message: dict[str, Any] = {"role": "assistant", "content": ""}
        print("KXKO LOCAL OLLAMA | receiving model response", flush=True)
        for raw_line in response:
            if not raw_line.strip():
                continue
            chunk = json.loads(raw_line.decode("utf-8", errors="replace"))
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                raise RuntimeError("Local Ollama stream error: " + str(chunk["error"])[:1000])
            part = chunk.get("message")
            if isinstance(part, dict):
                # Deliberately ignore part["thinking"].
                content = part.get("content")
                if isinstance(content, str):
                    message["content"] += content
                if isinstance(part.get("tool_calls"), list):
                    message.setdefault("tool_calls", []).extend(part["tool_calls"])
                if isinstance(part.get("role"), str):
                    message["role"] = part["role"]
            for key in ("model", "done", "done_reason", "total_duration", "load_duration",
                        "prompt_eval_count", "eval_count", "eval_duration"):
                if key in chunk:
                    result[key] = chunk[key]
        result["message"] = message
        return result

    @staticmethod
    def _pinned_blender_project_id(messages: list[dict[str, Any]]) -> str | None:
        """Resolve a project ID only from unambiguous recent Blender evidence."""
        import re

        pattern = re.compile(r"(?i)scene_([a-z0-9]{12})[\\/]+scene\.blend")
        # The transport injects this marker into its system handover from the
        # host-side project pin. It is the authoritative target and must win over
        # stale or model-authored paths elsewhere in the conversation.
        for item in reversed(messages):
            if not isinstance(item, dict) or item.get("role") != "system":
                continue
            content = item.get("content")
            if not isinstance(content, str) or "PINNED BLENDER PROJECT:" not in content.upper():
                continue
            markers = list(re.finditer(r"(?i)PINNED BLENDER PROJECT:\s*", content))
            for marker in reversed(markers):
                match = pattern.search(content, marker.end())
                if match:
                    return "scene_" + match.group(1)
            # A present but malformed host pin must not fall through to a guess.
            return None

        candidates: set[str] = set()
        preferred: set[str] = set()
        for item in messages[-30:]:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if item.get("role") == "tool" and item.get("name") == "list_blender_projects":
                raw = content
                if isinstance(raw, str):
                    try:
                        raw = json.loads(raw)
                    except (TypeError, ValueError):
                        raw = None
                if isinstance(raw, dict):
                    raw = raw.get("projects") or raw.get("result") or raw.get("items")
                if isinstance(raw, list):
                    for project in raw:
                        if not isinstance(project, dict):
                            continue
                        name = str(project.get("name") or "").casefold()
                        if "ns" not in name or "vectron" not in name:
                            continue
                        path = str(project.get("blend_file") or project.get("path") or "")
                        match = pattern.search(path)
                        project_id = str(project.get("project_id") or "")
                        if not project_id and match:
                            project_id = "scene_" + match.group(1)
                        if re.fullmatch(r"scene_[a-z0-9]{12}", project_id, re.IGNORECASE):
                            candidates.add(project_id)
                            if "193 759" in name or "193_759" in name:
                                preferred.add(project_id)
            if isinstance(content, str):
                for match in pattern.finditer(content):
                    candidates.add("scene_" + match.group(1))
        selected = preferred if preferred else candidates
        return next(iter(selected)) if len(selected) == 1 else None

    @staticmethod
    def _pinned_blender_inspection_call(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        project_id: str | None,
    ) -> dict[str, Any] | None:
        """Build one deterministic safe inspection call when a tiny model cannot decide.

        This is deliberately limited to the already-pinned project and is only
        available before an inspection call for that exact project is present in
        the conversation. It never guesses a project or performs a mutation.
        """
        if not isinstance(project_id, str) or not re.fullmatch(
            r"scene_[a-z0-9]{12}", project_id, re.IGNORECASE
        ):
            return None
        inspect_tool = next(
            (
                item for item in tools
                if isinstance(item, dict)
                and isinstance(item.get("function"), dict)
                and item["function"].get("name") == "inspect_blender_file"
            ),
            None,
        )
        if inspect_tool is None:
            return None
        expected_path = "blender\\" + project_id + "\\scene.blend"
        # Do not repeat the fallback once this exact project has been inspected.
        for item in messages:
            if not isinstance(item, dict) or item.get("role") != "assistant":
                continue
            calls = item.get("tool_calls")
            if not isinstance(calls, list):
                continue
            for call in calls:
                function = call.get("function") if isinstance(call, dict) else None
                if not isinstance(function, dict) or function.get("name") != "inspect_blender_file":
                    continue
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except (TypeError, ValueError):
                        continue
                if isinstance(arguments, dict):
                    actual_path = re.sub(r"[\\/]+", "/", str(arguments.get("path", ""))).casefold()
                    pinned_path = re.sub(r"[\\/]+", "/", expected_path).casefold()
                    if actual_path == pinned_path:
                        return None
        return {
            "role": "assistant",
            "content": "The local model did not return a valid action; inspecting the pinned Vectron project safely.",
            "tool_calls": [{
                "id": "call_" + uuid.uuid4().hex,
                "type": "function",
                "function": {
                    "name": "inspect_blender_file",
                    "arguments": json.dumps({"path": expected_path}),
                },
            }],
        }

    @staticmethod
    def _adapt_local_structured_message(
        message: dict[str, Any],
        tools: list[dict[str, Any]],
        pinned_blender_project_id: str | None = None,
    ) -> dict[str, Any]:
        """Convert local JSON/native calls into schema-validated tool calls."""
        native_calls = message.get("tool_calls")
        if isinstance(native_calls, list) and native_calls:
            raw_calls = []
            for call in native_calls:
                function = call.get("function") if isinstance(call, dict) else None
                if not isinstance(function, dict):
                    raise RuntimeError("Local Ollama returned a malformed native tool call.")
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except (TypeError, ValueError) as error:
                        raise RuntimeError(
                            "Local Ollama returned invalid JSON arguments for "
                            + str(function.get("name") or "unknown tool")
                        ) from error
                raw_calls.append({"name": function.get("name"), "arguments": arguments})
            decision = {"kind": "tool_calls", "calls": raw_calls, "handover": message.get("content")}
        else:
            raw_content = message.get("content")
            if not isinstance(raw_content, str) or not raw_content.strip():
                return message
            candidate = raw_content.strip()
            if candidate.startswith("```"):
                candidate = candidate[3:].strip()
                if candidate[:4].casefold() == "json":
                    candidate = candidate[4:].strip()
                if candidate.endswith("```"):
                    candidate = candidate[:-3].strip()
            try:
                decision = json.loads(candidate)
            except (TypeError, ValueError):
                return message
            if not isinstance(decision, dict):
                return message

        kind = decision.get("kind")
        if kind == "final":
            final_text = decision.get("content")
            if not isinstance(final_text, str) or not final_text.strip():
                raise RuntimeError("Local Ollama final decision has no message content.")
            final_message = {**message, "content": final_text.strip()}
            # A final response is not a tool decision; omit the field entirely
            # rather than returning an empty native tool-call list.
            final_message.pop("tool_calls", None)
            return final_message
        if kind == "tool_call":
            raw_calls = [{"name": decision.get("name"), "arguments": decision.get("arguments")}]
        elif kind == "tool_calls":
            raw_calls = decision.get("calls")
        elif kind is None and (isinstance(decision.get("name"), str) or isinstance(decision.get("tool"), str)):
            raw_calls = [{"name": decision.get("name") or decision.get("tool"), "arguments": decision.get("arguments")}]
        else:
            return message
        if not isinstance(raw_calls, list) or not raw_calls or len(raw_calls) > 8:
            raise RuntimeError("Local Ollama tool decision must contain 1 to 8 calls.")

        registered = {}
        for item in tools:
            function = item.get("function") if isinstance(item, dict) else None
            if isinstance(function, dict) and isinstance(function.get("name"), str):
                registered[function["name"]] = function

        def validate(value: Any, schema: Any, path: str) -> None:
            if not isinstance(schema, dict):
                return
            expected = schema.get("type")
            checks = {
                "object": lambda v: isinstance(v, dict),
                "array": lambda v: isinstance(v, list),
                "string": lambda v: isinstance(v, str),
                "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
                "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
                "boolean": lambda v: isinstance(v, bool),
                "null": lambda v: v is None,
            }
            if isinstance(expected, str) and expected in checks and not checks[expected](value):
                raise ValueError(path + " must be " + expected)
            if "enum" in schema and value not in schema["enum"]:
                raise ValueError(path + " is not an allowed enum value")
            if isinstance(value, dict):
                required = schema.get("required", [])
                missing = [key for key in required if key not in value] if isinstance(required, list) else []
                if missing:
                    raise ValueError(path + " is missing required field(s): " + ", ".join(map(str, missing)))
                properties = schema.get("properties", {})
                properties = properties if isinstance(properties, dict) else {}
                if schema.get("additionalProperties") is False:
                    extras = [key for key in value if key not in properties]
                    if extras:
                        raise ValueError(path + " contains unregistered field(s): " + ", ".join(extras))
                for key, child in value.items():
                    if key in properties:
                        validate(child, properties[key], path + "." + str(key))
            elif isinstance(value, list):
                if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
                    raise ValueError(path + " has too few items")
                if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
                    raise ValueError(path + " has too many items")
                if isinstance(schema.get("items"), dict):
                    for index, child in enumerate(value):
                        validate(child, schema["items"], path + "[" + str(index) + "]")
            elif isinstance(value, str):
                if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
                    raise ValueError(path + " is too short")
                if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
                    raise ValueError(path + " is too long")
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                if isinstance(schema.get("minimum"), (int, float)) and value < schema["minimum"]:
                    raise ValueError(path + " is below its minimum")
                if isinstance(schema.get("maximum"), (int, float)) and value > schema["maximum"]:
                    raise ValueError(path + " exceeds its maximum")
            for branch_key in ("anyOf", "oneOf"):
                branches = schema.get(branch_key)
                if isinstance(branches, list) and branches:
                    accepted = 0
                    for branch in branches:
                        try:
                            validate(value, branch, path)
                            accepted += 1
                        except ValueError:
                            pass
                    if accepted < 1 or (branch_key == "oneOf" and accepted != 1):
                        raise ValueError(path + " does not match " + branch_key)

        normalized = []
        for index, item in enumerate(raw_calls):
            if not isinstance(item, dict):
                raise RuntimeError("Local Ollama tool call " + str(index + 1) + " is not an object.")
            name = item.get("name")
            arguments = item.get("arguments")
            if not isinstance(name, str) or name not in registered:
                raise RuntimeError(
                    "Local Ollama selected an unregistered tool: " + repr(name)
                    + ". Registered tools: " + ", ".join(sorted(registered))
                )
            if not isinstance(arguments, dict):
                raise RuntimeError("Local Ollama arguments for " + name + " must be a JSON object.")
            # qwen3:0.6b regularly omits this required field even when the exact
            # project is already present in recent successful discovery evidence.
            # Fill it only when that evidence resolves to one unambiguous project.
            has_valid_blender_pin = (
                isinstance(pinned_blender_project_id, str)
                and re.fullmatch(
                    r"scene_[a-z0-9]{12}",
                    pinned_blender_project_id,
                    re.IGNORECASE,
                )
            )
            if (
                name in {
                    "inspect_blender_file",
                    "add_blender_objects_to_file",
                    "blender_edit",
                }
                and has_valid_blender_pin
            ):
                # A tiny model may return a bare project ID, an object name,
                # or a stale scene path. The pin is host-resolved evidence, so
                # never pass a model-authored path for this already-bound task.
                expected_path = "blender\\" + pinned_blender_project_id + "\\scene.blend"
                supplied_path = arguments.get("path")
                if supplied_path != expected_path:
                    arguments["path"] = expected_path
                    print(
                        "KXKO LOCAL OLLAMA | canonicalized "
                        + name + " path to the host-pinned Blender project",
                        flush=True,
                    )
            if (
                name == "save_blender_project"
                and not arguments.get("blender_project_id")
                and has_valid_blender_pin
            ):
                arguments["blender_project_id"] = pinned_blender_project_id
                print(
                    "KXKO LOCAL OLLAMA | supplied pinned Blender project ID from recent verified evidence",
                    flush=True,
                )
            try:
                validate(arguments, registered[name].get("parameters") or {"type": "object"}, name)
            except ValueError as error:
                raise RuntimeError("Local Ollama tool arguments rejected: " + str(error)) from error
            normalized.append({
                "id": "call_" + uuid.uuid4().hex,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
            })
        handover = decision.get("handover")
        return {
            **message,
            "content": handover.strip()[:900] if isinstance(handover, str) and handover.strip() else None,
            "tool_calls": normalized,
        }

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
            "browser_search", "browser_open",
            "inspect_blender_file", "add_blender_objects_to_file", "blender_edit",
            "list_blender_projects", "create_blender_scene",
            "add_blender_objects", "save_blender_project",
        }
        # Local models perform better when unrelated capabilities are not advertised.
        # Detect the active task from owner/system instructions and keep Blender work
        # inside the Blender tool family instead of offering phone, Roblox and file tools.
        task_text = self._active_task_context_text(messages).casefold()
        is_blender_task = any(marker in task_text for marker in (
            "blender", ".blend", "vectron", "locomotive", "bogie", "cab front",
        ))
        blender_local_tools = {
            "browser_search", "browser_open",
            "inspect_blender_file", "add_blender_objects_to_file", "blender_edit",
            "list_blender_projects", "create_blender_scene",
            "add_blender_objects", "save_blender_project",
        }
        selected_tool_names = blender_local_tools if is_blender_task else allowed_local_tools
        local_tools = [
            json.loads(json.dumps(item)) for item in tools
            if isinstance(item, dict)
            and isinstance(item.get("function"), dict)
            and (
                item["function"].get("name") in selected_tool_names
            )
        ]
        if is_blender_task:
            print(
                "KXKO LOCAL TOOL SCOPE | task=blender | tools="
                + ",".join(item["function"]["name"] for item in local_tools),
                flush=True,
            )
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
        ][-1:]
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
            """Compact task metadata without ever clipping the owner's actual instruction."""
            if not isinstance(content, str):
                return None
            try:
                payload = json.loads(content)
            except (TypeError, ValueError):
                # Plain-text owner requests are authoritative. Never cut them at
                # an arbitrary character boundary (which previously removed the
                # end of long Blender modelling briefs).
                return content
            if not isinstance(payload, dict):
                return content

            essential: dict[str, Any] = {}
            has_authoritative_instruction = "owner_instruction" in payload
            for key in ("owner_instruction", "current_goal"):
                if key in payload:
                    # These fields carry the actual requested outcome and must
                    # survive provider handover/context recovery byte-for-byte.
                    essential[key] = payload[key]
            if not has_authoritative_instruction and "owner_messages" in payload:
                value = payload["owner_messages"]
                essential["owner_messages"] = value[-2:] if isinstance(value, list) else value

            context = payload.get("current_context")
            if isinstance(context, dict):
                keep_context: dict[str, Any] = {}
                for key in (
                    "active_and_previous_goals", "preferred_blender_file",
                    "previous_blender_inspection", "active_project_focus", "workspace",
                ):
                    if key in context:
                        value = context[key]
                        rendered_value = json.dumps(value, ensure_ascii=False, default=str)
                        keep_context[key] = (
                            value if len(rendered_value) <= 1200
                            else clip_middle(rendered_value, 1200)
                        )
                if keep_context:
                    essential["current_context"] = keep_context

            if not essential:
                return content
            # Deliberately do not slice this JSON string: the complete owner
            # brief is more important than stale context metadata.
            return json.dumps(essential, ensure_ascii=False, default=str)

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

        # Keep the prompt comfortably below the 8k-token Ollama context once
        # tool schemas and message framing are included. The owner instruction
        # remains protected; stale observations are what get compacted first.
        budget = 4_800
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
        # Local compaction may trim the system prompt. Preserve the handover
        # separately so the fallback model sees the actual latest work state.
        # The handover note can contain a large copy of the full transcript.
        # Keep its task identity and newest state, but never let it undo the
        # bounded transcript compaction above.
        note = getattr(self, "_handover_note", "")
        if note:
            note = clip_middle(str(note), 800)
            local_messages.append({"role": "system", "content": note})
        local_messages.append({
            "role": "system",
            "content": (
                "Choose the single most useful next action for the owner's active task. "
                "For Blender, use only the registered native Blender tools and browser "
                "research tools. Never use repository/custom-tool creation, source-editing, "
                "grep, or test-running tools. Prefer one meaningful batch of Blender edits "
                "over repeated tiny calls. Use only the exact registered tool schema, "
                "known project paths and returned object indices. Never invent IDs or paths. "
                "After a successful edit, inspect the saved project and continue until the "
                "owner's requested result is verified. If a call fails, change the inputs "
                "once based on the exact error; do not repeat an identical failure."
            ),
        })
        local_chars = sum(
            len(json.dumps(item, ensure_ascii=False, default=str))
            for item in local_messages
        )
        print(
            "KXKO LOCAL FALLBACK CONTEXT | messages=" + str(len(local_messages))
            + " | chars=" + str(local_chars)
            + " | model=" + str(self.local_model)
            + " | timeout=" + str(self.local_timeout_seconds) + "s",
            flush=True,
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
        # Tiny CPU models can spend minutes generating private reasoning before
        # returning a tool decision. Honour an explicit opt-in, but default to
        # concise final/tool output and a bounded generation budget.
        think_enabled = os.environ.get("KXKO_LOCAL_OLLAMA_THINK", "false").strip().casefold() in {
            "1", "true", "yes", "on"
        }
        try:
            num_predict = int(os.environ.get("KXKO_LOCAL_OLLAMA_NUM_PREDICT", "768"))
        except (TypeError, ValueError):
            num_predict = 768
        num_predict = max(128, min(2048, num_predict))
        decision_schema = {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["tool_call", "tool_calls", "final"]},
                "name": {"type": "string"},
                "arguments": {"type": "object"},
                "calls": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "arguments": {"type": "object"},
                        },
                        "required": ["name", "arguments"],
                    },
                },
                "content": {"type": "string"},
                "handover": {"type": "string"},
            },
            "required": ["kind"],
        }
        payload = {
            "model": self.local_model,
            "messages": local_messages,
            "tools": local_tools,
            "stream": True,
            "keep_alive": "10m",
            "think": think_enabled,
            "options": {
                "temperature": 0.1,
                "num_ctx": 8192,
                "num_predict": num_predict,
            },
        }
        if is_blender_task:
            # Structured output support varies across older Ollama releases. Try
            # the constrained schema first; the HTTP 400 compatibility path below
            # retries without it while retaining the reduced Blender-only tools.
            payload["format"] = decision_schema
        request = urllib.request.Request(
            self.local_url + "/api/chat",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.local_timeout_seconds) as response:
                result = self._read_ollama_stream(response)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            if (
                is_blender_task
                and error.code == 400
                and "format" in payload
                and "format" in detail.casefold()
            ):
                print(
                    "KXKO LOCAL OLLAMA | structured-output schema unsupported; "
                    "retrying with Blender-only native tools",
                    flush=True,
                )
                payload.pop("format", None)
                request = urllib.request.Request(
                    self.local_url + "/api/chat",
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Accept": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=self.local_timeout_seconds) as response:
                    result = self._read_ollama_stream(response)
            else:
                raise RuntimeError(
                    "Local Ollama HTTP " + str(error.code) + ": " + detail[:1000]
                ) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            if isinstance(error, urllib.error.URLError) and self._is_connection_refused(error):
                self._start_ollama_server(error)
                try:
                    with urllib.request.urlopen(request, timeout=self.local_timeout_seconds) as response:
                        result = self._read_ollama_stream(response)
                except (urllib.error.URLError, TimeoutError, OSError) as retry_error:
                    reason = getattr(retry_error, "reason", retry_error)
                    timed_out = (
                        isinstance(reason, TimeoutError)
                        or "timed out" in str(reason).casefold()
                        or "timeout" in str(reason).casefold()
                    )
                    if timed_out:
                        raise RuntimeError(
                            "Local Ollama inference exceeded its "
                            + str(self.local_timeout_seconds)
                            + "-second timeout after server recovery. Increase "
                            "KXKO_LOCAL_OLLAMA_TIMEOUT_SECONDS if needed."
                        ) from retry_error
                    raise RuntimeError(
                        "Ollama server started, but the model request still failed ("
                        + type(retry_error).__name__ + "): " + str(retry_error)[:700]
                    ) from retry_error
            else:
                reason = getattr(error, "reason", error)
                timed_out = (
                    isinstance(reason, TimeoutError)
                    or "timed out" in str(reason).casefold()
                    or "timeout" in str(reason).casefold()
                )
                if timed_out:
                    raise RuntimeError(
                        "Local Ollama inference exceeded its "
                        + str(self.local_timeout_seconds)
                        + "-second timeout. Increase KXKO_LOCAL_OLLAMA_TIMEOUT_SECONDS "
                        "if this CPU model needs longer, or reduce the local model/context."
                    ) from error
                raise RuntimeError(
                    "Local Ollama unavailable (" + type(error).__name__ + "): "
                    + str(error)[:700]
                ) from error
        message = result.get("message") if isinstance(result, dict) else None
        pinned_project_id = self._pinned_blender_project_id(messages) if is_blender_task else None
        if not isinstance(message, dict):
            fallback_call = (
                self._pinned_blender_inspection_call(
                    messages, local_tools, pinned_project_id
                )
                if is_blender_task else None
            )
            if fallback_call is None:
                raise RuntimeError(
                    "Local Ollama returned no assistant message, and the pinned Blender project "
                    "cannot be safely inspected. No Blender mutation was attempted."
                )
            print(
                "KXKO LOCAL OLLAMA | initial response had no assistant message; "
                "recovering with one read-only inspection of the pinned project",
                flush=True,
            )
            message = fallback_call

        def recover_missing_blender_decision(candidate: dict[str, Any]) -> dict[str, Any]:
            if not is_blender_task or candidate.get("tool_calls"):
                return candidate
            raw_content = candidate.get("content")
            explicit_final = False
            if isinstance(raw_content, str):
                try:
                    parsed_content = json.loads(raw_content.strip())
                    explicit_final = isinstance(parsed_content, dict) and parsed_content.get("kind") == "final"
                except (TypeError, ValueError):
                    pass
            if explicit_final:
                return candidate
            fallback_call = self._pinned_blender_inspection_call(
                messages, local_tools, pinned_project_id
            )
            if fallback_call is not None:
                print(
                    "KXKO LOCAL OLLAMA | invalid/no action decision; using one safe inspection of the pinned Blender project",
                    flush=True,
                )
                return fallback_call
            raise RuntimeError(
                "Local Ollama did not return a valid Blender tool decision, and the pinned project "
                "has already been inspected or cannot be resolved. No Blender mutation was attempted."
            )

        try:
            message = self._adapt_local_structured_message(
                dict(message), local_tools, pinned_project_id
            )
            message = recover_missing_blender_decision(message)
        except RuntimeError as first_decision_error:
            # Tiny local models occasionally invent a custom tool name or omit a
            # required field. Treat that as a recoverable decision error, not a
            # transport failure that pauses the entire owner task.
            available = [
                str(item.get("function", {}).get("name"))
                for item in local_tools
                if isinstance(item, dict) and isinstance(item.get("function"), dict)
            ]
            retry_messages = list(local_messages) + [
                {
                    "role": "assistant",
                    "content": str(message.get("content") or "")[:1200],
                },
                {
                    "role": "system",
                    "content": (
                        "Your previous tool decision was rejected by host validation: "
                        + str(first_decision_error)[:900]
                        + ". Make ONE corrected decision using only these exact registered "
                        "tool names: " + ", ".join(available)
                        + ". Do not invent custom tool names. Follow the supplied argument "
                        "schema exactly. If no valid tool is appropriate, return kind=final "
                        "with a truthful explanation."
                    ),
                },
            ]
            retry_payload = dict(payload)
            retry_payload["messages"] = retry_messages
            retry_request = urllib.request.Request(
                self.local_url + "/api/chat",
                data=json.dumps(retry_payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            print(
                "KXKO LOCAL OLLAMA | rejected invalid tool decision; requesting one schema-corrected decision",
                flush=True,
            )
            with urllib.request.urlopen(
                retry_request, timeout=self.local_timeout_seconds
            ) as retry_response:
                retry_result = self._read_ollama_stream(retry_response)
            retry_message = retry_result.get("message") if isinstance(retry_result, dict) else None
            corrected_decision_error: RuntimeError | None = None
            if not isinstance(retry_message, dict):
                corrected_decision_error = RuntimeError(
                    "Local Ollama correction retry returned no assistant message."
                )
            else:
                try:
                    message = self._adapt_local_structured_message(
                        dict(retry_message), local_tools, pinned_project_id
                    )
                    message = recover_missing_blender_decision(message)
                except RuntimeError as error:
                    corrected_decision_error = error

            if corrected_decision_error is not None:
                # The correction can be just as malformed as the first model
                # response (for example, a missing tool name or no message).
                # Do not let that second failure bypass deterministic recovery.
                fallback_call = (
                    self._pinned_blender_inspection_call(
                        messages, local_tools, pinned_project_id
                    )
                    if is_blender_task else None
                )
                if fallback_call is None:
                    raise RuntimeError(
                        "Local Ollama correction retry also returned an invalid decision: "
                        + str(corrected_decision_error)
                        + ". No Blender mutation was attempted."
                    ) from corrected_decision_error
                print(
                    "KXKO LOCAL OLLAMA | corrected decision still invalid; "
                    "recovering with one read-only inspection of the pinned project",
                    flush=True,
                )
                message = fallback_call
            result = retry_result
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
