"""Deterministic model routing: select capability first, not a fixed model ladder."""
from __future__ import annotations

import re
from typing import Iterable


_CODE_PATTERN = re.compile(
    r"\b(code|coding|program|programming|debug|refactor|implement|script|python|javascript|typescript|lua|roblox|blender|sql|api|architecture|repository|github|build|compile|test suite|3d|3-d|modell?ing|model|mesh|sculpt|sculpting|geometry|rig|rigging|uv|texture|material|scenery|asset|locomotive|train|vehicle)\b",
    re.IGNORECASE,
)
_RESEARCH_PATTERN = re.compile(
    r"\b(research|compare|investigate|analyse|analyze|architecture|design a system|root cause|deep dive)\b",
    re.IGNORECASE,
)


def route_profile_for(system: object, user: object, required_fields: Iterable[str] = ()) -> str:
    fields = set(required_fields or ())
    if {"assessment", "usefulness", "next_direction"}.issubset(fields):
        return "evaluation"
    text = str(user).casefold()
    if {"goal", "summary", "action"}.issubset(fields):
        return "engineering" if _CODE_PATTERN.search(text) else "owner_decision"
    if _CODE_PATTERN.search(text):
        return "engineering"
    if _RESEARCH_PATTERN.search(text):
        return "research"
    return "fast"


def _unique(items: Iterable[str]) -> list[str]:
    result: list[str] = []
    for item in items:
        if item and item not in result:
            result.append(item)
    return result


def provider_order_for(
    *,
    profile: str,
    configured_primary: str,
    configured_order: Iterable[str],
    complex_order: Iterable[str],
    has_anthropic_key: bool,
) -> list[str]:
    """Return a short, capability-matched route with no safety-model detour."""
    local_decision = ["ollama_decision", "ollama"]
    local_engineering = ["ollama_coder"]
    fast_hosted = ["anthropic_fast"] if has_anthropic_key else []
    reasoning_hosted = ["anthropic_reasoning"] if has_anthropic_key else []

    if profile == "evaluation":
        preferred = local_decision
    elif profile == "engineering":
        # Keep a compact decision model after the coder specialist. Under
        # critical RAM pressure the resource policy removes ollama_coder,
        # leaving this small model as the final local decision fallback.
        preferred = reasoning_hosted + ["openrouter_assist"] + local_engineering + ["ollama_decision"]
    elif profile == "research":
        preferred = reasoning_hosted + ["openrouter_assist"] + local_decision
    elif profile == "owner_decision":
        preferred = fast_hosted + ["openrouter_assist"] + local_decision
    elif profile == "fast":
        # Routine tasks stay cheap/local unless the fast hosted model is set up.
        preferred = fast_hosted + local_decision + ["openrouter_assist"]
    else:
        preferred = fast_hosted + local_decision + ["openrouter_assist"]

    if configured_primary.startswith("ollama"):
        if profile == "engineering":
            # A coding specialist is the one local fallback; do not immediately
            # reload the same task into a second general-purpose local model.
            preferred.extend([provider for provider in configured_order if provider == "ollama_coder"])
        elif profile == "evaluation":
            preferred.extend([configured_primary, *configured_order])
        else:
            preferred.extend([configured_primary, *configured_order, *complex_order])
    else:
        preferred.extend([configured_primary, *configured_order, *complex_order])

    return [provider for provider in _unique(preferred) if provider != "nvidia_escalation"]
