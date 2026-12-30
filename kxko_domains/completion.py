"""Evidence rules applied before a session may call its task complete."""

from __future__ import annotations

import json

from .actions import action_result_failed

# Tools that only record or report state. Succeeding at one is not work.
BOOKKEEPING_TOOLS = frozenset({
    "complete_goal", "update_goal", "create_goal", "update_project_task",
    "create_project_plan", "register_project", "phone_reply",
    "list_capabilities", "remember",
})


def has_work_evidence(messages) -> bool:
    """True when at least one non-bookkeeping tool call succeeded."""
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "tool":
            continue
        if str(message.get("name") or "") in BOOKKEEPING_TOOLS:
            continue
        value = message.get("content")
        try:
            parsed = json.loads(value) if isinstance(value, str) else value
        except ValueError:
            parsed = value
        if isinstance(parsed, dict) and (
            parsed.get("status") in {"deferred", "approval_required"}
            or parsed.get("approval_required") is True
            or ("success" in parsed and parsed.get("success") is not True)
        ):
            continue
        if not action_result_failed(parsed):
            return True
    return False
