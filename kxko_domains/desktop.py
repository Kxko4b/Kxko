"""Desktop application discovery and foreground-window inspection."""

from __future__ import annotations

import os
import ctypes
import re

from pathlib import Path



def discover_applications():
    folders = [
        Path(os.environ.get("APPDATA", "")) /
        "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("PROGRAMDATA", "")) /
        "Microsoft/Windows/Start Menu/Programs"
    ]

    applications = {}

    for folder in folders:
        if not folder.exists():
            continue

        for shortcut in folder.rglob("*.lnk"):
            name = shortcut.stem.strip()
            if name:
                applications[name.lower()] = {
                    "name": name,
                    "path": str(shortcut)
                }

    return applications


def resolve_application(applications, requested):
    """Resolve an installed app by exact name or an unambiguous versioned base name."""
    requested = str(requested or "").strip()
    if not requested:
        return None

    exact = applications.get(requested.casefold())
    if exact:
        return exact

    def compact(value):
        return re.sub(r"[^a-z0-9]", "", str(value).casefold())

    requested_key = compact(requested)
    if not requested_key:
        return None

    matches = []
    for app in applications.values():
        name = str(app.get("name", "")).strip()
        # A trailing version is metadata, not part of the product name:
        # "Blender 5.1" can satisfy a request for "Blender".
        base_name = re.sub(
            r"\s+v?\d+(?:[._-]\d+)*$",
            "",
            name,
            flags=re.IGNORECASE,
        ).strip()
        if compact(base_name) == requested_key:
            matches.append(app)
            continue

        # Also permit a request for a partial version, e.g. "Blender 5"
        # to resolve to "Blender 5.1", but never guess between variants.
        candidate_key = compact(name)
        if candidate_key.startswith(requested_key) and candidate_key[len(requested_key):].isdigit():
            matches.append(app)

    unique = {str(app.get("path", app.get("name", ""))).casefold(): app for app in matches}
    return next(iter(unique.values())) if len(unique) == 1 else None


def active_window():
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()

        if not hwnd:
            return "No active window detected."

        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)

        return buffer.value or "Untitled window"

    except Exception as error:
        return "Window observation unavailable: " + str(error)


def last_windows_input_tick():
    """Return Windows' last physical input tick, or None off Windows."""
    class LastInputInfo(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    try:
        info = LastInputInfo()
        info.cbSize = ctypes.sizeof(info)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return info.dwTime
    except (AttributeError, OSError):
        return None
    return None
