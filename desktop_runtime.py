"""Safe runtime telemetry for the Kxko desktop workspace.

Only operational summaries, tool/action names and provider/model metadata are
recorded. This module deliberately does not capture private chain-of-thought.
"""
from __future__ import annotations
import json, os, threading, uuid, datetime
from pathlib import Path

STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoControlDeck"
EVENT_FILE = STATE_DIR / "agent_runtime.jsonl"
STATE_FILE = STATE_DIR / "agent_runtime.json"
_LOCK = threading.Lock()
MAX_EVENTS = 300
MAX_EVENT_CHARS = 1800

def _safe(value, limit=MAX_EVENT_CHARS):
    text = str(value if value is not None else "")
    for marker in ("Bearer ", "sk-", "ghp_", "gho_", "github_pat_"):
        if marker in text:
            start = text.find(marker)
            end = start + len(marker)
            while end < len(text) and not text[end].isspace():
                end += 1
            text = text[:start] + "[REDACTED]" + text[end:]
    return text[:limit]

def publish_runtime_event(kind, payload=None):
    """Persist one compact, secret-safe event for the authenticated local UI."""
    payload = payload if isinstance(payload, dict) else {}
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    event = {"id": uuid.uuid4().hex, "time": now, "kind": _safe(kind, 32)}
    for key in ("summary", "provider", "model", "stage", "outcome", "action", "target", "detail", "x", "y", "button", "task_id", "call_id"):
        if key in payload and payload[key] is not None:
            event[key] = _safe(payload[key], 900 if key in ("summary", "detail") else 180)
    with _LOCK:
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            with EVENT_FILE.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            try:
                lines = EVENT_FILE.read_text(encoding="utf-8").splitlines()
                if len(lines) > MAX_EVENTS:
                    EVENT_FILE.write_text("\n".join(lines[-MAX_EVENTS:]) + "\n", encoding="utf-8")
            except OSError:
                pass
            try:
                state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                if not isinstance(state, dict): state = {}
            except (OSError, ValueError):
                state = {}
            state["updated_at"] = now
            if event["kind"] == "step" and event.get("outcome") == "started" and event.get("action") == "agent_task":
                state["task_id"] = event.get("task_id", "")
                state["plan"] = ""
                state["current_step"] = event.get("summary", "")
            elif event["kind"] == "model":
                state.update({key: event[key] for key in ("provider", "model", "stage", "outcome") if key in event})
                state["model_updated_at"] = now
            elif event["kind"] == "plan":
                state["plan"] = event.get("summary", "")
            elif event["kind"] == "step":
                state["current_step"] = event.get("summary", "")
                state["last_action"] = event.get("action", "")
                state["last_outcome"] = event.get("outcome", "")
            temporary = STATE_FILE.with_suffix(".tmp")
            temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, STATE_FILE)
        except OSError:
            return False
    return True
