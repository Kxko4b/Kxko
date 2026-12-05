"""Deterministic model routing: select capability first, not a fixed model ladder."""
from __future__ import annotations

import re
from typing import Iterable


_CODE_PATTERN = re.compile(
    r"\b(code|coding|program|programming|debug|refactor|implement|script|python|javascript|typescript|lua|roblox|blender|sql|api|architecture|repository|github|build|compile|test suite)\b",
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
    # For owner decisions, classify the actual task payload, not the enormous
    # system/tool prompt. The latter contains incidental code-related vocabulary.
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
    local_engineering = ["ollama_coder", "ollama"]
    fast_hosted = ["anthropic_fast"] if has_anthropic_key else []
    reasoning_hosted = ["anthropic_reasoning"] if has_anthropic_key else []

    if profile == "evaluation":
        preferred = local_decision
    elif profile == "engineering":
        preferred = reasoning_hosted + ["openrouter_assist"] + local_engineering
    elif profile == "research":
        preferred = reasoning_hosted + ["openrouter_assist"] + local_decision
    elif profile in {"owner_decision", "fast"}:
        preferred = fast_hosted + ["openrouter_assist"] + local_decision
    else:
        preferred = fast_hosted + ["openrouter_assist"] + local_decision

    # Honour an explicitly configured local primary without allowing it to
    # displace a configured hosted reasoning provider on complex work.
    if configured_primary.startswith("ollama"):
        if profile == "engineering":
            preferred.extend([configured_primary, *complex_order, *configured_order])
        elif profile == "evaluation":
            preferred.extend([configured_primary, *configured_order])
        else:
            preferred.extend([configured_primary, *configured_order, *complex_order])
    else:
        preferred.extend([configured_primary, *configured_order, *complex_order])

    # Normal planning must never fall back to the NVIDIA safety/escalation route.
    return [provider for provider in _unique(preferred) if provider != "nvidia_escalation"]
