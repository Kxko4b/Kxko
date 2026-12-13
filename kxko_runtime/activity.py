"""Write bounded, secret-safe tool-use events for the phone Control Deck."""
from __future__ import annotations
import datetime, json, os, re, threading, uuid
from pathlib import Path
from collections.abc import Mapping

_STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoSync"
_ACTIVITY_FILE = _STATE_DIR / "activity_events.jsonl"
_LOCK = threading.Lock()
_SECRET_PATTERNS = (
    (re.compile(r"(?i)(authorization\\s*[:=]\\s*bearer\\s+)[^\\s,;]+"), r"\\1[REDACTED]"),
    (re.compile(r"(?i)((?:api[_-]?key|secret|password|access[_-]?token|refresh[_-]?token)\\s*[:=]\\s*)[^\\s,;]+"), r"\\1[REDACTED]"),
    (re.compile(r"\\b(?:gsk_|sk-)[A-Za-z0-9_-]{12,}\\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\\beyJ[A-Za-z0-9_-]{20,}\\.[A-Za-z0-9_-]{10,}\\.[A-Za-z0-9_-]{10,}\\b"), "[REDACTED_JWT]"),
)
_SECRET_KEYS = re.compile(r"(?i)(api.?key|secret|password|token|credential|authorization)")
_PHONE_REPLY_TOOLS = {"phone_reply", "send_phone_reply", "reply_to_phone", "send_phone_message"}
_TOOL_LABELS = {"run_shell":"Ran a shell command","write_file":"Wrote a file","read_file":"Read a file","edit_file":"Edited a file","browser_search":"Searched the web","browser_open":"Opened a webpage","observe_desktop":"Inspected the desktop","roblox_studio":"Used Roblox Studio","invoke_capability":"Used a capability","discover_capabilities":"Discovered capabilities","diary":"Updated the diary","share_desktop_screenshot":"Captured a screenshot"}

def _redact_text(value: str) -> str:
    for pattern, replacement in _SECRET_PATTERNS: value = pattern.sub(replacement, value)
    return value

def _safe_value(value, depth=0):
    if depth > 6: return "[maximum nesting omitted]"
    if isinstance(value, Mapping):
        return {str(k)[:120]: ("[REDACTED]" if _SECRET_KEYS.search(str(k)) else _safe_value(v, depth+1)) for k,v in list(value.items())[:80]}
    if isinstance(value, (list, tuple)): return [_safe_value(v, depth+1) for v in list(value)[:100]]
    if isinstance(value, str): return _redact_text(value[:16000])
    if value is None or isinstance(value, (bool,int,float)): return value
    return _redact_text(str(value)[:4000])

def record_tool_activity(name: str, arguments, result, *, failed: bool) -> None:
    """Append a detailed tool event; phone reply tools are intentionally excluded."""
    tool_name = str(name or "unknown_tool")
    normalized = tool_name.casefold().replace("-", "_").replace(".", "_")
    if normalized in _PHONE_REPLY_TOOLS or ("phone" in normalized and "reply" in normalized): return
    args = _safe_value(arguments if isinstance(arguments, Mapping) else {})
    safe_result = _safe_value(result)
    label = _TOOL_LABELS.get(tool_name, tool_name.replace("_"," ").strip().capitalize())
    operation = str(args.get("operation") or "").strip() if isinstance(args,dict) else ""
    if tool_name == "invoke_capability" and isinstance(args,dict):
        capability = str(args.get("name") or args.get("capability") or "").strip()
        if capability: label = "Used " + capability.replace("_"," ")
    elif operation: label += " · " + operation.replace("_"," ")
    state = "failed" if failed else "completed"
    summary = label + " — " + state.capitalize()
    if isinstance(safe_result,dict) and safe_result.get("exit_code") is not None: summary += " · exit " + str(safe_result["exit_code"])
    item = {"id":str(uuid.uuid4()),"time":datetime.datetime.now().astimezone().isoformat(),"state":"tool","outcome":state,"tool_name":tool_name,"summary":_redact_text(summary)[:240],"details":{"arguments":args,"result":safe_result}}
    try:
        _STATE_DIR.mkdir(parents=True,exist_ok=True)
        with _LOCK:
            with _ACTIVITY_FILE.open("a",encoding="utf-8") as stream: stream.write(json.dumps(item,ensure_ascii=False)+"\\n")
            if _ACTIVITY_FILE.stat().st_size > 1_000_000:
                lines=_ACTIVITY_FILE.read_text(encoding="utf-8").splitlines()[-1000:]
                temporary=_ACTIVITY_FILE.with_suffix(".tmp")
                temporary.write_text("\\n".join(lines)+"\\n",encoding="utf-8")
                os.replace(temporary,_ACTIVITY_FILE)
    except OSError: return
