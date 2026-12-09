"""Small, secret-authenticated transport for Kxko's Android communication card.

The phone uses its normal authenticated Supabase session. The Windows agent
uses only a dedicated Edge Function key; a Supabase service-role key is never
read or sent by Kxko.
"""

import json
import os
import urllib.error
import urllib.request


DEFAULT_ENDPOINT = "https://ggewdpazpeoielbqrcgm.supabase.co/functions/v1/kxko-phone-bridge"
MAX_REQUEST_BYTES = 256_000


class PhoneBridgeError(RuntimeError):
    pass


class PhoneBridge:
    def __init__(self, endpoint=None, secret=None, timeout=8):
        self.endpoint = (os.environ.get("KXKO_PHONE_ENDPOINT") or DEFAULT_ENDPOINT if endpoint is None else endpoint).strip()
        self.secret = os.environ.get("KXKO_AGENT_SECRET", "") if secret is None else secret
        self.timeout = max(1, min(int(timeout), 30))

    @property
    def enabled(self):
        return bool(self.endpoint.startswith("https://") and self.secret)

    def request(self, command, **payload):
        if not self.enabled:
            return None
        body = json.dumps({"command": command, **payload}, ensure_ascii=False).encode("utf-8")
        if len(body) > MAX_REQUEST_BYTES:
            raise PhoneBridgeError("Phone communication payload is too large.")
        request = urllib.request.Request(
            self.endpoint,
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Kxko-Agent-Key": self.secret,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES:
                raise PhoneBridgeError("Phone communication response is too large.")
            value = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as error:
            raise PhoneBridgeError("Phone bridge returned HTTP " + str(error.code) + ".") from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise PhoneBridgeError("Phone bridge is temporarily unavailable.") from error
        except (UnicodeError, json.JSONDecodeError) as error:
            raise PhoneBridgeError("Phone bridge returned invalid data.") from error
        if not isinstance(value, dict):
            raise PhoneBridgeError("Phone bridge returned an invalid response.")
        if "error" in value:
            raise PhoneBridgeError(str(value["error"])[:200])
        return value

    def poll(self):
        value = self.request("poll")
        return value or {"messages": [], "permissions": []}

    def poll_stop_commands(self):
        value = self.request("poll_stop_commands")
        return value or {"messages": []}

    def acknowledge_messages(self, ids):
        if ids:
            self.request("ack_messages", ids=list(ids)[:30])

    def acknowledge_permissions(self, ids):
        if ids:
            self.request("ack_permissions", ids=list(ids)[:30])

    def claim_permission(self, request_id):
        return self.request("claim_permission", id=request_id)

    def add_activity(self, source_event_id, kind, summary, outcome, details=None):
        return self.request(
            "activity", source_event_id=str(source_event_id), kind=kind,
            summary=summary, outcome=outcome, details=details or {},
        )

    def add_thought(self, source_event_id, category, body, source_kind="generated"):
        """Thought storage is intentionally disabled."""
        return {"disabled": True}

    def send_message(self, message_id, conversation_id, body, message_type="message"):
        return self.request(
            "message", id=message_id, conversation_id=conversation_id,
            body=body, message_type=message_type,
        )

    def notify(self, dedupe_key, kind, title, body):
        """Push and stored notifications are intentionally disabled."""
        return {"disabled": True}

    def request_permission(self, dedupe_key, action, action_hash, summary, reason):
        return self.request(
            "permission_request", dedupe_key=dedupe_key, action=action,
            action_hash=action_hash, summary=summary, reason=reason,
        )

    def permission_status(self, action_hash):
        """Return the authoritative state of the exact one-time owner permission."""
        value = self.request("permission_status", action_hash=str(action_hash))
        if not isinstance(value, dict) or value.get("status") not in {
            "pending", "approved", "consumed", "rejected", "missing"
        }:
            raise PhoneBridgeError("Phone bridge returned an invalid permission status.")
        return value
