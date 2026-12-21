"""Sensitive-data redaction applied before text reaches memory or logs."""

from __future__ import annotations

import json
import re

MAX_MEMORY_CONTENT_CHARS = 20000

PHONE_REDACTION_PATTERN = re.compile(
    r"(?<![\w.-])(?!\d{1,3}(?:\.\d{1,3}){3}(?!\d))\+?\d[\d(). -]{7,}\d(?![\w.-])"
)
REDACTION_PATTERNS = (
    (re.compile(r"(?i)\b(?:bearer\s+)[A-Za-z0-9._~+/-]+=*"), "[REDACTED]"),
    (
        re.compile(r"(?i)\b(?:sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"),
        "[REDACTED_TOKEN]",
    ),
    (
        re.compile(
            r"(?i)([\"']?(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token)"
            r"[\"']?\s*[:=]\s*(?:\\[\"']|[\"'])?)"
            r"((?:\\[\"']|[^\s,;\"'}])+?)"
            r"(?=(?:\\[\"']|[\"'])?(?:[\s,;}]|$))"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)([?&](?:password|passwd|secret|token|session[_-]?id|key|api[_-]?key|code|auth)=)[^&#\s\"']+"),
        r"\1[REDACTED]",
    ),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (PHONE_REDACTION_PATTERN, "[REDACTED_PHONE]"),
    (re.compile(r"(?i)[A-Z]:\\Users\\[^\\\s]+"), r"[REDACTED_USER_PATH]"),
)

# Structured identifiers (message IDs, conversation IDs, tool-call IDs) must stay
# byte-for-byte intact: the agent and owner-reply gate compare them verbatim.
_UUID_PATTERN = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


def _redact_phone_numbers(text: str) -> str:
    """Redact phone numbers without corrupting UUIDs embedded in the text."""
    protected: dict[str, str] = {}

    def keep(match: re.Match) -> str:
        token = "__KXKO_UUID_" + str(len(protected)) + "__"
        protected[token] = match.group(0)
        return token

    text = _UUID_PATTERN.sub(keep, text)
    text = PHONE_REDACTION_PATTERN.sub("[REDACTED_PHONE]", text)
    for token, original in protected.items():
        text = text.replace(token, original)
    return text


def redact_phone_numbers(text: str) -> str:
    return _redact_phone_numbers(str(text))


def apply_redaction_patterns(text: str) -> str:
    for pattern, replacement in REDACTION_PATTERNS:
        if replacement == "[REDACTED_PHONE]":
            text = _redact_phone_numbers(text)
        else:
            text = pattern.sub(replacement, text)
    return text


def redact_sensitive(content, max_chars: int = MAX_MEMORY_CONTENT_CHARS) -> str:
    """Redact secrets and personal data from arbitrary content and truncate it."""
    if isinstance(content, (dict, list, tuple)):
        text = json.dumps(content, ensure_ascii=False, default=str)
    elif isinstance(content, str):
        text = content
    else:
        text = str(content)
    text = apply_redaction_patterns(text)
    return text[:max_chars]
