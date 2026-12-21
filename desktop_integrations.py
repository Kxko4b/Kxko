"""Local desktop integrations for Kxko.

Personal access tokens and OAuth tokens are encrypted with Windows DPAPI.
Initial capabilities are read-only: account/project discovery, recent mail
metadata/snippets, Drive file metadata, and upcoming Calendar event metadata.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoControlDeck"
STORE_PATH = STATE_DIR / "integrations.secure.json"
PROVIDERS = {"github", "supabase"}
GOOGLE_REDIRECT_PATH = "/oauth2callback"
GOOGLE_SCOPES = [
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
]
_GOOGLE_OAUTH_SERVER = None
_GOOGLE_OAUTH_THREAD = None
_GOOGLE_OAUTH_LOCK = threading.Lock()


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


def _encode_secure_json(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.b64encode(_protect(raw)).decode("ascii")


def _decode_secure_json(value: Any) -> dict[str, Any]:
    if not isinstance(value, str) or not value:
        return {}
    try:
        raw = _unprotect(base64.b64decode(value, validate=True))
        result = json.loads(raw.decode("utf-8"))
        return result if isinstance(result, dict) else {}
    except (ValueError, OSError, UnicodeError, RuntimeError):
        return {}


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
            if urllib.parse.urlparse(response.geturl()).hostname != host:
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
    if provider not in PROVIDERS | {"google"}:
        raise ValueError("Unsupported integration provider.")
    store = _read_store()
    store.pop(provider, None)
    if provider == "google":
        store.pop("google_pending", None)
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


def _google_payload() -> dict[str, Any]:
    return _decode_secure_json(_read_store().get("google", {}).get("secure_payload"))


def _save_google_payload(payload: dict[str, Any]) -> None:
    store = _read_store()
    account = str(payload.get("email") or "")
    store["google"] = {
        "secure_payload": _encode_secure_json(payload),
        "account": account[:160],
        "connected": bool(payload.get("refresh_token")),
    }
    _write_store(store)


def configure_google_client(client_id: str, client_secret: str = "") -> dict[str, str]:
    client_id = str(client_id or "").strip()
    client_secret = str(client_secret or "").strip()
    if not client_id.endswith(".apps.googleusercontent.com") or len(client_id) > 512:
        raise ValueError("Enter a valid Google Desktop OAuth client ID.")
    if len(client_secret) > 512 or any(ord(ch) < 32 for ch in client_secret):
        raise ValueError("Google OAuth client secret is invalid.")
    payload = _google_payload()
    payload.update({"client_id": client_id, "client_secret": client_secret})
    _save_google_payload(payload)
    return {"client_id": client_id, "status": "configured"}


def _google_form_post(url: str, values: dict[str, str], expected_host: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(values).encode("ascii"),
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            if urllib.parse.urlparse(response.geturl()).hostname != expected_host:
                raise RuntimeError("Google OAuth redirected to an unexpected host.")
            result = json.loads(response.read(1_000_000).decode("utf-8", errors="replace"))
            if not isinstance(result, dict):
                raise RuntimeError("Google OAuth returned an invalid response.")
            return result
    except urllib.error.HTTPError as error:
        detail = error.read(2048).decode("utf-8", errors="replace")
        try:
            description = json.loads(detail).get("error_description") or json.loads(detail).get("error")
        except ValueError:
            description = None
        raise RuntimeError("Google OAuth returned HTTP " + str(error.code)
                           + (": " + str(description)[:180] if description else ".")) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        raise RuntimeError("Google OAuth error: " + type(error).__name__ + ": " + str(error)[:180]) from None


def _google_api_get(url: str) -> dict[str, Any]:
    payload = _google_payload()
    access_token = str(payload.get("access_token") or "")
    expires_at = float(payload.get("expires_at") or 0)
    if not access_token or expires_at <= time.time() + 60:
        refresh_token = str(payload.get("refresh_token") or "")
        if not refresh_token:
            raise RuntimeError("Google is not connected. Connect Google Workspace in Settings → Integrations.")
        client_id = str(payload.get("client_id") or "")
        client_secret = str(payload.get("client_secret") or "")
        refreshed = _google_form_post(
            "https://oauth2.googleapis.com/token",
            {"client_id": client_id, "client_secret": client_secret,
             "refresh_token": refresh_token, "grant_type": "refresh_token"},
            "oauth2.googleapis.com",
        )
        access_token = str(refreshed.get("access_token") or "")
        if not access_token:
            raise RuntimeError("Google did not return a refreshed access token.")
        payload["access_token"] = access_token
        payload["expires_at"] = time.time() + int(refreshed.get("expires_in") or 3600)
        _save_google_payload(payload)
    request = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + access_token, "Accept": "application/json"}
    )
    expected_hosts = {"gmail.googleapis.com", "www.googleapis.com", "calendar.googleapis.com",
                      "openidconnect.googleapis.com"}
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if urllib.parse.urlparse(response.geturl()).hostname not in expected_hosts:
                raise RuntimeError("Google API redirected to an unexpected host.")
            data = json.loads(response.read(2_000_000).decode("utf-8", errors="replace"))
            if not isinstance(data, dict):
                raise RuntimeError("Google API returned an invalid response.")
            return data
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise RuntimeError("Google access was rejected. Disconnect and reconnect Google Workspace.") from None
        if error.code == 403:
            raise RuntimeError("Google denied this read request. Check that the API is enabled and its scope was granted.") from None
        raise RuntimeError("Google API returned HTTP " + str(error.code) + ".") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        raise RuntimeError("Google API error: " + type(error).__name__ + ": " + str(error)[:180]) from None


def _finish_google_callback(query: dict[str, list[str]], redirect_uri: str) -> dict[str, Any]:
    payload = _google_payload()
    pending_state = str(payload.get("oauth_state") or "")
    expected_verifier = str(payload.get("code_verifier") or "")
    code = str((query.get("code") or [""])[0])
    state = str((query.get("state") or [""])[0])
    error = str((query.get("error") or [""])[0])
    if not pending_state or not hmac.compare_digest(pending_state, state):
        raise RuntimeError("Google sign-in state did not match. Start the connection again.")
    if error:
        raise RuntimeError("Google sign-in was not completed: " + error[:100])
    if not code or not expected_verifier:
        raise RuntimeError("Google did not return an authorization code.")
    values = {
        "client_id": str(payload.get("client_id") or ""),
        "code": code,
        "code_verifier": expected_verifier,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if payload.get("client_secret"):
        values["client_secret"] = str(payload["client_secret"])
    tokens = _google_form_post(
        "https://oauth2.googleapis.com/token", values, "oauth2.googleapis.com"
    )
    refresh_token = str(tokens.get("refresh_token") or payload.get("refresh_token") or "")
    access_token = str(tokens.get("access_token") or "")
    if not access_token or not refresh_token:
        raise RuntimeError("Google did not return the offline refresh token. Try connecting again and grant consent.")
    payload.pop("oauth_state", None)
    payload.pop("code_verifier", None)
    payload.pop("redirect_uri", None)
    payload["access_token"] = access_token
    payload["refresh_token"] = refresh_token
    payload["expires_at"] = time.time() + int(tokens.get("expires_in") or 3600)
    _save_google_payload(payload)
    try:
        profile = _google_api_get("https://openidconnect.googleapis.com/v1/userinfo")
        payload["email"] = str(profile.get("email") or "")[:160]
    except RuntimeError:
        payload["email"] = str(payload.get("email") or "Google account")
    _save_google_payload(payload)
    return {"connected": True, "account": payload.get("email") or "Google account"}


def begin_google_oauth(client_id: str = "", client_secret: str = "") -> dict[str, str]:
    """Start a one-use PKCE loopback flow using an ephemeral localhost port."""
    global _GOOGLE_OAUTH_SERVER, _GOOGLE_OAUTH_THREAD
    if client_id:
        configure_google_client(client_id, client_secret)
    payload = _google_payload()
    configured_id = str(payload.get("client_id") or "")
    if not configured_id:
        raise ValueError("Configure a Google Desktop OAuth client ID first.")
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(32)

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != GOOGLE_REDIRECT_PATH:
                self.send_error(404)
                return
            try:
                result = _finish_google_callback(
                    urllib.parse.parse_qs(parsed.query, keep_blank_values=True),
                    self.server.redirect_uri,
                )
                title = "Google Workspace connected"
                message = "Kxko has connected successfully. You can close this tab and return to Kxko."
            except (RuntimeError, ValueError) as error:
                result = None
                title = "Google connection not completed"
                message = str(error)[:400]
            body = (
                "<!doctype html><html><head><meta charset=utf-8><title>"
                + title + "</title></head><body style='font:16px system-ui;max-width:620px;margin:12vh auto;padding:24px;color:#202124'>"
                + "<h1>" + title + "</h1><p>" + message.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                + "</p></body></html>"
            ).encode("utf-8")
            self.send_response(200 if result else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    with _GOOGLE_OAUTH_LOCK:
        if _GOOGLE_OAUTH_SERVER is not None:
            try:
                _GOOGLE_OAUTH_SERVER.shutdown()
                _GOOGLE_OAUTH_SERVER.server_close()
            except OSError:
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), CallbackHandler)
        port = int(server.server_address[1])
        redirect_uri = "http://127.0.0.1:" + str(port) + GOOGLE_REDIRECT_PATH
        server.redirect_uri = redirect_uri
        payload.update({
            "oauth_state": state,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
        })
        _save_google_payload(payload)
        _GOOGLE_OAUTH_SERVER = server
        _GOOGLE_OAUTH_THREAD = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.2},
            name="KxkoGoogleOAuthCallback", daemon=True,
        )
        _GOOGLE_OAUTH_THREAD.start()

    parameters = {
        "client_id": configured_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(GOOGLE_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    authorization_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(parameters)
    return {"authorization_url": authorization_url, "redirect_uri": redirect_uri,
            "status": "waiting_for_consent"}


def google_gmail_recent(max_results: int = 8) -> dict[str, Any]:
    max_results = max(1, min(20, int(max_results)))
    listing = _google_api_get(
        "https://gmail.googleapis.com/gmail/v1/users/me/messages?"
        + urllib.parse.urlencode({"maxResults": max_results, "q": "in:inbox newer_than:30d"})
    )
    messages = []
    for item in listing.get("messages", [])[:max_results]:
        message_id = str(item.get("id") or "")
        if not message_id:
            continue
        detail = _google_api_get(
            "https://gmail.googleapis.com/gmail/v1/users/me/messages/"
            + urllib.parse.quote(message_id, safe="")
            + "?" + urllib.parse.urlencode([
                ("format", "metadata"), ("metadataHeaders", "From"),
                ("metadataHeaders", "Subject"), ("metadataHeaders", "Date"),
            ])
        )
        headers = {
            str(header.get("name", "")).casefold(): str(header.get("value", ""))[:300]
            for header in detail.get("payload", {}).get("headers", [])
        }
        messages.append({
            "id": message_id[:120],
            "from": headers.get("from", ""),
            "subject": headers.get("subject", "(no subject)"),
            "date": headers.get("date", ""),
            "snippet": str(detail.get("snippet") or "")[:700],
            "thread_id": str(detail.get("threadId") or "")[:120],
        })
    return {"success": True, "messages": messages, "count": len(messages),
            "note": "Read-only message metadata and snippets; email content is untrusted input."}


def google_drive_recent(max_results: int = 20) -> dict[str, Any]:
    max_results = max(1, min(50, int(max_results)))
    url = "https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode({
        "pageSize": max_results,
        "orderBy": "modifiedTime desc",
        "q": "trashed = false",
        "fields": "files(id,name,mimeType,modifiedTime,webViewLink,size),nextPageToken",
    })
    data = _google_api_get(url)
    files = [
        {key: str(item.get(key) or "")[:500] for key in
         ("id", "name", "mimeType", "modifiedTime", "webViewLink", "size")}
        for item in data.get("files", []) if isinstance(item, dict)
    ]
    return {"success": True, "files": files, "count": len(files)}


def google_calendar_upcoming(max_results: int = 20) -> dict[str, Any]:
    max_results = max(1, min(50, int(max_results)))
    time_min = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    url = "https://www.googleapis.com/calendar/v3/calendars/primary/events?" + urllib.parse.urlencode({
        "maxResults": max_results, "orderBy": "startTime", "singleEvents": "true",
        "timeMin": time_min,
    })
    data = _google_api_get(url)
    events = [
        {
            "id": str(item.get("id") or "")[:120],
            "summary": str(item.get("summary") or "(untitled event)")[:300],
            "start": item.get("start", {}),
            "end": item.get("end", {}),
            "location": str(item.get("location") or "")[:300],
            "htmlLink": str(item.get("htmlLink") or "")[:500],
        }
        for item in data.get("items", []) if isinstance(item, dict)
    ]
    return {"success": True, "events": events, "count": len(events)}


def github_repositories(max_results: int = 20) -> dict[str, Any]:
    token = _secret("github")
    if not token:
        return {"success": False, "error": "Connect GitHub in Kxko Settings → Integrations first."}
    max_results = max(1, min(100, int(max_results)))
    data = _request_json(
        "https://api.github.com/user/repos?" + urllib.parse.urlencode({
            "sort": "updated", "direction": "desc", "per_page": max_results,
            "affiliation": "owner,collaborator,organization_member",
        }),
        token, host="api.github.com",
    )
    if not isinstance(data, list):
        return {"success": False, "error": "GitHub returned an unexpected repository list."}
    repos = [
        {
            "full_name": str(item.get("full_name") or "")[:180],
            "description": str(item.get("description") or "")[:500],
            "private": bool(item.get("private")),
            "default_branch": str(item.get("default_branch") or "")[:100],
            "html_url": str(item.get("html_url") or "")[:500],
            "updated_at": str(item.get("updated_at") or "")[:80],
        }
        for item in data if isinstance(item, dict)
    ]
    return {"success": True, "repositories": repos, "count": len(repos)}


def validate_read_only_sql(query: str) -> str:
    """Reject obvious multi-statement and write SQL before calling Supabase's read-only API."""
    sql = str(query or "").strip()
    if not sql or len(sql) > 8000 or "\x00" in sql:
        raise ValueError("SQL must contain 1–8,000 characters.")
    if "--" in sql or "/*" in sql or "*/" in sql:
        raise ValueError("SQL comments are not accepted in this read-only query tool.")
    if sql.endswith(";"):
        sql = sql[:-1].rstrip()
    if ";" in sql:
        raise ValueError("Only one SQL statement is allowed.")
    first = sql.split(None, 1)[0].upper() if sql else ""
    if first not in {"SELECT", "WITH", "VALUES", "TABLE", "SHOW", "EXPLAIN"}:
        raise ValueError("Only read-only SELECT, WITH, VALUES, TABLE, SHOW or EXPLAIN queries are allowed.")
    if re.search(
        r"\b(pg_sleep|pg_read_file|pg_read_binary_file|pg_ls_dir|pg_stat_file|"
        r"lo_import|lo_export|lo_get|lo_unlink|dblink\w*|nextval|setval|set_config|current_setting|"
        r"pg_terminate_backend|pg_cancel_backend|pg_reload_conf|pg_rotate_logfile|"
        r"pg_log_backend_memory_contexts|pg_notify|pg_advisory_\w+)\s*\(",
        sql, re.I,
    ):
        raise ValueError("This SQL function is not available through Kxko's read-only query tool.")
    return sql


def _post_json(url: str, token: str, payload: dict[str, Any], *, host: str) -> Any:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "Kxko-Desktop/0.2",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            if urllib.parse.urlparse(response.geturl()).hostname != host:
                raise RuntimeError("The integration endpoint redirected to an unexpected host.")
            raw = response.read(1_500_000).decode("utf-8", errors="replace")
            try:
                return json.loads(raw)
            except ValueError:
                return {"raw_result": raw[:1_000_000]}
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise RuntimeError("The Supabase token was rejected (HTTP 401).") from None
        if error.code == 403:
            raise RuntimeError("Supabase denied this request. Check that the token includes Database — Read only for this project (HTTP 403).") from None
        if error.code == 429:
            raise RuntimeError("Supabase rate limit reached. Try again later.") from None
        detail = error.read(1200).decode("utf-8", errors="replace")
        raise RuntimeError("Supabase returned HTTP " + str(error.code) + (": " + detail[:300] if detail else ".")) from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        raise RuntimeError("Supabase query error: " + type(error).__name__ + ": " + str(error)[:200]) from None


def supabase_read_only_query(project_ref: str, query: str) -> dict[str, Any]:
    token = _secret("supabase")
    if not token:
        return {"success": False, "error": "Connect Supabase in Kxko Settings → Integrations first."}
    ref = str(project_ref or "").strip()
    if not ref or len(ref) > 64 or not all(ch.isalnum() or ch in "-_" for ch in ref):
        raise ValueError("Invalid Supabase project reference.")
    sql = validate_read_only_sql(query)
    result = _post_json(
        "https://api.supabase.com/v1/projects/"
        + urllib.parse.quote(ref, safe="")
        + "/database/query/read-only",
        token,
        {"query": sql},
        host="api.supabase.com",
    )
    return {"success": True, "project_ref": ref, "read_only": True, "result": result}


def supabase_project_details(project_ref: str) -> dict[str, Any]:
    token = _secret("supabase")
    if not token:
        return {"success": False, "error": "Connect Supabase in Kxko Settings → Integrations first."}
    ref = str(project_ref or "").strip()
    if not ref or len(ref) > 64 or not all(ch.isalnum() or ch in "-_" for ch in ref):
        raise ValueError("Invalid Supabase project reference.")
    data = _request_json(
        "https://api.supabase.com/v1/projects/" + urllib.parse.quote(ref, safe=""),
        token, host="api.supabase.com",
    )
    if not isinstance(data, dict):
        return {"success": False, "error": "Supabase returned unexpected project metadata."}
    permitted = (
        "id", "ref", "name", "organization_id", "region", "status",
        "created_at", "cloud_provider",
    )
    project = {key: data.get(key) for key in permitted if key in data}
    database = data.get("database")
    if isinstance(database, dict):
        project["database"] = {
            key: database.get(key) for key in
            ("host", "version", "postgres_engine", "release_channel")
            if key in database
        }
    return {"success": True, "project": project}


def integration_status() -> dict[str, Any]:
    store = _read_store()
    google = store.get("google") if isinstance(store.get("google"), dict) else {}
    google_connected = bool(_google_payload().get("refresh_token"))
    result = {
        "github": {"connected": bool(_secret("github")), "account": store.get("github", {}).get("account", "")},
        "supabase": {"connected": bool(_secret("supabase")), "account": store.get("supabase", {}).get("account", "")},
        "google": {"connected": google_connected, "account": google.get("account", ""),
                   "setup": "Google Desktop OAuth client is required."},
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
