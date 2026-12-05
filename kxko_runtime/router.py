"""Deterministic model routing: select capability first, not a fixed model ladder."""
from __future__ import annotations

import re
from typing import Iterable


_CODE_PATTERN = re.compile(
    r"\\b(code|coding|program|programming|debug|refactor|implement|script|python|javascript|typescript|lua|roblox|blender|sql|api|architecture|repository|github|build|compile|test suite)\\b",
    re.IGNORECASE,
)
_RESEARCH_PATTERN = re.compile(
    r"\\b(research|compare|investigate|analyse|analyze|architecture|design a system|root cause|deep dive)\\b",
    re.IGNORECASE,
)


def route_profile_for(system: object, user: object, required_fields: Iterable[str] = ()) -> str:
    fields = set(required_fields or ())
    if {"assessment", "usefulness", "next_direction"}.issubset(fields):
        return "evaluation"
    if {"goal", "summary", "action"}.issubset(fields):
        text = (str(system) + " " + str(user)).casefold()
        if _CODE_PATTERN.search(text):
            return "engineering"
        return "owner_decision"
    text = (str(system) + " " + str(user)).casefold()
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
    """Return a short, capability-matched route with no safety-model detour.

    Anthropic is only attempted when its key is present. The secured gateway is
    the next hosted option; local models are bounded fallbacks, not the default
    for tasks that need stronger reasoning.
    """
    local_decision = ["ollama_decision", "ollama"]
    local_engineering = ["ollama_coder", "ollama"]
    hosted = ["anthropic"] if has_anthropic_key else []

    if profile == "evaluation":
        preferred = local_decision
    elif profile == "engineering":
        preferred = hosted + ["openrouter_assist"] + local_engineering
    elif profile == "research":
        preferred = hosted + ["openrouter_assist"] + local_decision
    elif profile == "owner_decision":
        preferred = hosted + ["openrouter_assist"] + local_decision
    else:
        preferred = hosted + ["openrouter_assist"] + local_decision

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

    # Never reintroduce the old NVIDIA safety/escalation route into planning.
    return [p for p in _unique(preferred) if p != "nvidia_escalation"]
