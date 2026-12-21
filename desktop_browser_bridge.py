"""Bridge Kxko agent tools to the visible Electron browser.

Actions are submitted to the paired localhost control server and completed by
the desktop main process against the user's visible BrowserView.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

CONTROL_BASE = "http://127.0.0.1:8765"


def validate_browser_action(action: str, target: str = "") -> tuple[str, str]:
    kind = str(action or "").strip().lower()
    label = str(target or "").strip()
    if kind not in {"inspect", "click"}:
        raise ValueError("Visible browser action must be inspect or click.")
    if kind == "click" and not label:
        raise ValueError("Specify the visible button or link label to click.")
    if len(label) > 160 or any(ord(char) < 32 for char in label):
        raise ValueError("Browser target must be plain text up to 160 characters.")
    return kind, label


def _pairing_token() -> str:
    state = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoControlDeck"
    config = json.loads((state / "config.json").read_text(encoding="utf-8-sig"))
    token = str(config.get("pairing_token") or "")
    if len(token) < 32:
        raise RuntimeError("Kxko desktop pairing configuration is missing.")
    return token


def _request(path: str, token: str, method: str = "GET", payload: dict[str, Any] | None = None):
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        CONTROL_BASE + path,
        data=body,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=3.0) as response:
            result = json.loads(response.read(120_000).decode("utf-8", errors="replace"))
            return response.status, result if isinstance(result, dict) else {}
    except urllib.error.HTTPError as error:
        detail = error.read(1200).decode("utf-8", errors="replace")
        raise RuntimeError("Kxko browser bridge returned HTTP " + str(error.code) + ": " + detail[:300]) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        raise RuntimeError("Kxko desktop browser is unavailable: " + type(error).__name__ + ": " + str(error)[:180]) from None


def run_visible_browser_action(action: str, target: str = "", *, timeout_seconds: float = 35.0) -> dict[str, Any]:
    kind, label = validate_browser_action(action, target)
    token = _pairing_token()
    _status, queued = _request(
        "/api/chat/browser/action", token, "POST",
        {"action": kind, "target": label},
    )
    command_id = str(queued.get("command_id") or "")
    if not queued.get("queued") or not command_id:
        raise RuntimeError(str(queued.get("error") or "The browser action could not be queued."))

    deadline = time.monotonic() + max(5.0, min(float(timeout_seconds), 45.0))
    result_path = "/api/chat/browser/result/" + urllib.parse.quote(command_id, safe="")
    last_error = None
    while time.monotonic() < deadline:
        try:
            status, response = _request(result_path, token)
            if status == 200 and response.get("result") is not None:
                result = response["result"]
                if not isinstance(result, dict):
                    raise RuntimeError("The visible browser returned an invalid result.")
                return result
        except RuntimeError as error:
            last_error = error
        time.sleep(0.35)

    if last_error is not None:
        raise RuntimeError(str(last_error))
    raise TimeoutError("The visible browser did not complete the action within the time limit.")
