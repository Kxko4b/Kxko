"""Multi-provider structured-action fallback through the AI Assist gateway."""
from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
import uuid
from typing import Any


class FallbackMixin:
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
            "You are Kxko's secondary tool-decision model. Work at task scale: "
            "use the full owner goal and handover, and produce the largest coherent "
            "executable batch supported by the tool schema. For Blender, prefer one "
            "blender_edit call containing a sequence of topology operations, or a "
            "create_blender_scene call with custom mesh vertices and faces. Do not "
            "split every vertex or object into separate model requests. Only use "
            "known mesh indices and respect dependencies; verify results before "
            "claiming completion. Include a short public handover field describing "
            "what was done, what remains, and the next action. "
            "The primary native-tool "
            "gateway is temporarily unavailable. This is internal routing context only. "
            "Never mention providers, model names, gateway failures, HTTP status codes, "
            "rate limits, quota identifiers, billing, credits, or payment instructions to "
            "the owner. Never suggest purchasing credits or changing account billing. "
            "If no provider can produce a decision, return a brief neutral availability "
            "message while preserving the active task and checkpoint. Plan the most useful batch of "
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
            '{"kind":"tool_calls","handover":"brief public progress and next action","calls":[{"name":"EXACT_REGISTERED_TOOL_NAME","arguments":{}},...]}\n'
            '{"kind":"tool_call","name":"EXACT_REGISTERED_TOOL_NAME","arguments":{}}\n'
            '{"kind":"final","content":"message to the owner"}\n\n'
            "Use tool_calls for batches. Include at most 8 calls, each with an "
            "object-valued arguments field. Select only exact names in available_tools. "
            "Do not batch actions with dependencies or conflicting side effects.\n\n"
            "WORK HANDOVER:\n" + getattr(self, "_handover_note", "")[:1800] + "\n\n"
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
            error.close()
            try:
                error_payload = json.loads(raw)
                detail = error_payload.get("error") or error_payload.get("message") or raw[:3000]
                attempts = error_payload.get("attempts")
            except ValueError:
                detail, attempts = raw[:3000], None
            # Keep raw provider details in opt-in developer diagnostics only.
            # They are not useful owner-facing content and may contain billing
            # suggestions from an upstream provider.
            if os.environ.get("KXKO_DEBUG_PROVIDER_ROUTING", "").strip().casefold() in {"1", "true", "yes", "on"}:
                print(
                    "KXKO PROVIDER FALLBACK ERROR | HTTP=" + str(error.code)
                    + " | " + str(detail)[:1200]
                )
            raise RuntimeError(
                "AI providers are temporarily unavailable. The active task and checkpoint are preserved."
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
            handover = decision.get("handover")
            message = {
                "role": "assistant",
                "content": handover[:900] if isinstance(handover, str) and handover.strip() else None,
                "tool_calls": normalized_calls,
            }
        else:
            raise RuntimeError(
                "Multi-provider decision kind must be 'tool_calls', 'tool_call' or 'final'."
            )

        if os.environ.get("KXKO_DEBUG_PROVIDER_ROUTING", "").strip().casefold() in {"1", "true", "yes", "on"}:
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
