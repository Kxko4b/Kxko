import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import browser_tools
import kxko


class Request:
    def __init__(self, url="https://public.example/path", method="GET", headers=None, redirected=False):
        self.url = url
        self.method = method
        self.headers = headers or {}
        self.redirected_from = object() if redirected else None

    def is_navigation_request(self):
        return True


class BrowserSecurityTests(unittest.TestCase):
    def test_blocks_local_special_and_non_public_addresses(self):
        blocked = (
            "file:///C:/secret.txt",
            "http://localhost/",
            "http://service.local/",
            "http://service.localhost/",
            "http://127.0.0.1/",
            "http://10.0.0.2/",
            "http://169.254.169.254/",
            "http://[::1]/",
            "http://[fc00::1]/",
            "https://user:pass@example.com/",
            "https://example.com:99999/",
        )
        for url in blocked:
            with self.subTest(url=url), self.assertRaises(ValueError):
                browser_tools.validate_url(url)

    def test_dns_rejects_mixed_public_and_private_answers(self):
        answers = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 443)),
        ]
        with patch.object(browser_tools.socket, "getaddrinfo", return_value=answers):
            with self.assertRaisesRegex(ValueError, "non-public"):
                browser_tools.validate_url("https://mixed.example/")

    def test_validates_public_dns_results(self):
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with patch.object(browser_tools.socket, "getaddrinfo", return_value=answers):
            self.assertEqual(browser_tools.validate_url("https://public.example/"), "https://public.example/")

    def test_upstream_connection_uses_a_validated_ip_not_a_second_hostname_lookup(self):
        address = ("93.184.216.34", 443)
        fake_socket = type("Socket", (), {"settimeout": lambda self, value: None, "connect": lambda self, target: setattr(self, "target", target)})()
        with patch.object(browser_tools, "resolve_public_addresses", return_value=[(socket.AF_INET, address)]), \
             patch.object(browser_tools.socket, "socket", return_value=fake_socket) as socket_factory:
            result = browser_tools._connect_to_validated_url("https://public.example/")
        self.assertIs(result, fake_socket)
        self.assertEqual(fake_socket.target, address)
        socket_factory.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM)

    def test_request_guard_blocks_auth_cookies_and_non_read_methods(self):
        state = {"count": 0}
        with patch.object(browser_tools, "validate_url", side_effect=lambda url: url):
            for request in (
                Request(method="POST"),
                Request(headers={"cookie": "session=abc"}),
                Request(headers={"authorization": "Bearer abc"}),
            ):
                with self.subTest(request=request.method, headers=request.headers), self.assertRaises(ValueError):
                    browser_tools._validate_browser_request(request, state, 5)

    def test_redirect_guard_rejects_redirect_over_limit(self):
        state = {"count": 0}
        with patch.object(browser_tools, "validate_url", side_effect=lambda url: url):
            browser_tools._validate_browser_request(Request(redirected=True), state, 1)
            with self.assertRaisesRegex(ValueError, "redirect limit"):
                browser_tools._validate_browser_request(Request(redirected=True), state, 1)
        self.assertEqual(state["count"], 2)

    def test_proxy_enforces_request_and_response_byte_budgets(self):
        server = browser_tools._BoundedProxyServer(("127.0.0.1", 0), 10, 2)
        try:
            self.assertTrue(server.reserve_request())
            self.assertTrue(server.reserve_request())
            self.assertFalse(server.reserve_request())
            self.assertEqual(server.reserve_response_bytes(6), (6, True))
            self.assertEqual(server.reserve_response_bytes(8), (4, False))
            self.assertEqual(server.reserve_response_bytes(1), (0, False))
        finally:
            server.server_close()

    def test_live_proxy_rejects_loopback_targets_before_connecting(self):
        with browser_tools.bounded_browser_proxy(1024, 5) as proxy_url:
            port = int(proxy_url.rsplit(":", 1)[1])
            with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
                client.sendall(b"GET http://127.0.0.1:9/private HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                response = client.recv(512)
        self.assertIn(b"403 Network Request Blocked", response)

    def test_config_defaults_keep_browser_limits_bounded(self):
        # Do not let a developer's real config.json change the test defaults.
        with tempfile.TemporaryDirectory() as directory:
            config = kxko.load_config(Path(directory) / "missing-config.json")
        browser = kxko.browser_settings(config)
        self.assertEqual(browser["max_response_bytes"], 2000000)
        self.assertLessEqual(browser["max_requests_per_action"], 500)
        self.assertFalse(config.get("browser", {}).get("javascript_enabled", False))


if __name__ == "__main__":
    unittest.main()
