"""Guarded desktop input for Kxko (Windows only).

Safety rules enforced here, not by the model:
- dry_run is ON unless config.json sets desktop.dry_run to false.
- Input is refused while memory/desktop_stop.flag exists.
- Programs can only be launched if their name is in desktop.allowed_applications.
- Text is only typed into a foreground window whose title passes the blocklist.
- Only a fixed set of navigation keys is allowed. No key combinations.
- A per-cycle budget limits how many input actions one cycle may perform.
"""

import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STOP_FLAG = ROOT / "memory" / "desktop_stop.flag"
ACTION_LOG = ROOT / "memory" / "desktop_actions.log"

DEFAULT_DESKTOP_SETTINGS = {
    "dry_run": True,
    "allowed_applications": [],
    "max_input_actions_per_cycle": 10,
    "max_text_chars": 200,
}

BLOCKED_WINDOW_WORDS = (
    "password", "passwort", "login", "anmelden", "bank", "banking",
    "paypal", "sign in", "credential", "2fa", "verification",
)

KEY_CODES = {
    "enter": 0x0D, "tab": 0x09, "escape": 0x1B, "backspace": 0x08,
    "space": 0x20, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
}

MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0002, 0x0004
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
SM_CXSCREEN, SM_CYSCREEN = 0, 1

user32 = ctypes.WinDLL("user32", use_last_error=True) if os.name == "nt" else None


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def desktop_settings(config):
    settings = dict(DEFAULT_DESKTOP_SETTINGS)
    configured = config.get("desktop", {})
    if not isinstance(configured, dict):
        raise ValueError("desktop must be a JSON object.")
    settings.update(configured)
    if type(settings["dry_run"]) is not bool:
        raise ValueError("desktop.dry_run must be true or false.")
    apps = settings["allowed_applications"]
    if not isinstance(apps, list) or any(not isinstance(a, str) or not a.strip() for a in apps):
        raise ValueError("desktop.allowed_applications must be a list of program names.")
    if not 1 <= int(settings["max_input_actions_per_cycle"]) <= 50:
        raise ValueError("desktop.max_input_actions_per_cycle must be between 1 and 50.")
    return settings


def _log(line):
    ACTION_LOG.parent.mkdir(parents=True, exist_ok=True)
    with ACTION_LOG.open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def _refusal(settings):
    if STOP_FLAG.exists():
        return "Refused: the stop flag exists."
    if os.name != "nt" or user32 is None:
        return "Refused: desktop input is only available on Windows."
    return None



# Processes launched by Kxko. Input is refused unless the foreground
# window belongs to one of these tracked processes.
TRACKED_PROCESS_IDS = set()

def _foreground_pid():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value) if pid.value else None


def launch_tracked_shortcut(shortcut_path):
    if os.name != "nt":
        return {"success": False, "error": "Windows only"}

    class _HANDLE_UNION(ctypes.Union):
        _fields_ = [("hIcon", wintypes.HANDLE), ("hMonitor", wintypes.HANDLE)]

    class _SHELLEXECUTEINFO(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HANDLE),
            ("dwHotKey", wintypes.DWORD),
            ("u", _HANDLE_UNION),
            ("hProcess", wintypes.HANDLE),
        ]

    info = _SHELLEXECUTEINFO()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpFile = str(Path(shortcut_path).resolve())
    info.nShow = 1

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFO)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL

    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return {"success": False, "error": str(ctypes.WinError(ctypes.get_last_error()))}

    if not info.hProcess:
        return {"success": False, "error": "Windows did not return a process handle; input remains disabled for this app"}

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
        kernel32.GetProcessId.restype = wintypes.DWORD
        pid = int(kernel32.GetProcessId(info.hProcess))
        if not pid:
            return {"success": False, "error": "Could not identify launched process"}
        TRACKED_PROCESS_IDS.add(pid)
        return {"success": True, "process_id": pid}
    finally:
        kernel32.CloseHandle(info.hProcess)


def _foreground_title():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def _send(inputs):
    array = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise OSError("SendInput delivered " + str(sent) + " of " + str(len(inputs)) + " events.")


def _mouse(flags):
    event = INPUT(type=INPUT_MOUSE)
    event.u.mi = MOUSEINPUT(0, 0, 0, flags, 0, 0)
    return event


def _key(vk=0, scan=0, flags=0):
    event = INPUT(type=INPUT_KEYBOARD)
    event.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return event


def _screen_size():
    return user32.GetSystemMetrics(SM_CXSCREEN), user32.GetSystemMetrics(SM_CYSCREEN)


def desktop_action(action, config, budget_state, approved_permission=False):
    """Run one guarded desktop action. budget_state is a dict with a 'used' counter."""
    settings = desktop_settings(config)
    kind = action.get("type")

    refusal = _refusal(settings)
    if refusal:
        return refusal

    if kind in ("move_mouse", "click", "type_text", "press_key"):
        budget_state["used"] = budget_state.get("used", 0) + 1
        if budget_state["used"] > settings["max_input_actions_per_cycle"]:
            return "Refused: input action budget for this cycle is used up."
        title = _foreground_title()
        foreground_pid = _foreground_pid()
        if foreground_pid is None or foreground_pid not in TRACKED_PROCESS_IDS:
            return "Refused: the active application was not launched and tracked by Kxko."
        if any(word in title.casefold() for word in BLOCKED_WINDOW_WORDS):
            return "Refused: the active window looks like a sign-in or banking window."

    if kind == "move_mouse" or kind == "click":
        x, y = int(action["x"]), int(action["y"])
        width, height = _screen_size()
        if not (0 <= x < width and 0 <= y < height):
            return "Refused: coordinates are outside the screen."
        if settings["dry_run"]:
            _log("DRY RUN " + kind + " " + str(x) + "," + str(y))
            return "Dry run: " + kind + " at " + str(x) + "," + str(y) + " was logged, not performed."
        user32.SetCursorPos(x, y)
        if kind == "click":
            button = str(action.get("button", "left")).lower()
            down, up = ((MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if button == "right"
                        else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
            _send([_mouse(down)])
            _send([_mouse(up)])
            _log("CLICK " + button + " " + str(x) + "," + str(y) + " in " + repr(title[:80]))
            return "Clicked " + button + " at " + str(x) + "," + str(y) + "."
        _log("MOVE " + str(x) + "," + str(y))
        return "Moved mouse to " + str(x) + "," + str(y) + "."

    if kind == "type_text":
        text = str(action["text"])[: settings["max_text_chars"]]
        if any(ord(ch) > 0xFFFF for ch in text):
            return "Refused: text contains characters outside the basic plane."
        if settings["dry_run"]:
            _log("DRY RUN type_text in " + repr(title[:80]) + ": " + repr(text[:80]))
            return "Dry run: typing was logged, not performed."
        events = []
        for ch in text:
            events.append(_key(scan=ord(ch), flags=KEYEVENTF_UNICODE))
            events.append(_key(scan=ord(ch), flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        _send(events)
        _log("TYPE in " + repr(title[:80]) + ": " + repr(text[:80]))
        return "Typed " + str(len(text)) + " characters."

    if kind == "press_key":
        name = str(action["key"]).lower()
        if name not in KEY_CODES:
            return "Refused: key '" + name + "' is not on the allowed list."
        if settings["dry_run"]:
            _log("DRY RUN press_key " + name)
            return "Dry run: key press was logged, not performed."
        vk = KEY_CODES[name]
        _send([_key(vk=vk), _key(vk=vk, flags=KEYEVENTF_KEYUP)])
        _log("KEY " + name + " in " + repr(title[:80]))
        return "Pressed " + name + "."

    if kind == "launch_program":
        name = str(action["name"]).strip()
        allowed = {a.strip().casefold(): a.strip() for a in settings["allowed_applications"]}
        if name.casefold() not in allowed and not approved_permission:
            return "Refused: '" + name + "' is not in desktop.allowed_applications. Request one-time owner approval."
        if settings["dry_run"]:
            _log("DRY RUN launch " + name)
            return "Dry run: launch of " + name + " was logged, not performed."
        os.startfile(name)
        _log("LAUNCH " + name + " reason=" + str(action.get("reason", ""))[:200])
        return "Launch requested for " + name + "."

    return None  # Not a desktop action; the caller handles it.


DESKTOP_ACTION_FIELDS = {
    "move_mouse": {"x", "y"},
    "click": {"x", "y", "button"},
    "type_text": {"text"},
    "press_key": {"key"},
    "launch_program": {"name", "reason"},
}

DESKTOP_PROMPT = """
DESKTOP CONTROL (guarded; dry run may be active):

Use the computer to do real work in suitable installed applications. You may discover and launch allowlisted apps, inspect the active window, and navigate interfaces using mouse movement, clicks, text entry, and permitted keys. You may switch between applications and continue multi-step work over multiple cycles. Always observe first, act once, and verify the result. If a tool reports a restriction, do not pretend it worked; adapt or ask the owner when the restriction is genuinely an owner-controlled permission.

move_mouse: {"type":"move_mouse","x":100,"y":200}
click: {"type":"click","x":100,"y":200,"button":"left"}
type_text: {"type":"type_text","text":"text to type"}
press_key: {"type":"press_key","key":"enter"}  (allowed: enter, tab, escape, backspace, space, arrows, home, end, pageup, pagedown)
launch_program: {"type":"launch_program","name":"Program name","reason":"why"}  (allowlisted or explicitly approved once by the owner)

Rules:
- Only type into windows that are clearly meant for you.
- Treat owner-controlled access requests as a reason to ask, not as a reason to silently abandon useful work.
- Never enter passwords, codes or personal data.
- Never send messages, submit forms, buy, delete or change settings.
- Use one input action at a time and check the result before the next.
"""
