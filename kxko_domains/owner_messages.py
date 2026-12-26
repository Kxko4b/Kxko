"""Owner-message classification and phone payload normalisation."""

from __future__ import annotations

import re
import uuid

from kxko_runtime.desktop_messages import (
    split_desktop_request_body, desktop_message_requests_execution,
    desktop_message_has_explicit_action_request, classify_desktop_message_intent,
)



def normalise_phone_message_payload(event_id, payload):
    """Ensure every outbound message has stable UUID conversation and message IDs."""
    if not isinstance(payload, dict):
        return payload, False
    normalised = dict(payload)
    changed = False

    try:
        conversation_id = str(uuid.UUID(str(normalised.get("conversation_id", ""))))
    except (ValueError, TypeError, AttributeError):
        conversation_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL, "kxko-phone-conversation:" + str(event_id)
        ))
        changed = True
    if normalised.get("conversation_id") != conversation_id:
        normalised["conversation_id"] = conversation_id
        changed = True

    try:
        message_id = str(uuid.UUID(str(normalised.get("id", ""))))
    except (ValueError, TypeError, AttributeError):
        message_id = str(uuid.uuid5(
            uuid.NAMESPACE_URL, "kxko-phone-message:" + str(event_id)
        ))
        changed = True
    if normalised.get("id") != message_id:
        normalised["id"] = message_id
        changed = True

    return normalised, changed


def owner_task_replaces_active_work(messages):
    """Only an actual new instruction replaces the current goal; corrections add context."""
    if not messages:
        return False
    body = re.sub(r"\bu\b", "you", split_desktop_request_body(messages[-1][3])[0].strip().casefold())
    # Comprehension questions are conversational, not task replacements.
    if re.match(
        r"^(?:do|did|are|were|have|has|is|was)\\s+you\\s+"
        r"(?:understand|know|remember|mean|think|agree|see)\\b",
        body,
    ):
        return False
    if len(messages[-1]) >= 3 and messages[-1][2] == "desktop_task":
        return True
    if len(messages[-1]) >= 3 and messages[-1][2] == "desktop_chat" and desktop_message_requests_execution(body):
        return True
    # Phone messages use the same direct-imperative detector as desktop chat.
    # This catches requests such as "Model the BR648 in Blender" without
    # maintaining a second, incomplete list of action verbs below.
    if desktop_message_has_explicit_action_request(body):
        return True
    # Explicitly stopping a sticky commitment is itself an owner task-control action.
    if owner_explicitly_stops_persistent_work(body):
        return True
    new_task_patterns = (
        # Explicit PRIORITY: prefixes may be followed directly by an imperative.
        r"^\s*new\s+task\s*:",
        r"^\s*priority\s*:\s*(?:please\s+)?(?:do|make|build|create|start|begin|fix|resolve|research|investigate|implement|develop|design|write|update|change|add|remove|install|configure|test|run|launch|open|continue|resume|finish|complete|set\s+up|look\s+into|work\s+on|verify|inspect|check|confirm|read|list|report|find|review|diagnose|summarize|explain|compare)\b",
        # Explicit diagnostic/task prefixes are common in phone instructions.
        r"^\s*(?:priority\s+)?(?:diagnostic|task|instruction)\s*:",
        r"^\s*(?:first|before\s+anything\s+else|priority)\s*[, :]\s*(?:please\s+)?(?:verify|inspect|check|confirm|read|list|report|find|review|diagnose|test|fix|make|build|create|investigate)\b",
        r"^\s*(?:please\s+)?(?:do|make|build|create|start|begin|fix|resolve|research|investigate|implement|develop|design|write|update|change|add|remove|install|configure|test|run|launch|open|continue|resume|finish|complete|set\s+up|look\s+into|work\s+on|verify|inspect|check|confirm|read|list|report|find|review|diagnose|summarize|explain|compare)\b",
        r"(?:^|[.!?]\s+)(?:please\s+)?(?:do|make|build|create|start|begin|fix|resolve|research|investigate|implement|develop|design|write|update|change|add|remove|test|run|continue|finish|complete|verify|inspect|check|confirm|read|list|report|find|review|diagnose|summarize|explain|compare)\s+(?:the|your|this|my|all|everything)\b",
        r"\b(?:i want you to|i need you to|your task is to|i want kxko to|kxko's task is to)\b",
        r"\b(?:you|kxko|the agent)\s+(?:should|must|need to|needs to)\s+(?:only\s+)?(?:make|create|edit|improve|modify|see|read|get|understand|follow|work|focus|concentrate|use)\b",
        r"\b(?:you|kxko|the agent)\s+(?:should|must|need to|needs to)\s+be\s+able\s+to\s+(?:see|read|get|understand|recognise|recognize|infer|extract|follow|focus|concentrate|identify|complete|execute)\b",
        r"\b(?:new task|instead,?\s+(?:do|make|build|create|work)|forget that,?\s+(?:do|make|build|create))\b",
        r"\b(?:pause|stop)\s+(?:what|whatever)\s+(?:you(?:'re| are))\s+doing\b",
        r"\b(?:correction|update|change\s+of\s+priority)\b.{0,200}\b(?:the\s+)?active\s+task\s+is\b",
        r"\b(?:the|my|this)\s+.{1,80}\s+(?:isn't|isnt|is\s+not|wasn't|wasnt|was\s+not|won't|wont|doesn't|doesnt|does\s+not|no\s+longer)\s+(?:working|work|loading|load|opening|open|showing|show|appearing|appear|connecting|connect|starting|start|running|run|available|visible)\b",
        r"\b(?:stop|pause|suspend|cancel)\b.{0,160}\b(?:instead|resume|continue|switch\s+to|focus\s+on)\b",
        # An explicit pause-and-prioritise instruction replaces the current task.
        r"\b(?:set|put)\s+(?:that|this|the|current|existing)\s+(?:project|task|work)\s+(?:on\s+pause|on\s+hold|aside)\b.{0,240}\b(?:first|before|then|instead|priorit)\w*\b",
        r"\b(?:complete|finish|fix|resolve|repair|prioritise|prioritize)\s+(?:the|your|this)\s+.{1,80}?\s+(?:project|task|work)\b.{0,100}\b(?:first|before|instead|next)\b",

    )
    return any(re.search(pattern, body) for pattern in new_task_patterns)


def owner_instruction_requests_persistent_work(message):
    """Recognise an owner commitment that must survive cycles and restarts."""
    text = re.sub(r"\bu\b", "you", str(message or "").casefold())
    patterns = (
        r"\buntil\s+i\s+(?:tell|say|ask)\s+(?:you\s+)?(?:to\s+)?(?:stop|pause|cancel|change|switch|otherwise)\b",
        r"\buntil\s+i\s+tell\s+you\s+otherwise\b",
        r"\buntil\s+i\s+tell\s+you\s+not\s+to\s+anymore\b",
        r"\bkeep\s+(?:working|building|developing|improving|maintaining)\b.{0,180}\b(?:until|unless)\b",
        r"\b(?:do\s+not|don't|never)\s+stop\s+working\b",
        r"\bcontinue\s+(?:working|developing|building)\b.{0,160}\buntil\b",
        r"\b(?:make|treat)\s+this\s+(?:a|the)\s+persistent\s+(?:task|goal|commitment)\b",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def owner_explicitly_stops_persistent_work(message):
    """Only clear a sticky commitment when the owner clearly asks to stop it."""
    text = re.sub(r"\bu\b", "you", str(message or "").casefold())
    patterns = (
        r"\b(?:stop|pause|cancel|abandon|drop)\s+(?:(?:working|doing|continuing)(?:\s+on)?\s+)?(?:this|that|the current|the (?:current )?(?:task|project)|your|it|the\s+.{1,80}\s+(?:task|project))\b",
        r"\b(?:you can|please|i want you to)\s+(?:stop|pause|cancel)\b",
        r"\bi\s+(?:do not|don't)\s+want you to\s+(?:keep\s+)?working on\s+(?:this|that|it|the current)\b",
        r"\bno longer\s+(?:work on|continue)\b",
        r"\bdo not\s+(?:continue|keep working on)\s+(?:this|that|it|the current)\b",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def owner_task_runtime_identity(owner_task_messages=None, active_goal=None, project_task_focus=None):
    """Use the active goal created from the owner brief as stable cross-cycle identity.

    Owner messages determine task content and can replace stale goals during task
    activation. Once persisted, the new goal ID must remain the runtime identity
    after the inbox message is acknowledged, so checkpoints and single-file
    staging survive later autonomous cycles.
    """
    if isinstance(active_goal, (list, tuple)) and active_goal:
        return "owner-goal:" + str(active_goal[0])
    if owner_task_messages:
        latest = owner_task_messages[-1]
        if isinstance(latest, (list, tuple)) and latest:
            return "owner-message:" + str(latest[0])
    if isinstance(project_task_focus, dict) and isinstance(project_task_focus.get("task"), dict):
        task_id = project_task_focus["task"].get("id")
        if task_id is not None:
            return (
                "project-task:"
                + str(project_task_focus.get("project_id"))
                + ":"
                + str(task_id)
            )
    return None


def queue_phone_notification(kind, title, body, dedupe_key):
    """Notifications are disabled; do not enqueue remote work or retry rows."""
    return None
