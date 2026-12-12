"""Write concise, secret-safe local events for the phone Control Deck."""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import re
import threading
import uuid

_STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoSync"
_ACTIVITY_FILE = _STATE_DIR / "activity_events.jsonl"
_LOCK = threading.Lock()
_SECRET_PATTERNS = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:api[_-]?key|secret|password|access[_-]?token)\s*[:=]\s*)[^\s,;]+"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:gsk_|sk-)[A-Za-z0-9_-]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
)

_TOOL_LABELS = {
    "run_shell": "Ran a shell command",
    "write_file": "Wrote a file",
    "read_file": "Read a file",
    "edit_file": "Edited a file",
    "browser_search": "Searched the web",
    "browser_open": "Opened a webpage",
    "observe_desktop": "Inspected the desktop",
    "roblox_studio": "Used Roblox Studio",
    "invoke_capability": "Used a capability",
    "discover_capabilities": "Discovered capabilities",
    "diary": "Updated the diary",
    "share_desktop_screenshot": "Captured a screenshot",
}

def _redact(value: str) -> str:
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    return value

def _bounded_redacted(value, limit: int) -> str:
    text = _redact(str(value or ""))
    return text if len(text) <= limit else text[:limit] + "\\n[truncated]"


def _shell_details(args: dict, result) -> dict:
    """Return bounded, redacted details for an expandable run_shell activity."""
    payload = result if isinstance(result, dict) else {}
    nested = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    combined = {**nested, **payload}
    exit_code = next(
        (combined[key] for key in ("exit_code", "returncode", "return_code", "code")
         if isinstance(combined.get(key), int) and not isinstance(combined.get(key), bool)),
        None,
    )
    stdout = combined.get("stdout", combined.get("output", ""))
    stderr = combined.get("stderr", combined.get("error", ""))
    return {
        "command": _bounded_redacted(args.get("command"), 12000),
        "shell": _bounded_redacted(args.get("shell") or "default", 80),
        "cwd": _bounded_redacted(args.get("cwd"), 1200),
        "exit_code": exit_code,
        "stdout": _bounded_redacted(stdout, 12000),
        "stderr": _bounded_redacted(stderr, 12000),
    }


def record_tool_activity(name: str, arguments, result, *, failed: bool) -> None:
    """Append a compact tool outcome; retain redacted run_shell details only."""
    args = arguments if isinstance(arguments, dict) else {}
    label = _TOOL_LABELS.get(str(name), str(name).replace("_", " ").strip().capitalize())
    operation = str(args.get("operation") or "").strip()
    if name == "invoke_capability":
        capability = str(args.get("name") or args.get("capability") or "").strip()
        if capability:
            label = "Used " + capability.replace("_", " ")
    elif operation:
        label += " · " + operation.replace("_", " ")
    state = "failed" if failed else "completed"
    summary = label + " — " + state.capitalize()
    if failed and isinstance(result, dict):
        error_type = str(result.get("error_type") or result.get("status") or "").strip()
        if error_type:
            summary += " (" + _redact(error_type)[:80] + ")"
    item = {
        "id": str(uuid.uuid4()),
        "time": datetime.datetime.now().astimezone().isoformat(),
        "state": "tool",
        "outcome": state,
        "summary": _redact(summary)[:240],
    }
    if name == "run_shell":
        item["details"] = _shell_details(args, result)
    try:
        _STATE_DIR.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with _ACTIVITY_FILE.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(item, ensure_ascii=False) + "\n")
            # Bound the journal so it cannot grow indefinitely.
            if _ACTIVITY_FILE.stat().st_size > 512_000:
                lines = _ACTIVITY_FILE.read_text(encoding="utf-8").splitlines()[-1000:]
                temporary = _ACTIVITY_FILE.with_suffix(".tmp")
                temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
                os.replace(temporary, _ACTIVITY_FILE)
    except OSError:
        return
