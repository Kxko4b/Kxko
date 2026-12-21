"""Parsing and intent routing for desktop chat messages.

The desktop UI attaches request preferences as metadata around the user's
actual message. Keep that metadata separate from the owner's words so neither
the answer model nor the autonomous planner mistakes settings for the task.
"""
from __future__ import annotations

import re

_OWNER_MARKER = "\n[OWNER MESSAGE]\n"
_SETTINGS_END = "These settings apply to this request only."


def split_desktop_request_body(body: object) -> tuple[str, str]:
    """Return (actual owner text, request metadata), supporting old inbox rows."""
    raw = str(body or "").strip()
    if not raw.startswith("[Desktop request settings]"):
        return raw, ""

    if _OWNER_MARKER in raw:
        metadata, owner_text = raw.split(_OWNER_MARKER, 1)
        return owner_text.strip(), metadata.strip()

    # Backwards compatibility for desktop messages queued before the owner
    # marker was added. The former format ended its preference header with a
    # fixed sentence, followed optionally by attached-image paths.
    end = raw.find(_SETTINGS_END)
    if end < 0:
        return raw, ""
    header_end = end + len(_SETTINGS_END)
    metadata = raw[:header_end].strip()
    remainder = raw[header_end:].lstrip()
    if remainder.startswith("[Attached images"):
        image_end = remainder.find("\n\n")
        if image_end >= 0:
            metadata += "\n" + remainder[:image_end].strip()
            remainder = remainder[image_end + 2:]
        else:
            return "", metadata + "\n" + remainder
    return remainder.strip(), metadata


_ACTION_VERBS = re.compile(
    r"\b(?:build|create|develop|implement|write|code|fix|repair|debug|test|run|"
    r"change|update|modify|improve|make|generate|design|model|sculpt|mesh|"
    r"texture|rig|animate|render|retopologize|retopology|uv\s+unwrap|"
    r"install|configure|deploy|open|browse|click|inspect|verify|research|"
    r"investigate|search|find|look\s+up|check|confirm|read|edit|add|remove|"
    r"delete|set\s+up|look\s+into|work\s+on|continue|resume|launch|start|"
    r"begin|compare\s+sources)\b",
    re.IGNORECASE,
)
_FAILURE_REPORT = re.compile(
    r"\b(?:doesn't|doesnt|does\s+not|don't|dont|do\s+not|isn't|isnt|is\s+not|"
    r"wasn't|wasnt|was\s+not|won't|wont|will\s+not|can't|cant|cannot|"
    r"fails?|failed|broken|stuck|crashes?|crashed|keeps\s+)\b"
    r".{0,100}\b(?:work|working|open|opening|show|showing|display|displaying|"
    r"appear|appearing|load|loading|scroll|scrolling|answer|answering|respond|"
    r"responding|connect|connecting|run|running|click|clicking|save|saving)\b",
    re.IGNORECASE,
)
_DESIRED_BEHAVIOUR = re.compile(
    r"\b(?:should|needs?\s+to|need\s+you\s+to|i\s+want\s+(?:you\s+to|it\s+to))\b"
    r".{0,100}\b(?:show|shown|showing|display|displayed|displaying|appear|appeared|appearing|visible|dock|docked|scroll|scrolling|answer|answering|respond|responding|work|working|test|"
    r"click|inspect|open|run|build|create|fix|change|update)\b",
    re.IGNORECASE,
)
_INFORMATIONAL_OPENING = re.compile(
    r"^\s*(?:(?:can|could|would)\s+you\s+(?:please\s+)?(?:explain|describe|"
    r"tell\s+me\s+how)|show\s+me\s+how|teach\s+me\s+how|"
    r"i\s+want\s+to\s+learn\s+(?:how\s+)?to|what\s+is|what\s+are|"
    r"why\s+(?:is|are|does|do)|how\s+do\s+i|how\s+does|how\s+can\s+i|"
    r"explain|describe|tell\s+me\s+about|"
    r"compare\s+(?:the\s+)?(?:difference|meaning))\b",
    re.IGNORECASE,
)


def desktop_message_requests_execution(body: object) -> bool:
    """Distinguish a request to do/fix/test work from a normal chat question."""
    owner_text, _metadata = split_desktop_request_body(body)
    text = owner_text.strip()
    if not text:
        return False
    if _INFORMATIONAL_OPENING.search(text):
        # "How do I model a train?" asks for instructions, not for Kxko to take
        # over the task. "Can you model a train?" is a direct creation request.
        return False
    return bool(
        _ACTION_VERBS.search(text)
        or _FAILURE_REPORT.search(text)
        or _DESIRED_BEHAVIOUR.search(text)
    )
