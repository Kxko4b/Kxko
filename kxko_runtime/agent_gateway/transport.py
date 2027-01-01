"""Supabase-backed tool transport: native tools first, decision gateway fallback."""
from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
import uuid
from typing import Any

from .compaction import CompactionMixin
from .local_fallback import LocalFallbackMixin
from .fallback import FallbackMixin


class SupabaseToolTransport(CompactionMixin, LocalFallbackMixin, FallbackMixin):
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
        # Local inference must never wait indefinitely. The default allows
        # slower CPU-only machines time to load and generate, while remaining
        # bounded. Owners can tune it without editing code.
        if local_timeout_seconds is None:
            raw_local_timeout = os.environ.get(
                "KXKO_LOCAL_OLLAMA_TIMEOUT_SECONDS", "300"
            )
            try:
                local_timeout_seconds = int(raw_local_timeout)
            except (TypeError, ValueError):
                local_timeout_seconds = 300
        self.local_timeout_seconds = max(10, min(1800, int(local_timeout_seconds)))
        self._assist_only = False
        self._fallback_turns = 0
        self._last_route = 'none'
        self._handover_note = ''
        # Memoised prompt-cache key: system prompt + tool catalogue are stable
        # for the whole session, so avoid re-serialising the catalogue every turn.
        self._prompt_cache_memo: dict[str, Any] | None = None

    def _derive_prompt_cache_key(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
    ) -> str:
        """Derive a stable cache key for the pre-generated system prompt + tools.

        The key only changes when the system text or tool catalogue changes, so
        repeated tool-decision turns reuse the memo instead of JSON-encoding the
        entire tool catalogue again.
        """
        system = messages[0].get("content") if messages else ""
        memo = self._prompt_cache_memo
        if (
            isinstance(system, str)
            and memo is not None
            and memo["system"] == system
            and memo["tools_id"] == id(tools)
            and memo["tools_len"] == len(tools)
        ):
            return memo["key"]
        cache_source = json.dumps(
            {"system": system, "tools": tools},
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
        key = hashlib.sha256(cache_source.encode("utf-8")).hexdigest()[:40]
        if isinstance(system, str):
            self._prompt_cache_memo = {
                "system": system,
                "tools_id": id(tools),
                "tools_len": len(tools),
                "key": key,
            }
        return key

    @staticmethod
    def _make_handover(messages: list[dict[str, Any]], previous_route: str) -> str:
        """Transfer public work state, not hidden reasoning or invented progress."""
        evidence = []
        public_updates = []
        for item in messages:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = item.get("content")
            if role == "assistant" and isinstance(content, str) and content.strip():
                public_updates.append(content.strip()[:900])
            if role == "tool":
                evidence.append({
                    "tool": item.get("name") or item.get("tool_call_id") or "unknown",
                    "result": str(content or "")[:1300],
                })
        if not evidence and not public_updates:
            return ""
        return (
            "WORK HANDOVER (previous route: " + previous_route + "). "
            "Continue the same owner task. The previous model's public updates and "
            "actual tool results follow. Results are evidence, not proof of completion. "
            "Do not repeat completed work; check failures and continue with the next "
            "unfinished action. If an update conflicts with tool evidence, trust the evidence. "
            "In your public progress update state what changed, what remains, and the next "
            "concrete action so a later model can continue.\n"
            + json.dumps({"public_updates": public_updates[-3:], "recent_results": evidence[-8:]},
                         ensure_ascii=False, default=str)
        )

    @staticmethod
    def _active_task_context_text(messages: list[dict[str, Any]]) -> str:
        """Read the newest owner request and only relevant durable task memory."""
        latest_user = ""
        for item in reversed(messages):
            if isinstance(item, dict) and item.get("role") == "user":
                latest_user = str(item.get("content") or "")
                break
        explicit_task = [
            str(item.get("content") or "")
            for item in messages
            if isinstance(item, dict)
            and item.get("role") == "system"
            and str(item.get("content") or "").startswith(("CURRENT TASK:", "OWNER TASK:"))
        ]
        # Generic continuation turns inherit task memory; a new substantive owner
        # request takes precedence over the previous task memory.
        follow_up = latest_user.strip().casefold() in {
            "", "continue", "continue.", "go on", "go on.", "keep going",
            "proceed", "proceed.", "do it", "do it.", "carry on", "carry on.",
        }
        memories = []
        if follow_up:
            memories = [
                str(item.get("content") or "")
                for item in messages
                if isinstance(item, dict)
                and item.get("role") == "system"
                and str(item.get("content") or "").startswith(
                    ("<!-- KXKO TASK MEMORY START -->", "TASK MEMORY")
                )
            ][-2:]
        return "\\n".join([latest_user, *explicit_task, *memories])

    @staticmethod
    def _custom_tool_is_relevant(name: str, task_kind: str) -> bool:
        """Allow task-specific custom tools plus narrowly scoped source-maintenance tools."""
        if not name.startswith("custom_"):
            return False
        normalized = name.casefold()[len("custom_"):]
        while normalized.startswith("custom_"):
            normalized = normalized[len("custom_"):]
        if task_kind == "blender":
            import re
            if re.search(
                r"(?:^|_)(?:blender|mesh|geometry|scene|vertex|vertices|face|faces|"
                r"material|render|camera|object|locomotive|bogie|pantograph|livery)(?:_|$)",
                normalized,
            ):
                return True
            # These tools inspect or safely test Kxko source when self-repair is
            # genuinely required. Generic game, Roblox, and timer tools stay hidden.
            return normalized in {
                "ctx_extract", "file_grep", "fn_extract", "fn_slice",
                "repo_read_lines", "repo_insert_before",
                "py_compile_check", "run_unittests",
            }
        return False

    @staticmethod
    def _strip_disabled_phone_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Remove stale phone-only tool exchanges from desktop conversations."""
        disabled = {"phone_reply", "phone_question", "phone_notification", "phone_thought"}
        blocked_call_ids: set[str] = set()
        cleaned: list[dict[str, Any]] = []
        for item in messages:
            if not isinstance(item, dict):
                continue
            if item.get("role") == "assistant" and isinstance(item.get("tool_calls"), list):
                kept_calls = []
                for call in item["tool_calls"]:
                    function = call.get("function") if isinstance(call, dict) else None
                    name = str(function.get("name") or "") if isinstance(function, dict) else ""
                    if name in disabled:
                        call_id = call.get("id")
                        if isinstance(call_id, str) and call_id:
                            blocked_call_ids.add(call_id)
                        continue
                    kept_calls.append(call)
                if not kept_calls and not str(item.get("content") or "").strip():
                    continue
                cleaned.append({**item, "tool_calls": kept_calls})
                continue
            if item.get("role") == "tool" and str(item.get("tool_call_id") or "") in blocked_call_ids:
                continue
            cleaned.append(item)
        return cleaned
    @staticmethod
    def _scope_tools_for_task(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Keep desktop Blender decisions focused and pin an already discovered project."""
        task_text = SupabaseToolTransport._active_task_context_text(messages)
        folded = task_text.casefold()
        is_blender = any(term in folded for term in (
            "blender", ".blend", "vectron", "locomotive", "bogie", "cab front",
        ))
        if not is_blender:
            return tools, None

        # A project path must be evidenced by the active request or recent tool
        # results, not by an unrelated old conversation turn.
        import re
        recent_evidence = "\n".join(
            str(item.get("content") or "")
            for item in messages[-20:]
            if isinstance(item, dict) and item.get("role") in {"tool", "user"}
        )
        # Prefer the explicit NS Vectron project from the latest successful
        # project-discovery result over a later hallucinated path in the transcript.
        target_path = None
        for item in reversed(messages[-20:]):
            if not isinstance(item, dict) or item.get("role") != "tool":
                continue
            if str(item.get("name") or "") != "list_blender_projects":
                continue
            raw_projects = item.get("content")
            if isinstance(raw_projects, str):
                try:
                    raw_projects = json.loads(raw_projects)
                except (TypeError, ValueError):
                    raw_projects = None
            if isinstance(raw_projects, dict):
                raw_projects = raw_projects.get("projects") or raw_projects.get("result") or raw_projects.get("items")
            if isinstance(raw_projects, str):
                try:
                    raw_projects = json.loads(raw_projects)
                except (TypeError, ValueError):
                    raw_projects = None
            if isinstance(raw_projects, list):
                candidates = [
                    project for project in raw_projects
                    if isinstance(project, dict)
                    and project.get("blend_file")
                    and "vectron" in str(project.get("name") or "").casefold()
                    and "ns" in str(project.get("name") or "").casefold()
                ]
                def rank_project(project):
                    name = str(project.get("name") or "").casefold()
                    return (
                        100 * ("193 759" in name or "193_759" in name)
                        + 50 * ("ms 193 759" in name)
                        + 10 * ("local" in name)
                        - 100 * (name == "ns_vectron_locomotive")
                    )
                if candidates:
                    target_path = str(max(candidates, key=rank_project).get("blend_file") or "").strip()
            if target_path:
                break
        if not target_path:
            paths = re.findall(
                r'(?i)(?:[a-z]:[\\/]+)?[^\r\n"<>]*?scene_[a-z0-9]{12}[\\/]+scene\.blend',
                task_text + "\n" + recent_evidence,
            )
            target_path = paths[-1].strip().rstrip(" ,;") if paths else None
        allowed = {
            "browser_search", "browser_open", "inspect_blender_file",
            "add_blender_objects_to_file", "blender_edit", "list_blender_projects",
            "create_blender_scene", "add_blender_objects", "save_blender_project",
            "create_tool", "list_custom_tools", "delete_custom_tool",
            "self_edit_source",
        }
        if target_path:
            allowed.discard("list_blender_projects")
            allowed.discard("create_blender_scene")
        scoped = []
        for item in tools:
            if not isinstance(item, dict) or not isinstance(item.get("function"), dict):
                continue
            name = str(item["function"].get("name") or "")
            if name in allowed or SupabaseToolTransport._custom_tool_is_relevant(name, "blender"):
                scoped.append(item)
        return scoped, target_path

    def __call__(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        model: str | None = None,
    ) -> dict[str, Any]:
        # The phone bridge is intentionally disabled in this desktop runtime.
        # Never advertise phone-only reply/notification tools to a desktop model;
        # doing so previously produced invalid phone_reply calls and paused tasks.
        disabled_phone_tools = {
            "phone_reply", "phone_question", "phone_notification", "phone_thought",
        }
        tools = [
            item for item in tools
            if not (
                isinstance(item, dict)
                and isinstance(item.get("function"), dict)
                and item["function"].get("name") in disabled_phone_tools
            )
        ]
        messages = self._strip_disabled_phone_history(messages)
        routed_tools, pinned_blend_path = self._scope_tools_for_task(messages, tools)
        is_blender_task = routed_tools is not tools
        if is_blender_task:
            print(
                "KXKO TASK TOOL SCOPE | task=blender | tools="
                + ",".join(
                    item["function"]["name"] for item in routed_tools
                    if isinstance(item, dict) and isinstance(item.get("function"), dict)
                ),
                flush=True,
            )
        self._handover_note = self._make_handover(messages, self._last_route)
        if pinned_blend_path:
            self._handover_note += (
                "\nPINNED BLENDER PROJECT: " + pinned_blend_path
                + ". Continue editing and saving this exact project. Do not list projects "
                "or create a replacement scene unless the owner explicitly changes target."
            )
        # Native providers, hosted fallback and local Ollama receive the same
        # concrete research and self-repair instructions.
        routed_messages = [dict(item) for item in messages]
        guidance = ""
        if is_blender_task:
            guidance = (
                "BLENDER RESEARCH AND SELF-REPAIR RULES:\n"
                "1. Browser research must use specific, evidence-seeking queries. Never submit "
                "abstract searches such as 'train', 'locomotive', 'Vectron' or 'NS train'. "
                "For this task, compose searches from the exact subject plus a visual/detail "
                "target, e.g. 'Siemens Vectron MS 193 759 Nederlandse Spoorwegen side view', "
                "'NS yellow blue Siemens Vectron cab front windshield', or "
                "'Siemens Vectron roof equipment pantograph arrangement'. Use 3-5 distinct "
                "queries only when research is needed; open useful result pages and record "
                "the source URL and the concrete fact or visible feature it supports. Do not "
                "treat search-result snippets as verified dimensions.\n"
                "2. You have persistent self-authored tool creation. If a capability is "
                "missing, or a non-trivial operation must be repeated, call create_tool with "
                "a focused reusable Python implementation, provide test_arguments, run its "
                "smoke test, then invoke custom_<name> and verify its output. Check "
                "list_custom_tools first to avoid duplicates. Do not merely describe a tool "
                "you could create.\n"
                "3. You can maintain your own Python source. If the blocker is a defect or "
                "missing capability in Kxko itself, first inspect the relevant source and "
                "error, then use self_edit_source with a minimal patch and a focused "
                "test_module where possible. The edit is backed up and automatically rolled "
                "back if compilation/tests fail. Run the focused test and verify the actual "
                "result; a running process does not hot-reload edited code, so report when a "
                "restart is required. Never edit blindly or claim a fix without verification.\n"
                "4. RECOVERY: classify the exact failure (bad arguments/schema, wrong path, "
                "missing capability, provider/network, dependency, or application error). "
                "Correct the cause and retry once with materially changed inputs. If it is a "
                "Kxko code defect, self-edit and test; if it is a missing repeatable operation, "
                "forge a custom tool. If the same failure persists, switch to a different "
                "verified method and continue the owner task. Do not loop identical calls, "
                "silently abandon the task, or report a generic blocker without the exact "
                "error and the recovery attempted.\n"
                "5. COMPLETION: for a requested build or edit, do not choose a final answer merely "
                "because you have described a plan. Continue until the requested changes have "
                "actually been applied, the correct project has been saved, and a fresh inspection "
                "confirms the result. If the task is only a question or research request, answer "
                "normally without inventing a build requirement."
            )
        if self._handover_note:
            guidance = (guidance + "\n\n" if guidance else "") + self._handover_note
        if guidance:
            if routed_messages and routed_messages[0].get("role") == "system":
                routed_messages[0]["content"] = str(routed_messages[0].get("content") or "") + (
                    "\n\n" + guidance
                )
            else:
                routed_messages.insert(0, {"role": "system", "content": guidance})
        result = self._call_provider(routed_messages, routed_tools, model)
        self._last_route = str(result.get("provider") or "native_gateway") + ":" + str(result.get("model") or model or self.model)
        return result

    def _call_provider(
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
        prompt_cache_key = self._derive_prompt_cache_key(messages, tools)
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

                if error.code == 413 or self._is_context_overflow_error(detail):
                    compacted = self._compact_messages_for_context(messages, 14000 if error.code == 413 else 22000)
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
                # Authentication failures and invalid tool names must surface
                # loudly. A task-policy 403 is different: AI Assist may reject
                # the requested task while local Ollama is still a valid route.
                hosted_folded = hosted_message.casefold()
                task_policy_rejection = (
                    "http 403" in hosted_folded
                    and any(marker in hosted_folded for marker in (
                        "task not allowed",
                        "task_not_allowed",
                        "task is not enabled",
                    ))
                )
                if (
                    "unregistered tool" in hosted_folded
                    or "http 401" in hosted_folded
                    or ("http 403" in hosted_folded and not task_policy_rejection)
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


# Bind the forward reference used by the compaction mixin.
from . import compaction as _compaction  # noqa: E402

_compaction.SupabaseToolTransport = SupabaseToolTransport
