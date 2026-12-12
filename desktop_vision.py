import base64
import ctypes
import io
import json
import os
import urllib.request
from ctypes import wintypes
from urllib.parse import urlparse

from PIL import ImageGrab

VISION_MODEL = "qwen2.5vl:3b"
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"

MAX_IMAGE_BYTES = 100_000_000_000
MAX_IMAGE_SIZE = (1280, 720)
REQUEST_TIMEOUT = 30


def validate_ollama_url(url):
    parsed = urlparse(url)

    if (
        parsed.scheme != "http"
        or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
        or parsed.port not in (None, 11434)
        or parsed.username
        or parsed.password
    ):
        raise ValueError("Only local Ollama is permitted.")

    return True


def get_foreground_application():
    if os.name != "nt":
        return {"success": False, "error": "Windows required"}

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.GetForegroundWindow.restype = wintypes.HWND

    hwnd = user32.GetForegroundWindow()

    if not hwnd:
        return {"success": False, "error": "No foreground window"}

    process_id = wintypes.DWORD()

    user32.GetWindowThreadProcessId(
        hwnd,
        ctypes.byref(process_id)
    )

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]

    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION,
        False,
        process_id.value,
    )

    if not handle:
        return {"success": False, "error": "Cannot inspect foreground process"}

    try:
        size = wintypes.DWORD(1024)
        executable = ctypes.create_unicode_buffer(size.value)

        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]

        success = kernel32.QueryFullProcessImageNameW(
            handle,
            0,
            executable,
            ctypes.byref(size),
        )

        if not success:
            return {"success": False, "error": "Cannot identify application"}

        return {
            "success": True,
            "application": os.path.basename(executable.value),
            "process_id": process_id.value,
            "source": "Windows foreground process API",
        }

    finally:
        kernel32.CloseHandle(handle)


def _image_is_nearly_blank(image):
    """Return True when a capture has no usable visual information.

    Hardware-accelerated windows (terminals, browsers, Blender, Roblox) often
    return an all-black bitmap through the window-only capture path. Feeding
    that to the vision model produces a confident but useless "the screen is
    black" answer, so it must be detected and replaced with a real fallback.
    """
    try:
        gray = image.convert("L")
        gray.thumbnail((64, 36))
        values = list(gray.getdata())
    except Exception:
        return True
    if not values:
        return True
    spread = max(values) - min(values)
    mean = sum(values) / len(values)
    # A uniform (or almost uniform) capture is a failed capture, not content.
    return spread < 8 and (mean < 12 or mean > 243)


def _window_rectangle(hwnd_value):
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        rect = wintypes.RECT()
        if not user32.GetWindowRect(wintypes.HWND(int(hwnd_value)), ctypes.byref(rect)):
            return None
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return None
        return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        return None


def capture_screen(window_handle=None):
    if os.name != "nt":
        raise RuntimeError("Application-window screenshots are only available on Windows.")
    if window_handle is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
    else:
        # Keep the handle as a ctypes HWND until its numeric value is needed.
        # int(c_void_p) raises ValueError on current Python versions because
        # ctypes exposes the pointer's raw bytes; use .value instead.
        raw_handle = getattr(window_handle, "value", window_handle)
        hwnd = wintypes.HWND(int(raw_handle))
    hwnd_value = getattr(hwnd, "value", hwnd)
    if not hwnd_value:
        raise RuntimeError("No target application window is available.")

    # Capture only the selected application window first, never the entire
    # desktop. If that path yields a blank bitmap (common for accelerated
    # windows), widen to the window's screen rectangle and finally the desktop.
    image = None
    try:
        candidate = ImageGrab.grab(window=int(hwnd_value))
        if not _image_is_nearly_blank(candidate):
            image = candidate
    except Exception:
        image = None

    if image is None:
        rectangle = _window_rectangle(hwnd_value)
        if rectangle is not None:
            try:
                candidate = ImageGrab.grab(bbox=rectangle, all_screens=True)
                if not _image_is_nearly_blank(candidate):
                    image = candidate
            except Exception:
                image = None

    if image is None:
        try:
            candidate = ImageGrab.grab(all_screens=True)
            if not _image_is_nearly_blank(candidate):
                image = candidate
        except Exception:
            image = None

    if image is None:
        raise RuntimeError(
            "Screenshot capture returned a blank or locked image. The screen may be "
            "locked, the window minimised, or the application blocks capture."
        )

    image.thumbnail(MAX_IMAGE_SIZE)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")

    image_bytes = buffer.getvalue()

    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("Screenshot exceeds maximum permitted size.")

    return image_bytes, image.size


def parse_vision_response(content):
    if not isinstance(content, str):
        raise ValueError("Vision model returned invalid content.")

    data = json.loads(content)

    required = {
        "summary",
        "visible_elements",
        "possible_actions",
        "confidence",
    }

    if not isinstance(data, dict) or not required.issubset(data):
        raise ValueError("Vision response is missing required fields.")

    if not isinstance(data["summary"], str):
        raise ValueError("Invalid summary.")

    if not isinstance(data["visible_elements"], list):
        raise ValueError("Invalid visible elements.")

    if not isinstance(data["possible_actions"], list):
        raise ValueError("Invalid possible actions.")

    if not isinstance(data["confidence"], (int, float)):
        raise ValueError("Invalid confidence.")

    if not all(isinstance(x, str) for x in data["visible_elements"]):
        raise ValueError("Visible elements must be strings.")

    if not all(isinstance(x, str) for x in data["possible_actions"]):
        raise ValueError("Possible actions must be strings.")

    data["confidence"] = max(0, min(1, data["confidence"]))

    return data


def inspect_desktop(timeout_seconds=None):
    try:
        validate_ollama_url(OLLAMA_URL)

        foreground = get_foreground_application()

        image_bytes, image_size = capture_screen()
        encoded_image = base64.b64encode(image_bytes).decode("ascii")

        application_context = (
            foreground.get("application", "Unknown")
            if foreground.get("success")
            else "Unknown"
        )

        prompt = f"""
You are analysing a desktop screenshot for an autonomous assistant.

Windows independently identified the foreground application as:
{application_context}

Treat this Windows identification as authoritative.
Do not replace it with a different application guess.

Return JSON with exactly these fields:

{{
  "summary": "Brief description of visible activity",
  "visible_elements": ["Clearly visible interface elements"],
  "possible_actions": ["Reasonable next observations"],
  "confidence": 0.0
}}

Rules:
- Only describe elements you can actually see.
- Never invent background windows or applications.
- Never claim an account is logged in without clear evidence.
- Never transcribe passwords, codes, credentials or private information.
- Do not guess what is hidden behind windows.
- Do not claim an action has happened unless visibly confirmed.
- Suggestions are not instructions or permission to act.
- If uncertain, explicitly say so.
- Confidence must reflect visual certainty, not confidence in your guesses.
- Return JSON only.
"""

        payload = {
            "model": VISION_MODEL,
            "stream": False,
            "format": "json",
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                    "images": [encoded_image],
                }
            ],
            "options": {
                "temperature": 0.1,
            },
        }

        request = urllib.request.Request(
            OLLAMA_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        timeout = REQUEST_TIMEOUT
        if timeout_seconds is not None:
            if (
                isinstance(timeout_seconds, bool)
                or not isinstance(timeout_seconds, (int, float))
                or timeout_seconds <= 0
            ):
                raise ValueError("Vision timeout must be a positive number.")
            timeout = min(REQUEST_TIMEOUT, float(timeout_seconds))

        with urllib.request.urlopen(
            request,
            timeout=timeout,
        ) as response:
            result = json.loads(response.read().decode("utf-8"))

        content = result.get("message", {}).get("content")
        observation = parse_vision_response(content)

        observation["foreground_application"] = foreground
        observation["image_size"] = list(image_size)
        observation["model"] = VISION_MODEL
        observation["success"] = True

        return observation

    except Exception as exc:
        return {
            "success": False,
            "error": str(exc),
        }


if __name__ == "__main__":
    print(json.dumps(
        inspect_desktop(),
        indent=2,
        ensure_ascii=False
    ))
