"""Client for the staged Kxko V2 native tool-use gateway."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any


class SupabaseToolTransport:
    """OpenAI-compatible messages/tool-calls transport through Supabase Edge Functions.

    API credentials stay server-side. Assistant tool_calls are returned to the
    same ContinuousToolAgent conversation without conversion or loss.
    """

    def __init__(
        self,
        *,
        url: str | None = None,
        agent_secret: str | None = None,
        model: str | None = None,
        profile: str = "fast",
        timeout_seconds: int = 180,
    ):
        self.url = (
            url
            or os.environ.get(
                "KXKO_AGENT_V2_URL",
                "https://ggewdpazpeoielbqrcgm.supabase.co/functions/v1/kxko-agent-v2",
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

    def __call__(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        model: str | None = None,
    ) -> dict[str, Any]:
        if not self.url:
            raise RuntimeError("KXKO_AGENT_V2_URL is not configured.")
        if not self.agent_secret:
            raise RuntimeError("KXKO_AGENT_SECRET is not configured.")

        payload = {
            "messages": messages,
            "tools": tools,
            "model": model or self.model,
            "parallel_tool_calls": True,
            "profile": self.profile,
        }
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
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
            try:
                payload = json.loads(raw)
                detail = payload.get("error") or payload.get("message") or raw[:4000]
            except ValueError:
                detail = raw[:4000]
            raise RuntimeError(
                "Kxko V2 agent gateway HTTP " + str(error.code) + ": " + str(detail)[:4000]
            ) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise RuntimeError(
                "Kxko V2 agent gateway transport failed: "
                + type(error).__name__ + ": " + str(error)[:1000]
            ) from error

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
        return result
