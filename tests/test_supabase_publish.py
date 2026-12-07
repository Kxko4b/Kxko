import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kxko_repair_engine import (
    RepairRejected,
    _supabase_publish_targets,
    publish_supabase_changes,
)


class SupabasePublishTests(unittest.TestCase):
    def test_targets_identify_functions_and_migrations(self):
        targets = _supabase_publish_targets([
            "supabase/functions/kxko-agent-v2/index.ts",
            "supabase/functions/kxko-agent-v2/pricing_test.ts",
            "supabase/functions/kxko-ai-assist/index.ts",
            "supabase/migrations/20261201000000_add_table.sql",
            "kxko.py",
        ])
        self.assertEqual(targets["functions"], ["kxko-agent-v2", "kxko-ai-assist"])
        self.assertEqual(
            targets["migrations"],
            ["supabase/migrations/20261201000000_add_table.sql"],
        )

    def test_non_supabase_changes_are_not_deployed(self):
        with tempfile.TemporaryDirectory() as temp:
            result = publish_supabase_changes(Path(temp), ["kxko.py"], env={})
        self.assertFalse(result["attempted"])
        self.assertFalse(result["deployed"])
        self.assertIn("No Supabase", result["reason"])

    def test_missing_credentials_are_reported_without_running_commands(self):
        calls = []
        with tempfile.TemporaryDirectory() as temp:
            result = publish_supabase_changes(
                Path(temp),
                ["supabase/functions/kxko-agent-v2/index.ts"],
                env={},
                runner=lambda *args: calls.append(args) or "",
            )
        self.assertFalse(result["attempted"])
        self.assertFalse(result["deployed"])
        self.assertIn("SUPABASE_ACCESS_TOKEN", result["reason"])
        self.assertEqual(calls, [])

    def test_deploys_migrations_and_functions_when_configured(self):
        calls = []
        env = {
            "SUPABASE_ACCESS_TOKEN": "token-value",
            "SUPABASE_PROJECT_ID": "project-ref",
            "SUPABASE_DB_PASSWORD": "db-password",
        }

        def runner(args, cwd, timeout, command_env):
            calls.append((args, command_env.get("SUPABASE_ACCESS_TOKEN")))
            return "ok"

        with tempfile.TemporaryDirectory() as temp, patch(
            "kxko_repair_engine.shutil.which", return_value="/usr/bin/supabase"
        ):
            result = publish_supabase_changes(
                Path(temp),
                [
                    "supabase/functions/kxko-agent-v2/index.ts",
                    "supabase/migrations/20261201000000_add_table.sql",
                ],
                env=env,
                runner=runner,
            )

        self.assertTrue(result["attempted"])
        self.assertTrue(result["deployed"])
        self.assertEqual([step["status"] for step in result["steps"]], ["succeeded", "succeeded"])
        self.assertEqual(calls[0][1], "token-value")
        self.assertIn("db", calls[0][0])
        self.assertIn("kxko-agent-v2", calls[1][0])

    @unittest.skipIf(os.name == "nt", "POSIX shell stub")
    def test_cli_is_located_from_the_supplied_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            bin_dir = Path(temp) / "bin"
            bin_dir.mkdir()
            cli = bin_dir / "supabase"
            cli.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$ARGS_LOG"\n')
            cli.chmod(cli.stat().st_mode | stat.S_IEXEC)
            log = Path(temp) / "args.log"
            env = {
                "PATH": str(bin_dir),
                "SUPABASE_ACCESS_TOKEN": "token-value",
                "SUPABASE_PROJECT_ID": "project-ref",
                "ARGS_LOG": str(log),
            }

            result = publish_supabase_changes(
                Path(temp),
                ["supabase/functions/kxko-agent-v2/index.ts"],
                env=env,
            )

            self.assertTrue(result["deployed"])
            self.assertIn("functions deploy kxko-agent-v2", log.read_text())

    def test_migration_without_db_password_is_reported_as_not_deployed(self):
        env = {
            "SUPABASE_ACCESS_TOKEN": "token-value",
            "SUPABASE_PROJECT_ID": "project-ref",
        }

        with tempfile.TemporaryDirectory() as temp, patch(
            "kxko_repair_engine.shutil.which", return_value="/usr/bin/supabase"
        ):
            result = publish_supabase_changes(
                Path(temp),
                ["supabase/migrations/20261201000000_add_table.sql"],
                env=env,
                runner=lambda *args: "",
            )

        self.assertTrue(result["attempted"])
        self.assertFalse(result["deployed"])
        self.assertEqual(result["steps"][0]["status"], "skipped")
        self.assertIn("not deployed", result["reason"])

    def test_failure_redacts_credentials(self):
        env = {
            "SUPABASE_ACCESS_TOKEN": "token-value",
            "SUPABASE_PROJECT_ID": "project-ref",
            "SUPABASE_DB_PASSWORD": "db-password",
        }

        def runner(*args):
            raise RepairRejected("failed with db-password and token-value")

        with tempfile.TemporaryDirectory() as temp, patch(
            "kxko_repair_engine.shutil.which", return_value="/usr/bin/supabase"
        ):
            result = publish_supabase_changes(
                Path(temp),
                ["supabase/migrations/20261201000000_add_table.sql"],
                env=env,
                runner=runner,
            )

        self.assertTrue(result["attempted"])
        self.assertFalse(result["deployed"])
        error = result["steps"][0]["error"]
        self.assertNotIn("db-password", error)
        self.assertNotIn("token-value", error)


if __name__ == "__main__":
    unittest.main()
