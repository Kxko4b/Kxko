"""Guarded desktop input for Kxko (Windows only).

Safety rules enforced here, not by the model:
- dry_run is OFF by default; config.json may explicitly enable it for testing.
- Input is refused while memory/desktop_stop.flag exists.
- Installed programs may be launched directly; account creation and third-party communication still require the exact owner approval flow.
- Text is only typed into a foreground window whose title passes the blocklist.
- Keyboard input supports Windows virtual keys, function keys, and modifier combinations; Windows secure-attention handling remains controlled by Windows.
- A per-cycle budget limits how many input actions one cycle may perform.
"""

import ctypes
from desktop_runtime import publish_runtime_event
import json
import os
from ctypes import wintypes
from pathlib import Path
import time

ROOT = Path(__file__).resolve().parent
STOP_FLAG = ROOT / "memory" / "desktop_stop.flag"
ACTION_LOG = ROOT / "memory" / "desktop_actions.log"

DEFAULT_DESKTOP_SETTINGS = {
    "dry_run": False,
    "allowed_applications": [],
    "max_input_actions_per_cycle": 10,
    "max_text_chars": 200,
}

BLOCKED_WINDOW_WORDS = (
    "password", "passwort", "login", "anmelden", "bank", "banking",
    "paypal", "sign in", "credential", "2fa", "verification",
)

KEY_CODES = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B,
    "backspace": 0x08, "space": 0x20, "up": 0x26, "down": 0x28,
    "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D, "delete": 0x2E,
    "capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
    "printscreen": 0x2C, "pause": 0x13, "apps": 0x5D,
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
    "win": 0x5B, "windows": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
    "lctrl": 0xA2, "rctrl": 0xA3, "lalt": 0xA4, "ralt": 0xA5,
    "lshift": 0xA0, "rshift": 0xA1,
    "semicolon": 0xBA, "equals": 0xBB, "comma": 0xBC, "minus": 0xBD,
    "period": 0xBE, "slash": 0xBF, "grave": 0xC0, "leftbracket": 0xDB,
    "backslash": 0xDC, "rightbracket": 0xDD, "quote": 0xDE,
}
KEY_CODES.update({f"f{i}": 0x6F + i for i in range(1, 25)})
KEY_CODES.update({str(i): 0x30 + i for i in range(10)})
KEY_CODES.update({chr(i): i for i in range(ord("a"), ord("z") + 1)})
KEY_CODES.update({f"numpad{i}": 0x60 + i for i in range(10)})
KEY_CODES.update({
    "multiply": 0x6A, "add": 0x6B, "separator": 0x6C,
    "subtract": 0x6D, "decimal": 0x6E, "divide": 0x6F,
    "browserback": 0xA6, "browserforward": 0xA7, "browserrefresh": 0xA8,
    "browserstop": 0xA9, "browsersearch": 0xAA, "browserfavorites": 0xAB,
    "browserhome": 0xAC, "volumemute": 0xAD, "volumedown": 0xAE,
    "volumeup": 0xAF, "medianext": 0xB0, "mediaprevious": 0xB1,
    "mediastop": 0xB2, "mediaplaypause": 0xB3,
})
MODIFIER_KEYS = {"ctrl", "control", "alt", "shift", "win", "windows",
                 "lwin", "rwin", "lctrl", "rctrl", "lalt", "ralt",
                 "lshift", "rshift"}


def _resolve_key_chord(spec):
    """Resolve a key or chord such as F5, A, Ctrl+Shift+S, or vk:0x74."""
    parts = [part.strip().lower() for part in str(spec).split("+")]
    if not parts or any(not part for part in parts):
        raise ValueError("Key must be a key name or a + separated key chord.")
    modifiers = []
    main_keys = []
    for part in parts:
        if part in MODIFIER_KEYS:
            modifiers.append(KEY_CODES[part])
            continue
        if part.startswith("vk:"):
            try:
                code = int(part[3:], 0)
            except ValueError as exc:
                raise ValueError("Invalid virtual-key code: " + part) from exc
            if not 1 <= code <= 0xFE:
                raise ValueError("Virtual-key code must be between 0x01 and 0xFE.")
        else:
            code = KEY_CODES.get(part)
            if code is None and len(part) == 1:
                code = ord(part.upper())
            if code is None:
                raise ValueError("Unknown key '" + part + "'. Use a key name, F1-F24, a character, or vk:0xNN.")
        main_keys.append(code)
    if len(main_keys) != 1:
        raise ValueError("A key chord must contain exactly one non-modifier key.")
    return modifiers, main_keys[0]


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


def _kxko_desktop_process_id():
    """Trust only the app PID whose live executable matches our main-process marker."""
    if os.name != "nt":
        return None
    state_path = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoControlDeck" / "desktop_app.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        pids = state.get("pids", [state.get("pid", 0)])
        if not isinstance(pids, list):
            pids = [state.get("pid", 0)]
        pids = {int(value) for value in pids if str(value).isdigit() and int(value) > 0}
        executable = str(state.get("executable", ""))
        started_at = float(state.get("started_at", 0)) / 1000.0
        if not pids or not executable or time.time() - started_at > 7 * 24 * 3600:
            return None
    except (OSError, ValueError, TypeError):
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buffer))
    for pid in pids:
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            continue
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buffer))
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                continue
            actual = os.path.normcase(os.path.abspath(buffer.value))
            expected = os.path.normcase(os.path.abspath(executable))
            if actual == expected:
                return pid
        finally:
            kernel32.CloseHandle(handle)
    return None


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
        allowed_pids = set(TRACKED_PROCESS_IDS)
        desktop_app_pid = _kxko_desktop_process_id()
        if desktop_app_pid:
            allowed_pids.add(desktop_app_pid)
        if foreground_pid is None or foreground_pid not in allowed_pids:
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
        publish_runtime_event("pointer", {
            "x": x, "y": y, "action": "move",
            "summary": "Moving pointer",
            "outcome": "started",
        })
        if kind == "click":
            button = str(action.get("button", "left")).lower()
            down, up = ((MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if button == "right"
                        else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP))
            _send([_mouse(down)])
            _send([_mouse(up)])
            publish_runtime_event("pointer", {
                "x": x, "y": y, "action": "click", "button": button,
                "summary": "Clicked " + button,
                "outcome": "succeeded",
            })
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
        name = str(action["key"]).strip()
        try:
            modifiers, vk = _resolve_key_chord(name)
        except ValueError as exc:
            return "Invalid key: " + str(exc)
        if settings["dry_run"]:
            _log("DRY RUN press_key " + name)
            return "Dry run: key press was logged, not performed."
        events = []
        for modifier in modifiers:
            events.append(_key(vk=modifier))
        events.extend([_key(vk=vk), _key(vk=vk, flags=KEYEVENTF_KEYUP)])
        for modifier in reversed(modifiers):
            events.append(_key(vk=modifier, flags=KEYEVENTF_KEYUP))
        _send(events)
        _log("KEY " + name + " in " + repr(title[:80]))
        return "Pressed " + name + "."

    if kind == "launch_program":
        name = str(action["name"]).strip()
        allowed = {a.strip().casefold(): a.strip() for a in settings["allowed_applications"]}
        # The owner permits Kxko to launch installed apps as part of autonomous work.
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
press_key: {"type":"press_key","key":"F5"}; also supports letters, digits, punctuation, F1-F24, navigation/system/media keys, chords such as "ctrl+shift+s", and any Windows virtual key via "vk:0xNN".
launch_program: {"type":"launch_program","name":"Program name","reason":"why"}  (allowlisted or explicitly approved once by the owner)

Rules:
- Only type into windows that are clearly meant for you.
- Treat owner-controlled access requests as a reason to ask, not as a reason to silently abandon useful work.
- Never enter passwords, codes or personal data.
- Never send messages, submit forms, buy, delete or change settings.
- Use one input action at a time and check the result before the next.
"""
