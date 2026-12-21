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
    if "phone_reply" in fields or {"intent", "confidence", "reason"}.issubset(fields):
        return "owner_answer"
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


_PAID_PROVIDERS = {
    "anthropic", "anthropic_fast", "anthropic_reasoning", "openai",
}


def provider_order_for(
    *,
    profile: str,
    configured_primary: str,
    configured_order: Iterable[str],
    complex_order: Iterable[str],
    has_anthropic_key: bool,
    allow_paid: bool = False,
) -> list[str]:
    """Return a short, capability-matched route with no safety-model detour.

    Paid providers/models are excluded from automatic fallback unless the owner
    explicitly opts in with allow_paid=True (KXKO_ALLOW_PAID_PROVIDERS=true).
    """
    local_decision = ["ollama_decision", "ollama"]
    local_engineering = ["ollama_coder"]
    fast_hosted = ["anthropic_fast"] if has_anthropic_key and allow_paid else []
    reasoning_hosted = ["anthropic_reasoning"] if has_anthropic_key and allow_paid else []
    configured_order = list(configured_order)
    complex_order = list(complex_order)
    if not allow_paid:
        configured_primary = "" if configured_primary in _PAID_PROVIDERS else configured_primary
        configured_order = [item for item in configured_order if item not in _PAID_PROVIDERS]
        complex_order = [item for item in complex_order if item not in _PAID_PROVIDERS]

    if profile == "owner_answer":
        # Owner-facing answers should use the hosted free reasoning route first
        # when available, then the configured primary local model. The tiny
        # decision model remains a last-resort fallback, not the default writer.
        preferred = fast_hosted + ["openrouter_assist", configured_primary] + local_decision
    elif profile == "evaluation":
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
