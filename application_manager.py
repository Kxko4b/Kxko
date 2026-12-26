"""Safe Windows application-instance reuse and owned-app cleanup.

Existing owner-opened applications may be reused, but are never registered as
Kxko-owned and are never closed automatically. Kxko-owned windows receive
WM_CLOSE only; the OS/application can still prompt to save unsaved work.
"""
import ctypes
import csv
import io
import json
import os
import subprocess
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT / "memory" / "owned_applications.json"
WM_CLOSE = 0x0010
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _compact(value):
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


def _windows():
    if os.name != "nt":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    found = []

    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title_buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title_buffer, length + 1)
        title = title_buffer.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        executable = ""
        if handle:
            try:
                size = wintypes.DWORD(1024)
                buffer = ctypes.create_unicode_buffer(size.value)
                if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                    executable = os.path.basename(buffer.value)
            finally:
                kernel32.CloseHandle(handle)
        found.append({
            "hwnd": int(hwnd),
            "process_id": int(pid.value),
            "window_title": title,
            "executable": executable,
        })
        return True

    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    callback_ref = callback_type(callback)
    user32.EnumWindows(callback_ref, 0)
    return found


def find_running_application(requested):
    key = _compact(requested)
    if not key:
        return None
    candidates = []
    for window in _windows():
        exe = os.path.splitext(window["executable"])[0]
        exe_key = _compact(exe)
        title_key = _compact(window["window_title"])
        if exe_key == key or title_key == key or key in title_key:
            candidates.append(window)
    if candidates:
        # Prefer an exact executable match, then the topmost matching window.
        candidates.sort(key=lambda item: 0 if _compact(os.path.splitext(item["executable"])[0]) == key else 1)
        return candidates[0]

    # Also detect a process that is still starting and has not created a
    # visible window yet. This is especially important for slow app startups:
    # never spawn another Blender while the first process is still alive.
    if os.name == "nt":
        try:
            output = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=True,
            ).stdout
            for row in csv.reader(io.StringIO(output)):
                if len(row) >= 2 and (_compact(os.path.splitext(row[0])[0]) == key or (len(key) >= 5 and _compact(os.path.splitext(row[0])[0]).startswith(key))):
                    try:
                        pid = int(row[1].replace(",", ""))
                    except ValueError:
                        continue
                    return {
                        "hwnd": None, "process_id": pid, "window_title": "",
                        "executable": row[0],
                    }
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def focus_application(process_id):
    if os.name != "nt":
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for window in _windows():
        if window["process_id"] == int(process_id):
            hwnd = wintypes.HWND(window["hwnd"])
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            return bool(user32.SetForegroundWindow(hwnd))
    return False


def _read_registry():
    try:
        data = json.loads(REGISTRY.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def register_owned_application(process_id, name):
    registry = _read_registry()
    registry[str(int(process_id))] = {"name": str(name)[:120]}
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY.write_text(json.dumps(registry, indent=2), encoding="utf-8")


def close_owned_applications(except_name=None):
    """Request graceful closure of Kxko-launched app windows; never force-kill."""
    if os.name != "nt":
        return {"requested": [], "skipped": [], "error": "Windows only"}
    registry = _read_registry()
    windows = _windows()
    requested, skipped = [], []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for pid_text, metadata in list(registry.items()):
        app_name = metadata.get("name", "") if isinstance(metadata, dict) else ""
        # Roblox Studio is the owner's live development workspace. Even if
        # Kxko originally launched that process, never close it as part of
        # switching between auxiliary applications or cleaning up owned apps.
        if _compact(app_name) in {"robloxstudio", "robloxstudiobeta"}:
            skipped.append({
                "process_id": pid_text,
                "name": app_name or "Roblox Studio",
                "reason": "Protected live Roblox Studio session",
            })
            continue
        if except_name and _compact(app_name) == _compact(except_name):
            continue
        try:
            pid = int(pid_text)
        except (TypeError, ValueError):
            skipped.append(pid_text)
            continue
        matching = [window for window in windows if window["process_id"] == pid]
        if not matching:
            # Keep ownership if the process is still starting or running headless;
            # never forget a live Kxko-launched process just because it has no window.
            try:
                check = subprocess.run(
                    ["tasklist", "/FI", "PID eq " + str(pid), "/FO", "CSV", "/NH"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=True,
                ).stdout
                if any(len(row) >= 2 and row[1].replace(",", "") == str(pid)
                       for row in csv.reader(io.StringIO(check))):
                    skipped.append({"process_id": pid, "name": app_name, "reason": "No visible window yet"})
                    continue
            except (OSError, subprocess.SubprocessError):
                skipped.append({"process_id": pid, "name": app_name, "reason": "Could not verify process state"})
                continue
            registry.pop(pid_text, None)
            continue
        sent = False
        for window in matching:
            if user32.PostMessageW(wintypes.HWND(window["hwnd"]), WM_CLOSE, 0, 0):
                sent = True
        (requested if sent else skipped).append({
            "process_id": pid,
            "name": metadata.get("name", "Application") if isinstance(metadata, dict) else "Application",
        })
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    return {"requested": requested, "skipped": skipped}
