"""Local Wi-Fi control server for the Kxko phone control deck."""
from __future__ import annotations
import argparse, hmac, json, logging, os, secrets, socket, sys, time, threading, datetime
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
MAX_ACTIVITY = 60
COMMAND_FILE = BASE / "desktop_command.json"
PORT = int(os.environ.get("KXKO_CONTROL_PORT", "8765"))
MAX_BODY = 65536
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
        # Merge real tool outcomes with the small agent-state timeline and
        # NVIDIA supervisor incident journal. Never ingest raw console output.
        merged = []
        with self.lock:
            merged.extend(self.items[-30:])

        try:
            lines = TOOL_ACTIVITY_FILE.read_text(encoding="utf-8").splitlines()[-1000:]
            for line in lines:
                try:
                    item = json.loads(line)
                except (TypeError, ValueError):
                    continue
                if isinstance(item, dict) and item.get("summary") and item.get("time"):
                    merged.append(item)
        except OSError:
            pass

        if SUPERVISOR_DB.exists():
            try:
                import sqlite3
                uri = SUPERVISOR_DB.resolve().as_uri() + "?mode=ro"
                with sqlite3.connect(uri, uri=True, timeout=1) as con:
                    rows = con.execute(
                        "SELECT task_id, reason, status, updated_at FROM incidents "
                        "ORDER BY updated_at DESC LIMIT 30"
                    ).fetchall()
                for task_id, reason, status, updated_at in rows:
                    stamp = datetime.datetime.fromtimestamp(
                        float(updated_at), datetime.timezone.utc
                    ).astimezone().isoformat()
                    merged.append({
                        "id": "supervisor:" + str(task_id) + ":" + str(updated_at),
                        "time": stamp,
                        "state": "supervisor",
                        "outcome": str(status),
                        "summary": "NVIDIA supervisor · "
                            + str(status).replace("_", " ")
                            + " · " + str(reason).replace("_", " "),
                    })
            except (OSError, ValueError, TypeError, sqlite3.Error):
                pass

        unique = {}
        for item in merged:
            key = str(item.get("id") or (
                item.get("time"), item.get("state"), item.get("summary")
            ))
            unique[key] = item

        def timestamp(item):
            try:
                value = datetime.datetime.fromisoformat(
                    str(item.get("time", "")).replace("Z", "+00:00")
                )
                return value.timestamp()
            except (ValueError, TypeError, OverflowError):
                return 0.0

        ordered = sorted(enumerate(unique.values()), key=lambda pair: (timestamp(pair[1]), pair[0]), reverse=True)
        return [item for _, item in ordered[:30]]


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
        if path in ("/api/status", "/api/activity", "/api/media", "/api/repeat", "/api/discord/notifications"):
            if not self.authorized(): return self.reply(401, {"error": "Pairing token required."})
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