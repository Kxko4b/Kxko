"""Local desktop integrations for Kxko.

OAuth/API credentials are encrypted with Windows DPAPI and never returned to
the renderer or written to the repository. This module intentionally exposes
read-only account/project discovery first; mutating integrations can be added
behind separate, explicit capability scopes.
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path
from typing import Any

STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoControlDeck"
STORE_PATH = STATE_DIR / "integrations.secure.json"
PROVIDERS = {"github", "supabase"}


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data: bytes):
    buffer = ctypes.create_string_buffer(data)
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _protect(data: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Encrypted integration storage is currently supported on Windows only.")
    source, keepalive = _blob(data)
    target = _DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    if not crypt32.CryptProtectData(ctypes.byref(source), "Kxko integration secret",
                                    None, None, None, 0x1, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def _unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Encrypted integration storage is currently supported on Windows only.")
    source, keepalive = _blob(data)
    target = _DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR),
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    if not crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None,
                                      None, 0x1, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def _read_store() -> dict[str, Any]:
    try:
        value = json.loads(STORE_PATH.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_store(value: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    temporary = STORE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(temporary, STORE_PATH)


def _secret(provider: str) -> str | None:
    item = _read_store().get(provider)
    if not isinstance(item, dict) or not item.get("token"):
        return None
    try:
        encrypted = base64.b64decode(item["token"], validate=True)
        return _unprotect(encrypted).decode("utf-8")
    except (ValueError, OSError, UnicodeError, RuntimeError):
        return None


def _request_json(url: str, token: str, *, host: str) -> Any:
    request = urllib.request.Request(
        url, headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "User-Agent": "Kxko-Desktop/0.2",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            if response.geturl().split("/")[2].lower() != host:
                raise RuntimeError("The integration endpoint redirected to an unexpected host.")
            return json.loads(response.read(2_000_000).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise RuntimeError("The token was rejected (HTTP 401).") from None
        if error.code == 403:
            raise RuntimeError("The token is valid but does not have the required read permission (HTTP 403).") from None
        if error.code == 429:
            raise RuntimeError("The service rate limit was reached. Try again later.") from None
        raise RuntimeError("The service returned HTTP " + str(error.code) + ".") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        raise RuntimeError(type(error).__name__ + ": " + str(error)[:240]) from None


def test_connection(provider: str, token: str) -> dict[str, Any]:
    provider = str(provider).strip().lower()
    token = str(token or "").strip()
    if provider not in PROVIDERS:
        raise ValueError("Unsupported integration provider.")
    if not token or len(token) > 4096 or any(ord(char) < 32 for char in token):
        raise ValueError("Enter a valid access token.")
    if provider == "github":
        data = _request_json("https://api.github.com/user", token, host="api.github.com")
        return {"provider": provider, "account": str(data.get("login") or "GitHub account")[:100]}
    data = _request_json("https://api.supabase.com/v1/projects", token, host="api.supabase.com")
    if not isinstance(data, list):
        raise RuntimeError("Supabase returned an unexpected projects response.")
    projects = [
        {"ref": str(item.get("ref") or "")[:64],
         "name": str(item.get("name") or "Unnamed project")[:120],
         "region": str(item.get("region") or "")[:80],
         "status": str(item.get("status") or "")[:40]}
        for item in data[:100] if isinstance(item, dict)
    ]
    return {"provider": provider, "account": "Supabase account",
            "projects": projects, "project_count": len(projects)}


def connect(provider: str, token: str) -> dict[str, Any]:
    """Verify before saving; the credential is encrypted at rest with DPAPI."""
    provider = str(provider).strip().lower()
    result = test_connection(provider, token)
    store = _read_store()
    encrypted = _protect(str(token).strip().encode("utf-8"))
    store[provider] = {
        "token": base64.b64encode(encrypted).decode("ascii"),
        "account": result.get("account", ""),
        "connected": True,
    }
    _write_store(store)
    return {key: value for key, value in result.items() if key != "token"}


def disconnect(provider: str) -> None:
    provider = str(provider).strip().lower()
    if provider not in PROVIDERS:
        raise ValueError("Unsupported integration provider.")
    store = _read_store()
    store.pop(provider, None)
    _write_store(store)


def list_supabase_projects() -> dict[str, Any]:
    token = _secret("supabase")
    if not token:
        return {"success": False, "error": "Connect Supabase in Kxko Settings → Integrations first."}
    data = _request_json("https://api.supabase.com/v1/projects", token, host="api.supabase.com")
    projects = [
        {"ref": str(item.get("ref") or ""),
         "name": str(item.get("name") or "Unnamed project"),
         "region": str(item.get("region") or ""),
         "status": str(item.get("status") or "")}
        for item in data[:100] if isinstance(item, dict)
    ]
    return {"success": True, "projects": projects, "count": len(projects)}


def github_account() -> dict[str, Any]:
    token = _secret("github")
    if not token:
        return {"success": False, "error": "Connect GitHub in Kxko Settings → Integrations first."}
    data = _request_json("https://api.github.com/user", token, host="api.github.com")
    return {"success": True, "login": str(data.get("login") or "")[:100],
            "name": str(data.get("name") or "")[:160]}


def integration_status() -> dict[str, Any]:
    store = _read_store()
    result = {
        "github": {"connected": bool(_secret("github")), "account": store.get("github", {}).get("account", "")},
        "supabase": {"connected": bool(_secret("supabase")), "account": store.get("supabase", {}).get("account", "")},
        "google": {"connected": False, "setup": "Google OAuth client configuration is not installed yet."},
        "amazon_music": {"connected": False, "message": "Checking Windows media session."},
    }
    try:
        from phone_control_media import get_amazon_music_snapshot
        media = get_amazon_music_snapshot()
        result["amazon_music"] = {
            "connected": bool(media.get("available")),
            "message": media.get("message", "Amazon Music media session detected." if media.get("available") else "Open the Amazon Music Windows app to connect."),
            "now_playing": {
                key: media.get(key) for key in ("title", "artist", "album", "playback", "is_playing", "position_seconds", "duration_seconds")
            } if media.get("available") else None,
        }
    except Exception:
        result["amazon_music"] = {"connected": False, "message": "Amazon Music media session is unavailable."}
    return result
