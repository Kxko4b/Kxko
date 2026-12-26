import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import kxko


class ConfigurationIntegrationTests(unittest.TestCase):
    def test_legacy_config_gets_safe_defaults_without_rewriting_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config.json"
            original = {
                "provider": "ollama", "model": "qwen2.5:3b",
                "endpoint": "http://localhost:11434", "max_tokens": 900,
            }
            path.write_text(json.dumps(original), encoding="utf-8")
            before = path.read_bytes()
            config = kxko.load_config(path)
            self.assertEqual(config["max_tokens"], 900)
            self.assertEqual(config["memory"]["max_events"], 10000)
            self.assertEqual(config["browser"]["max_response_bytes"], 2000000)
            self.assertEqual(config["execution_limits"]["max_cycles_per_run"], kxko.DEFAULT_EXECUTION_LIMITS["max_cycles_per_run"])
            self.assertEqual(path.read_bytes(), before)

    def test_config_rejects_remote_provider_endpoint_and_unbounded_values(self):
        cases = [
            {"provider": "cloud"},
            {"endpoint": "http://example.com:11434"},
            {"max_tokens": 999999},
            {"memory": {"max_events": 1000000}},
            {"browser": {"max_response_bytes": 999999999}},
        ]
        base = {"provider": "ollama", "model": "local", "endpoint": "http://localhost:11434"}
        for updates in cases:
            with self.subTest(updates=updates), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "config.json"
                path.write_text(json.dumps({**base, **updates}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    kxko.load_config(path)

    def test_application_startup_path_initializes_database_and_keeps_ollama(self):
        with tempfile.TemporaryDirectory() as temp:
            config = {
                "provider": "ollama", "model": "qwen2.5:3b", "cycle_interval": 0,
                "execution_limits": dict(kxko.DEFAULT_EXECUTION_LIMITS),
                "memory": dict(kxko.DEFAULT_MEMORY_SETTINGS),
                "browser": dict(kxko.DEFAULT_BROWSER_SETTINGS),
            }
            output = io.StringIO()
            with patch.object(kxko, "DB", Path(temp) / "startup.db"), \
                 patch.object(kxko, "CONFIG", config), \
                 patch.object(kxko.argparse.ArgumentParser, "parse_args", return_value=argparse.Namespace(loop=False, cycles=0)), \
                 patch.object(kxko, "autonomous_cycle", return_value=True) as cycle, \
                 contextlib.redirect_stdout(output):
                kxko.main()
                self.assertEqual(kxko.get_goals(), [])
                with kxko.database_connection() as con:
                    self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(cycle.call_count, 1)
            self.assertIn("Provider: ollama", output.getvalue())

    def test_local_ollama_request_round_trips_json(self):
        class InventoryResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"models": []}).encode("utf-8")

        class ChatResponse:
            status = 200

            def read(self):
                return json.dumps({
                    "message": {"content": json.dumps({"ready": True})}
                }).encode("utf-8")

        class FakeConnection:
            requests = []

            def __init__(self, host, port, timeout=None):
                self.host = host
                self.port = port

            def request(self, method, path, body=None, headers=None):
                self.requests.append((method, path, json.loads(body.decode("utf-8"))))

            def getresponse(self):
                return ChatResponse()

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            config = kxko.load_config(Path(directory) / "missing-config.json")
        provider = kxko.AIProvider(config)
        FakeConnection.requests = []
        with patch("kxko.urllib.request.urlopen", return_value=InventoryResponse()):
            with patch("kxko.http.client.HTTPConnection", FakeConnection):
                self.assertEqual(
                    provider.generate_json("system", {"ping": "local"}),
                    {"ready": True},
                )
        self.assertTrue(FakeConnection.requests)
        self.assertEqual(FakeConnection.requests[0][1], "/api/chat")
        self.assertEqual(provider.provider, "ollama")



if __name__ == "__main__":
    unittest.main()

