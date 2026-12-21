"""Sensitive-data redaction applied before text reaches memory or logs."""

from __future__ import annotations

import json
import re

MAX_MEMORY_CONTENT_CHARS = 20000

REDACTION_PATTERNS = (
    (re.compile(r"(?i)\b(?:bearer\s+)[A-Za-z0-9._~+/-]+=*"), "[REDACTED]"),
    (
        re.compile(r"(?i)\b(?:sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"),
        "[REDACTED_TOKEN]",
    ),
    (
        re.compile(
            r"(?i)([\"']?(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token)"
            r"[\"']?\s*[:=]\s*[\"']?)[^\s,;\"'}]+"
        ),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)([?&](?:password|passwd|secret|token|session[_-]?id|key|api[_-]?key|code|auth)=)[^&#\s]+"),
        r"\1[REDACTED]",
    ),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (
        re.compile(r"(?<![\w.])(?!\d{1,3}(?:\.\d{1,3}){3}(?!\d))\+?\d[\d(). -]{7,}\d(?![\w.])"),
        "[REDACTED_PHONE]",
    ),
    (re.compile(r"(?i)[A-Z]:\\Users\\[^\\\s]+"), r"[REDACTED_USER_PATH]"),
)


def redact_sensitive(content, max_chars: int = MAX_MEMORY_CONTENT_CHARS) -> str:
    """Redact secrets and personal data from arbitrary content and truncate it."""
    if isinstance(content, (dict, list, tuple)):
        text = json.dumps(content, ensure_ascii=False, default=str)
    elif isinstance(content, str):
        text = content
    else:
        text = str(content)
    for pattern, replacement in REDACTION_PATTERNS:
        text = pattern.sub(replacement, text)
    return text[:max_chars]
