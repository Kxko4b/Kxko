import unittest

import desktop_integrations


class DesktopIntegrationValidationTests(unittest.TestCase):
    def test_unknown_provider_is_rejected_before_network_access(self):
        with self.assertRaises(ValueError):
            desktop_integrations.test_connection("not-a-provider", "not-a-token")

    def test_empty_token_is_rejected(self):
        with self.assertRaises(ValueError):
            desktop_integrations.test_connection("github", "")

    def test_google_client_id_must_be_a_desktop_oauth_id(self):
        with self.assertRaises(ValueError):
            desktop_integrations.configure_google_client("not-a-google-client-id", "")

    def test_google_scope_set_is_read_only_for_workspace_data(self):
        scopes = set(desktop_integrations.GOOGLE_SCOPES)
        self.assertIn("https://www.googleapis.com/auth/gmail.readonly", scopes)
        self.assertIn("https://www.googleapis.com/auth/drive.readonly", scopes)
        self.assertIn("https://www.googleapis.com/auth/calendar.readonly", scopes)
        self.assertFalse(any(scope.endswith((".modify", ".send", ".compose")) for scope in scopes))

    def test_unconnected_integrations_do_not_make_network_calls(self):
        self.assertFalse(desktop_integrations.github_account()["success"])
        self.assertFalse(desktop_integrations.list_supabase_projects()["success"])

    def test_secure_json_decode_without_payload_is_empty(self):
        self.assertEqual(desktop_integrations._decode_secure_json(None), {})


if __name__ == "__main__":
    unittest.main()
