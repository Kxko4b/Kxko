import json
import unittest
from unittest.mock import patch

from phone_bridge import PhoneBridge, PhoneBridgeError


class FakeResponse:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit):
        return json.dumps(self.value).encode("utf-8")


class PhoneBridgeTests(unittest.TestCase):
    def test_request_uses_dedicated_agent_header_and_bounded_timeout(self):
        bridge = PhoneBridge("https://example.test/bridge", "test-secret", timeout=999)
        with patch("phone_bridge.urllib.request.urlopen", return_value=FakeResponse({"ok": True})) as open_url:
            self.assertEqual(bridge.request("poll"), {"ok": True})
        request = open_url.call_args.args[0]
        timeout = open_url.call_args.kwargs["timeout"]
        self.assertEqual(request.get_header("X-kxko-agent-key"), "test-secret")
        self.assertLessEqual(timeout, 30)
        self.assertNotIn("test-secret", repr(request.data))

    def test_invalid_endpoint_or_missing_secret_disables_bridge(self):
        self.assertFalse(PhoneBridge("http://example.test", "secret").enabled)
        self.assertFalse(PhoneBridge("https://example.test", "").enabled)
        self.assertIsNone(PhoneBridge("https://example.test", "").request("poll"))

    def test_oversized_request_is_rejected_before_network_call(self):
        bridge = PhoneBridge("https://example.test/bridge", "test-secret")
        with patch("phone_bridge.urllib.request.urlopen") as open_url:
            with self.assertRaises(PhoneBridgeError):
                bridge.request("message", body="x" * 300_000)
        open_url.assert_not_called()

    def test_invalid_backend_response_is_rejected(self):
        bridge = PhoneBridge("https://example.test/bridge", "test-secret")
        with patch("phone_bridge.urllib.request.urlopen", return_value=FakeResponse(["unexpected"])):
            with self.assertRaisesRegex(PhoneBridgeError, "invalid response"):
                bridge.request("poll")


if __name__ == "__main__":
    unittest.main()
