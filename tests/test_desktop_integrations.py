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

    def test_read_only_sql_accepts_a_select_query(self):
        query = desktop_integrations.validate_read_only_sql(
            "SELECT id, name FROM public.projects ORDER BY created_at DESC"
        )
        self.assertTrue(query.startswith("SELECT"))

    def test_read_only_sql_accepts_a_read_only_cte(self):
        query = desktop_integrations.validate_read_only_sql(
            "WITH recent AS (SELECT id FROM public.projects) SELECT * FROM recent"
        )
        self.assertTrue(query.startswith("WITH"))

    def test_read_only_sql_rejects_mutations(self):
        for query in (
            "UPDATE public.projects SET name = 'x'",
            "DELETE FROM public.projects",
            "DROP TABLE public.projects",
            "INSERT INTO public.projects(id) VALUES (1)",
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                desktop_integrations.validate_read_only_sql(query)

    def test_read_only_sql_rejects_multiple_statements_comments_and_side_effect_functions(self):
        for query in (
            "SELECT 1; DROP TABLE public.projects",
            "SELECT 1; ;",
            "SELECT 1 -- comment",
            "SELECT pg_sleep(30)",
            "SELECT pg_terminate_backend(123)",
            "SELECT dblink_exec('connection', 'DROP TABLE public.projects')",
            "SELECT pg_notify('channel', 'message')",
            "SELECT pg_advisory_lock(123)",
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                desktop_integrations.validate_read_only_sql(query)

    def test_amazon_media_rejects_unknown_action_without_touching_other_sessions(self):
        from phone_control_media import control_amazon_music
        result = control_amazon_music("launch_another_app")
        self.assertFalse(result["ok"])
        self.assertIn("Unsupported", result["message"])

    def test_secure_json_decode_without_payload_is_empty(self):
        self.assertEqual(desktop_integrations._decode_secure_json(None), {})


if __name__ == "__main__":
    unittest.main()
