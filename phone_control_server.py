"""Local Wi-Fi control server for the Kxko phone control deck."""
from __future__ import annotations
import argparse, base64, binascii, hmac, json, logging, os, re, secrets, socket, sys, time, threading, datetime, sqlite3, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from phone_control_media import get_amazon_music_snapshot, RepeatFiveController
ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "phone_control"
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoControlDeck"
CONFIG_FILE = STATE_DIR / "config.json"
LOG_FILE = STATE_DIR / "server.log"
BASE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoSync"
STATUS_FILE = BASE / "desktop_status.json"
ACTIVITY_FILE = STATE_DIR / "activity.json"
TOOL_ACTIVITY_FILE = BASE / "activity_events.jsonl"
SUPERVISOR_DB = BASE / "recovery_incidents.sqlite3"
AGENT_DB = ROOT / "memory" / "kxko.db"
WORKSPACE = ROOT / "workspace"
RUNTIME_EVENT_FILE = STATE_DIR / "agent_runtime.jsonl"
RUNTIME_STATE_FILE = STATE_DIR / "agent_runtime.json"
MAX_ACTIVITY = 60
COMMAND_FILE = BASE / "desktop_command.json"
BROWSER_COMMAND_FILE = STATE_DIR / "browser_command.json"
BROWSER_RESULT_FILE = STATE_DIR / "browser_action_result.json"
PORT = int(os.environ.get("KXKO_CONTROL_PORT", "8765"))
MAX_BODY = 12 * 1024 * 1024
ALLOWED_ACTIONS = {"kxko.start": {"action": "start"}, "kxko.pause": {"action": "stop"}, "kxko.restart": {"action": "restart"}}
MEDIA_KEYS = {"media.play_pause": 0xB3, "media.previous": 0xB1, "media.next": 0xB0}
def load_config():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and isinstance(data.get("pairing_token"), str) and len(data["pairing_token"]) >= 32: return data
    except (OSError, ValueError): pass
    data = {"pairing_token": secrets.token_urlsafe(32), "created_at": int(time.time())}
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)
    return data
def local_addresses():
    found = set()
    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = item[4][0]
            if not address.startswith("127."): found.add(address)
    except OSError: pass
    return sorted(found)
def safe_status():
    try:
        data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict): return {}
        agent_state = data.get("agent")
        return {
            "agent_running": agent_state == "running",
            "agent_pid": data.get("pid"),
            "mode": data.get("mode"),
            "paused": agent_state == "stopped",
            "last_action": data.get("last_action"),
            "updated_at": data.get("updated_at"),
            "message": data.get("sync"),
        }
    except (OSError, ValueError): return {}
class ActivityJournal:
    """Small local timeline derived from safe supervisor status changes, not raw logs."""
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.items = []
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(value, list):
                self.items = [item for item in value[-MAX_ACTIVITY:] if isinstance(item, dict)]
        except (OSError, ValueError):
            pass
        self.last_signature = None

    def observe(self, status):
        if not status:
            return False
        signature = tuple(status.get(key) for key in ("agent", "mode", "last_action"))
        with self.lock:
            if signature == self.last_signature:
                return False
            self.last_signature = signature
            summary = status.get("last_action") or (
                "Kxko started" if status.get("agent") == "running" else
                "Kxko stopped" if status.get("agent") == "stopped" else "Kxko status updated"
            )
            item = {
                "time": status.get("updated_at") or datetime.datetime.now().astimezone().isoformat(),
                "state": status.get("agent", "unknown"),
                "mode": status.get("mode"),
                "summary": str(summary)[:240],
            }
            self.items.append(item)
            self.items = self.items[-MAX_ACTIVITY:]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
            return True

    def recent(self):
        """Return only real tool-use events; omit status chatter and phone replies."""
        try:
            lines = TOOL_ACTIVITY_FILE.read_text(encoding="utf-8").splitlines()[-1000:]
        except OSError:
            return []
        events = []
        for line in lines:
            try:
                item = json.loads(line)
            except (TypeError, ValueError):
                continue
            if not isinstance(item, dict) or item.get("state") != "tool":
                continue
            tool_name = str(item.get("tool_name") or "").casefold().replace("-", "_").replace(".", "_")
            if not item.get("summary") or not item.get("time"):
                continue
            if tool_name in {"phone_reply", "send_phone_reply", "reply_to_phone", "send_phone_message"}:
                continue
            if "phone" in tool_name and "reply" in tool_name:
                continue
            events.append(item)
        events.sort(key=lambda item: str(item.get("time") or ""), reverse=True)
        return events[:30]


def sanitize_discord_notifications(incoming):
    """Keep only bounded notification preview fields from the trusted local companion."""
    if not isinstance(incoming, list) or len(incoming) > 40:
        raise ValueError("Expected up to 40 notification items.")
    clean = []
    for item in incoming:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", ""))[:240]
        body = str(item.get("body", ""))[:1200]
        created = str(item.get("created_at", ""))[:64]
        key = str(item.get("id", ""))[:80]
        if title or body:
            clean.append({"id": key, "title": title, "body": body, "created_at": created})
    return clean


def send_media_key(vk):
    if os.name != "nt": raise RuntimeError("Media-key control is supported on Windows only.")
    import ctypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, 0x0002, 0)
class ControlServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    def __init__(self, address, handler, token):
        super().__init__(address, handler)
        self.pairing_token = token
        self.activity = ActivityJournal(ACTIVITY_FILE)
        self.repeat_five = RepeatFiveController()
        self.discord_notifications = []
        self.discord_last_sync = None
        self.discord_lock = threading.Lock()
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *args): logging.info("%s - %s", self.client_address[0], fmt % args)
    def reply(self, code, value, content_type="application/json; charset=utf-8"):
        body = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)
    def host_local(self):
        # Validate the actual TCP peer as well as Host. A private-looking Host
        # header alone is not proof that the caller is on the trusted LAN.
        import ipaddress
        peer_text = self.client_address[0].split("%", 1)[0]
        try:
            peer = ipaddress.ip_address(peer_text)
        except ValueError:
            return False
        if not (peer.is_private or peer.is_loopback):
            return False
        host_header = self.headers.get("Host", "")
        try:
            host = urlparse("//" + host_header).hostname
            if not host:
                return False
            host = host.lower()
            if host == "localhost":
                return peer.is_loopback
            host_ip = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            return False
        if host_ip.is_loopback:
            return peer.is_loopback
        # Accept only an address actually assigned to this PC, not any
        # arbitrary RFC1918 address supplied in a forged Host header.
        return str(host_ip) in local_addresses()
    def authorized(self):
        value = self.headers.get("Authorization", "")
        return value.startswith("Bearer ") and hmac.compare_digest(value[7:], self.server.pairing_token)
    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 1 or length > MAX_BODY: raise ValueError("Invalid request size.")
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict): raise ValueError("Expected a JSON object.")
        return data
    def do_GET(self):
        if not self.host_local(): return self.reply(403, {"error": "Local network access only."})
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try: return self.reply(200, (WEB_ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
            except OSError: return self.reply(503, {"error": "Dashboard files are missing."})
        if path in ("/app.js", "/styles.css", "/manifest.webmanifest", "/icon.svg"):
            asset = WEB_ROOT / path.lstrip("/")
            if path.endswith(".js"):
                kind = "text/javascript; charset=utf-8"
            elif path.endswith(".css"):
                kind = "text/css; charset=utf-8"
            elif path.endswith(".webmanifest"):
                kind = "application/manifest+json; charset=utf-8"
            else:
                kind = "image/svg+xml; charset=utf-8"
            try: return self.reply(200, asset.read_bytes(), kind)
            except OSError: return self.reply(404, {"error": "Asset not found."})
        if path == "/api/chat/configuration":
            if not self.authorized(): return self.reply(401, {"error": "Pairing token required."})
            import ipaddress
            if not ipaddress.ip_address(self.client_address[0].split("%", 1)[0]).is_loopback:
                return self.reply(403, {"error": "Configuration is available on this PC only."})
            try:
                from kxko_core.settings import load_config as load_agent_config
                return self.reply(200, {"config": load_agent_config(ROOT / "config.json")})
            except (OSError, ValueError, TypeError) as error:
                return self.reply(400, {"error": str(error)})
        if path in ("/api/status", "/api/activity", "/api/media", "/api/repeat", "/api/discord/notifications") or path.startswith("/api/chat/"):
            if not self.authorized(): return self.reply(401, {"error": "Pairing token required."})
            if path == "/api/chat/runtime":
                runtime_state = {}
                try:
                    runtime_state = json.loads(RUNTIME_STATE_FILE.read_text(encoding="utf-8"))
                    if not isinstance(runtime_state, dict): runtime_state = {}
                except (OSError, ValueError):
                    pass
                events = []
                try:
                    for line in RUNTIME_EVENT_FILE.read_text(encoding="utf-8").splitlines()[-120:]:
                        try:
                            item = json.loads(line)
                            if isinstance(item, dict): events.append(item)
                        except ValueError:
                            continue
                except OSError:
                    pass
                configured = {}
                try:
                    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
                    if isinstance(config, dict):
                        configured = {
                            "local": str(config.get("model") or "not configured")[:160],
                            "coding": str(config.get("coding_model") or "not configured")[:160],
                            "decision": str(config.get("decision_model") or "not configured")[:160],
                            "gateway_default": "openrouter/free",
                        }
                except (OSError, ValueError):
                    pass
                return self.reply(200, {"ok": True, "status": safe_status(), "runtime": runtime_state, "events": events, "configured_models": configured})
            if path.startswith("/api/chat/browser/result/"):
                command_id = path.rsplit("/", 1)[-1]
                try:
                    result_payload = json.loads(BROWSER_RESULT_FILE.read_text(encoding="utf-8"))
                    if (not isinstance(result_payload, dict)
                            or result_payload.get("id") != command_id
                            or time.time() - float(result_payload.get("created_epoch", 0)) > 90):
                        return self.reply(404, {"error": "Browser action result is not available."})
                    return self.reply(200, {"ok": True, "result": result_payload.get("result")})
                except (OSError, ValueError, TypeError):
                    return self.reply(404, {"error": "Browser action result is not available."})
            if path == "/api/chat/browser/command":
                try:
                    command = json.loads(BROWSER_COMMAND_FILE.read_text(encoding="utf-8"))
                    if not isinstance(command, dict) or time.time() - float(command.get("created_epoch", 0)) > 180:
                        command = None
                except (OSError, ValueError, TypeError):
                    command = None
                return self.reply(200, {"ok": True, "command": command})
            if path == "/api/chat/integrations":
                try:
                    import desktop_integrations
                    return self.reply(200, {"ok": True, "integrations": desktop_integrations.integration_status()})
                except Exception:
                    logging.exception("Could not read desktop integration status.")
                    return self.reply(500, {"error": "Integration status is temporarily unavailable."})
            if path == "/api/chat/projects":
                items = []
                try:
                    WORKSPACE.mkdir(parents=True, exist_ok=True)
                    for child in sorted(WORKSPACE.iterdir(), key=lambda item: item.name.casefold()):
                        if child.name.startswith(".") or child.name == "desktop_attachments":
                            continue
                        try:
                            stat = child.stat()
                            items.append({
                                "name": child.name,
                                "path": str(child.relative_to(ROOT)).replace("\\", "/"),
                                "kind": "folder" if child.is_dir() else "file",
                                "updated_at": datetime.datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds"),
                            })
                        except OSError:
                            continue
                except OSError:
                    pass
                return self.reply(200, {"ok": True, "projects": items[:100]})
            if path == "/api/chat/conversations":
                try:
                    with sqlite3.connect(AGENT_DB, timeout=5) as con:
                        rows = con.execute(
                            "SELECT id, title, created_at, updated_at FROM desktop_conversations ORDER BY updated_at DESC LIMIT 100"
                        ).fetchall()
                    return self.reply(200, {"ok": True, "conversations": [
                        {"id": row[0], "title": row[1], "created_at": row[2], "updated_at": row[3]} for row in rows
                    ]})
                except sqlite3.Error:
                    return self.reply(503, {"error": "Kxko database is not ready. Start the Kxko agent first."})
            if path.startswith("/api/chat/conversations/") and path.endswith("/messages"):
                conversation_id = path[len("/api/chat/conversations/"):-len("/messages")].strip("/")
                try:
                    with sqlite3.connect(AGENT_DB, timeout=5) as con:
                        rows = con.execute(
                            "SELECT id, role, body, created_at FROM desktop_messages WHERE conversation_id=? ORDER BY created_at, rowid",
                            (conversation_id,)
                        ).fetchall()
                    return self.reply(200, {"ok": True, "messages": [
                        {"id": row[0], "role": row[1], "body": row[2], "created_at": row[3]} for row in rows
                    ]})
                except sqlite3.Error:
                    return self.reply(503, {"error": "Kxko database is not ready."})
            if path == "/api/activity":
                return self.reply(200, {"ok": True, "items": self.server.activity.recent()})
            if path == "/api/media":
                return self.reply(200, {"ok": True, "media": get_amazon_music_snapshot()})
            if path == "/api/repeat":
                return self.reply(200, {"ok": True, "repeat": self.server.repeat_five.state()})
            if path == "/api/discord/notifications":
                with self.server.discord_lock:
                    items = list(reversed(self.server.discord_notifications[-40:]))
                return self.reply(200, {"ok": True, "items": items, "last_sync": self.server.discord_last_sync, "source": "Windows notification listener"})
            return self.reply(200, {"ok": True, "status": safe_status()})
        return self.reply(404, {"error": "Not found."})
    def do_POST(self):
        if not self.host_local(): return self.reply(403, {"error": "Local network access only."})
        if not self.authorized(): return self.reply(401, {"error": "Pairing token required."})
        request_path = urlparse(self.path).path
        if request_path == "/api/chat/configuration":
            import ipaddress
            if not ipaddress.ip_address(self.client_address[0].split("%", 1)[0]).is_loopback:
                return self.reply(403, {"error": "Configuration is available on this PC only."})
            try:
                from kxko_core.settings import load_config as load_agent_config
                payload = self.read_body()
                config = payload.get("config")
                if not isinstance(config, dict): raise ValueError("Expected a configuration object.")
                target = ROOT / "config.json"
                temp = ROOT / (".config-" + uuid.uuid4().hex + ".tmp")
                try:
                    temp.write_text(json.dumps(config, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
                    load_agent_config(temp)
                    os.replace(temp, target)
                finally:
                    if temp.exists(): temp.unlink()
                return self.reply(200, {"ok": True, "restart_required": True})
            except (OSError, ValueError, TypeError) as error:
                return self.reply(400, {"error": str(error)})
        if request_path == "/api/chat/browser/action":
            import ipaddress
            try:
                if not ipaddress.ip_address(self.client_address[0].split("%", 1)[0]).is_loopback:
                    return self.reply(403, {"error": "Visible browser actions must originate on this PC."})
                payload = self.read_body()
                action = str(payload.get("action") or "").strip().lower()
                target = str(payload.get("target") or "").strip()
                if action not in {"inspect", "click"}:
                    return self.reply(400, {"error": "Visible browser action must be inspect or click."})
                if action == "click" and not target:
                    return self.reply(400, {"error": "Specify a visible button or link label to click."})
                if len(target) > 160 or any(ord(char) < 32 for char in target):
                    return self.reply(400, {"error": "Browser target must be plain text up to 160 characters."})
                command = {
                    "id": uuid.uuid4().hex,
                    "kind": "action",
                    "action": action,
                    "target": target,
                    "created_epoch": time.time(),
                }
                BROWSER_COMMAND_FILE.parent.mkdir(parents=True, exist_ok=True)
                temporary = BROWSER_COMMAND_FILE.with_suffix(".tmp")
                temporary.write_text(json.dumps(command, ensure_ascii=False), encoding="utf-8")
                os.replace(temporary, BROWSER_COMMAND_FILE)
                try:
                    BROWSER_RESULT_FILE.unlink()
                except FileNotFoundError:
                    pass
                return self.reply(202, {"ok": True, "queued": True, "command_id": command["id"]})
            except (ValueError, UnicodeError, json.JSONDecodeError) as error:
                return self.reply(400, {"error": str(error)[:200]})
            except OSError:
                logging.exception("Could not queue a visible browser action.")
                return self.reply(500, {"error": "Could not queue the visible browser action."})
        if request_path == "/api/chat/browser/result":
            import ipaddress
            try:
                if not ipaddress.ip_address(self.client_address[0].split("%", 1)[0]).is_loopback:
                    return self.reply(403, {"error": "Browser action results must be posted from this PC."})
                payload = self.read_body()
                command_id = str(payload.get("id") or "")
                result = payload.get("result")
                if not re.fullmatch(r"[a-f0-9]{32}", command_id) or not isinstance(result, dict):
                    return self.reply(400, {"error": "Invalid browser action result."})
                result_json = json.dumps(result, ensure_ascii=False, default=str)
                if len(result_json) > 90_000:
                    return self.reply(413, {"error": "Browser action result is too large."})
                record = {"id": command_id, "created_epoch": time.time(), "result": result}
                BROWSER_RESULT_FILE.parent.mkdir(parents=True, exist_ok=True)
                temporary = BROWSER_RESULT_FILE.with_suffix(".tmp")
                temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
                os.replace(temporary, BROWSER_RESULT_FILE)
                return self.reply(200, {"ok": True})
            except (ValueError, UnicodeError, json.JSONDecodeError) as error:
                return self.reply(400, {"error": str(error)[:200]})
            except OSError:
                logging.exception("Could not persist visible browser action result.")
                return self.reply(500, {"error": "Could not persist the browser action result."})
        if request_path == "/api/chat/browser/open":
            import ipaddress
            try:
                if not ipaddress.ip_address(self.client_address[0].split("%", 1)[0]).is_loopback:
                    return self.reply(403, {"error": "Built-in browser commands must originate on this PC."})
                payload = self.read_body()
                raw_url = str(payload.get("url") or "").strip()
                parsed = urlparse(raw_url)
                if (len(raw_url) > 4000 or parsed.scheme not in {"http", "https"}
                        or not parsed.hostname or parsed.username or parsed.password):
                    return self.reply(400, {"error": "Provide a valid HTTP or HTTPS URL without embedded credentials."})
                command = {
                    "id": uuid.uuid4().hex,
                    "url": parsed.geturl(),
                    "created_epoch": time.time(),
                }
                BROWSER_COMMAND_FILE.parent.mkdir(parents=True, exist_ok=True)
                temporary = BROWSER_COMMAND_FILE.with_suffix(".tmp")
                temporary.write_text(json.dumps(command), encoding="utf-8")
                os.replace(temporary, BROWSER_COMMAND_FILE)
                return self.reply(202, {"ok": True, "queued": True, "command_id": command["id"]})
            except (ValueError, UnicodeError, json.JSONDecodeError) as error:
                return self.reply(400, {"error": str(error)[:200]})
            except OSError:
                logging.exception("Could not queue a built-in browser command.")
                return self.reply(500, {"error": "Could not queue the built-in browser command."})
        if request_path.startswith("/api/chat/integrations/"):
            parts = request_path.strip("/").split("/")
            if len(parts) == 5 and parts[0:3] == ["api", "chat", "integrations"]:
                provider, operation = parts[3], parts[4]
                try:
                    import desktop_integrations
                    if operation == "connect":
                        payload = self.read_body()
                        token = str(payload.get("token") or "")
                        result = desktop_integrations.connect(provider, token)
                        return self.reply(200, {"ok": True, "result": result})
                    if operation == "start" and provider == "google":
                        payload = self.read_body()
                        result = desktop_integrations.begin_google_oauth(
                            str(payload.get("client_id") or ""),
                            str(payload.get("client_secret") or ""),
                        )
                        return self.reply(200, {"ok": True, "result": result})
                    if operation == "action" and provider == "amazon_music":
                        payload = self.read_body()
                        from phone_control_media import control_amazon_music
                        result = control_amazon_music(str(payload.get("action") or ""))
                        return self.reply(200 if result.get("ok") else 409, result)
                    if operation == "disconnect":
                        desktop_integrations.disconnect(provider)
                        return self.reply(200, {"ok": True, "message": "Integration disconnected."})
                    return self.reply(404, {"error": "Unknown integration operation."})
                except ValueError as error:
                    return self.reply(400, {"error": str(error)[:240]})
                except RuntimeError as error:
                    return self.reply(400, {"error": str(error)[:300]})
                except Exception:
                    logging.exception("Desktop integration operation failed for %s.", provider)
                    return self.reply(500, {"error": "Integration operation failed. Check the local server log."})
            return self.reply(404, {"error": "Not found."})
        if request_path == "/api/discord/notifications":
            if not __import__("ipaddress").ip_address(self.client_address[0].split("%", 1)[0]).is_loopback:
                return self.reply(403, {"error": "The notification bridge must connect from this PC."})
            try:
                payload = self.read_body()
                clean = sanitize_discord_notifications(payload.get("items", []))
                with self.server.discord_lock:
                    existing = {item.get("id"): item for item in self.server.discord_notifications}
                    for item in clean:
                        if item["id"]:
                            existing[item["id"]] = item
                        else:
                            existing[secrets.token_hex(8)] = item
                    self.server.discord_notifications = list(existing.values())[-60:]
                    self.server.discord_last_sync = datetime.datetime.now(datetime.timezone.utc).isoformat()
                return self.reply(200, {"ok": True, "received": len(clean), "last_sync": self.server.discord_last_sync})
            except (ValueError, UnicodeError, json.JSONDecodeError) as error:
                return self.reply(400, {"error": str(error)[:160]})
        if request_path == "/api/chat/conversations":
            try:
                payload = self.read_body()
                conversation_id = str(uuid.uuid4())
                title = str(payload.get("title") or "New chat").strip()[:120] or "New chat"
                timestamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
                with sqlite3.connect(AGENT_DB, timeout=5) as con:
                    con.execute(
                        "INSERT INTO desktop_conversations(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                        (conversation_id, title, timestamp, timestamp)
                    )
                return self.reply(201, {"ok": True, "conversation": {"id": conversation_id, "title": title}})
            except sqlite3.Error:
                return self.reply(503, {"error": "Kxko database is not ready. Start the Kxko agent first."})
        if request_path.startswith("/api/chat/conversations/") and request_path.endswith("/messages"):
            conversation_id = request_path[len("/api/chat/conversations/"):-len("/messages")].strip("/")
            try:
                uuid.UUID(conversation_id)
                payload = self.read_body()
                body = str(payload.get("body") or "").strip()
                attachments = payload.get("attachments", [])
                if not isinstance(attachments, list) or len(attachments) > 4:
                    return self.reply(400, {"error": "Attach up to four images per message."})
                if not body and not attachments:
                    return self.reply(400, {"error": "Write a message or attach an image."})
                if len(body) > 12000:
                    return self.reply(400, {"error": "Message must contain at most 12000 characters."})
                mode = str(payload.get("mode") or "agent").lower()
                effort = str(payload.get("effort") or "medium").lower()
                answer_style = str(payload.get("answerStyle") or "balanced").lower()
                context_depth = str(payload.get("contextDepth") or "normal").lower()
                include_examples = payload.get("examples") is not False
                strict_accuracy = payload.get("accuracy") is not False
                personality = str(payload.get("personality") or "balanced").lower()
                tone = str(payload.get("tone") or "adaptive").lower()
                initiative = str(payload.get("initiative") or "normal").lower()
                clarify = payload.get("clarify") is not False
                formatting = payload.get("formatting") is not False
                model_preference = str(payload.get("modelPreference") or "automatic").lower()
                confirmation_preference = str(payload.get("confirmationPreference") or "configured").lower()
                response_language = str(payload.get("responseLanguage") or "match").lower()
                verify_actions = payload.get("verifyActions") is not False
                if personality not in {"balanced", "friendly", "professional", "direct"}:
                    return self.reply(400, {"error": "Unsupported personality setting."})
                if tone not in {"adaptive", "casual", "neutral", "formal"}:
                    return self.reply(400, {"error": "Unsupported tone setting."})
                if initiative not in {"normal", "proactive", "minimal"}:
                    return self.reply(400, {"error": "Unsupported initiative setting."})
                if model_preference not in {"automatic", "local-first", "cloud-first"}:
                    return self.reply(400, {"error": "Unsupported model preference."})
                if confirmation_preference not in {"configured", "ask-sensitive", "ask-all"}:
                    return self.reply(400, {"error": "Unsupported confirmation preference."})
                if response_language not in {"match", "english", "german", "system"}:
                    return self.reply(400, {"error": "Unsupported response language."})
                if type(clarify) is not bool or type(formatting) is not bool or type(verify_actions) is not bool:
                    return self.reply(400, {"error": "Behaviour settings must be boolean values."})
                if mode not in {"chat", "agent", "code", "research"}:
                    return self.reply(400, {"error": "Unsupported mode."})
                if effort not in {"low", "medium", "high"}:
                    return self.reply(400, {"error": "Unsupported effort level."})
                if answer_style not in {"concise", "balanced", "detailed"} or context_depth not in {"normal", "deep"}:
                    return self.reply(400, {"error": "Unsupported answer settings."})
                if type(include_examples) is not bool or type(strict_accuracy) is not bool:
                    return self.reply(400, {"error": "Answer settings must be boolean values."})
                message_id = str(uuid.uuid4())
                timestamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
                attachment_notes = []
                attachment_prompt = []
                if attachments:
                    attachment_dir = WORKSPACE / "desktop_attachments" / conversation_id
                    attachment_dir.mkdir(parents=True, exist_ok=True)
                    allowed_mimes = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
                    total_bytes = 0
                    for item in attachments:
                        if not isinstance(item, dict):
                            return self.reply(400, {"error": "Invalid image attachment."})
                        mime = str(item.get("mime") or "").lower()
                        extension = allowed_mimes.get(mime)
                        encoded = str(item.get("data") or "")
                        if not extension or not encoded or len(encoded) > 7_000_000:
                            return self.reply(400, {"error": "Unsupported image or image too large."})
                        try:
                            image_bytes = base64.b64decode(encoded, validate=True)
                        except (ValueError, binascii.Error):
                            return self.reply(400, {"error": "An image attachment was not valid base64."})
                        total_bytes += len(image_bytes)
                        if len(image_bytes) > 5 * 1024 * 1024 or total_bytes > 8 * 1024 * 1024:
                            return self.reply(413, {"error": "Images must be at most 5 MB each and 8 MB total."})
                        stored_name = uuid.uuid4().hex + extension
                        stored_path = attachment_dir / stored_name
                        stored_path.write_bytes(image_bytes)
                        display_name = Path(str(item.get("name") or "image")).name[:100]
                        attachment_notes.append(display_name)
                        attachment_prompt.append(str(stored_path))
                mode_guidance = {
                    "chat": "Answer ordinary questions conversationally and directly. When the owner explicitly asks you to perform work, inspect something, research, fix, build, edit, or test, carry it out with the appropriate tools instead of merely describing what could be done.",
                    "agent": "Act as an agent: plan the task, use the appropriate tools, make progress, and verify results.",
                    "code": "Prioritize inspecting the relevant source, making focused code changes, and running relevant checks.",
                    "research": "Research the question, compare reliable evidence, and distinguish verified facts from uncertainty.",
                }[mode]
                effort_guidance = {
                    "low": "Use the shortest safe route and only essential checks.",
                    "medium": "Use balanced analysis and verify important results.",
                    "high": "Work thoroughly: inspect context, consider alternatives, test changes, and verify the outcome before reporting.",
                }[effort]
                settings_header = (
                    "[Desktop request settings]\n"
                    f"Mode: {mode}. {mode_guidance}\n"
                    f"Effort: {effort}. {effort_guidance}\n"
                    f"Answer style: {answer_style}. " + {
                        "concise": "Be compact but complete; do not omit necessary reasoning.",
                        "balanced": "Give a clear direct answer with enough explanation to be useful.",
                        "detailed": "Explain the reasoning clearly, cover important edge cases, and structure longer answers.",
                    }[answer_style] + "\n"
                    f"Context depth: {context_depth}. " + (
                        "Use the full relevant recent conversation history to resolve references and avoid repeating failed assumptions."
                        if context_depth == "deep" else "Use relevant recent conversation context."
                    ) + "\n"
                    f"Examples: {'include concrete examples when they improve understanding' if include_examples else 'only include examples when explicitly requested'}.\n"
                    f"Accuracy: {'never guess; separate verified facts from assumptions and state uncertainty' if strict_accuracy else 'be helpful while noting material uncertainty'}.\n"
                    f"Personality: {personality}. Use {'a friendly, natural conversational style' if personality == 'friendly' else 'a professional, composed style' if personality == 'professional' else 'a direct, practical style' if personality == 'direct' else 'a balanced and natural style'}.\n"
                    f"Tone: {tone}. Adapt the level of formality accordingly.\n"
                    f"Initiative: {initiative}. " + {
                        "normal": "Answer the request and suggest a next step only when useful.",
                        "proactive": "Notice obvious helpful follow-ups and mention them briefly without taking unrelated actions.",
                        "minimal": "Stay tightly within the explicit request and avoid unsolicited extras.",
                    }[initiative] + "\n"
                    f"Clarification: {'ask one focused question when a missing detail blocks a reliable result' if clarify else 'make a reasonable, clearly stated assumption when a detail is missing, unless safety or correctness requires clarification'}.\n"
                    f"Formatting: {'use clear headings, readable lists, code blocks and tables when they improve clarity' if formatting else 'prefer plain paragraphs unless structure is necessary'}.\n"
                    f"Model routing preference: {model_preference}; treat this as a preference, not a guarantee or instruction to use an unavailable model.\n"
                    f"Response language: {response_language}; " + {
                        "match": "respond in the language of the latest user message",
                        "english": "respond in English",
                        "german": "respond in German",
                        "system": "use the system's configured language",
                    }[response_language] + ".\n"
                    f"Confirmation preference: {confirmation_preference}; treat this as a behavioural preference only. The existing permission engine and safety rules remain authoritative.\n"
                    f"Verification: {'verify important actions with observable evidence before reporting success' if verify_actions else 'verify when practical; clearly label anything not verified'}.\n"
"These settings apply to this request only.\n\n"
                )
                if attachment_prompt:
                    settings_header += "[Attached images — inspect these files with available vision/image tools before responding]\n"
                    settings_header += "\n".join(attachment_prompt) + "\n\n"
                visible_body = body
                if attachment_notes:
                    visible_body += ("\n\n" if visible_body else "") + "Images attached: " + ", ".join(attachment_notes)
                owner_message = body or "Please inspect the attached image(s) and describe what you see."
                agent_body = settings_header + "[OWNER MESSAGE]\n" + owner_message
                with sqlite3.connect(AGENT_DB, timeout=5) as con:
                    exists = con.execute(
                        "SELECT 1 FROM desktop_conversations WHERE id=?", (conversation_id,)
                    ).fetchone()
                    if not exists:
                        return self.reply(404, {"error": "Conversation not found."})
                    con.execute(
                        "INSERT INTO desktop_messages(id, conversation_id, role, body, created_at) VALUES (?, ?, 'user', ?, ?)",
                        (message_id, conversation_id, visible_body, timestamp)
                    )
                    con.execute(
                        "INSERT INTO phone_inbox(id, conversation_id, message_type, body, created_at) VALUES (?, ?, ?, ?, ?)",
                        (message_id, conversation_id, "desktop_chat" if mode == "chat" else "message", agent_body, timestamp)
                    )
                    con.execute(
                        "UPDATE desktop_conversations SET title=CASE WHEN title='New chat' THEN ? ELSE title END, updated_at=? WHERE id=?",
                        ((body or "Image attachment")[:72], timestamp, conversation_id)
                    )
                return self.reply(202, {"ok": True, "message_id": message_id, "status": "queued"})
            except ValueError:
                return self.reply(400, {"error": "Invalid conversation ID."})
            except sqlite3.Error:
                return self.reply(503, {"error": "Kxko database is not ready. Start the Kxko agent first."})
        if request_path != "/api/action": return self.reply(404, {"error": "Not found."})
        try:
            action = self.read_body().get("action")
            if action in ALLOWED_ACTIONS:
                COMMAND_FILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = COMMAND_FILE.with_suffix(".tmp")
                tmp.write_text(json.dumps(ALLOWED_ACTIONS[action]), encoding="utf-8")
                os.replace(tmp, COMMAND_FILE)
                return self.reply(200, {"ok": True, "message": "Kxko command queued."})
            if action == "media.repeat_five":
                result = self.server.repeat_five.start()
                return self.reply(200 if result["ok"] else 409, result)
            if action == "media.repeat_cancel":
                return self.reply(200, self.server.repeat_five.cancel())
            if action in MEDIA_KEYS:
                send_media_key(MEDIA_KEYS[action])
                return self.reply(200, {"ok": True, "message": "Windows media key sent."})
            return self.reply(400, {"error": "Action is not allowed."})
        except (ValueError, UnicodeError, json.JSONDecodeError) as error:
            return self.reply(400, {"error": str(error)[:160]})
        except Exception as error:
            logging.exception("Phone action failed.")
            return self.reply(500, {"error": str(error)[:160]})
    def do_OPTIONS(self): return self.reply(405, {"error": "Cross-origin requests are not supported."})
def main():
    parser = argparse.ArgumentParser(description="Kxko local Wi-Fi phone control server")
    parser.add_argument("--print-pairing", action="store_true")
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s", handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"), logging.StreamHandler(sys.stdout)])
    config = load_config()
    if args.print_pairing: print("Kxko phone pairing token:", config["pairing_token"])
    server = ControlServer((args.host, PORT), Handler, config["pairing_token"])
    logging.info("Kxko phone control server listening on port %s.", PORT)
    logging.info("Local addresses: %s", ", ".join(local_addresses()) or "not detected")
    def observe_activity():
        while True:
            try: server.activity.observe(json.loads(STATUS_FILE.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError): pass
            time.sleep(2)
    threading.Thread(target=observe_activity, name="KxkoActivityJournal", daemon=True).start()
    try: server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt: logging.info("Phone control server shutting down.")
    finally: server.server_close()
if __name__ == "__main__": main()