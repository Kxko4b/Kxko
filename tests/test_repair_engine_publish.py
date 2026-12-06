import subprocess
import tempfile
import unittest
from pathlib import Path

from kxko_repair_engine import _configure_git_identity, _verify_remote_main


class RepairPublishTests(unittest.TestCase):
    def run_git(self, args, cwd):
        result = subprocess.run(
            ["git", *args], cwd=cwd, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        return result.stdout.strip()

    def test_missing_identity_is_configured_for_repair_commit(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            self.run_git(["init"], repo)
            _configure_git_identity(repo)
            self.assertEqual(
                self.run_git(["config", "--get", "user.name"], repo),
                "Kxko Recovery Supervisor",
            )
            self.assertEqual(
                self.run_git(["config", "--get", "user.email"], repo),
                "kxko-recovery@users.noreply.github.com",
            )

    def test_push_verification_requires_exact_remote_main_sha(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bare = root / "remote.git"
            repo = root / "repo"
            bare.mkdir()
            repo.mkdir()
            self.run_git(["init", "--bare", str(bare)], root)
            self.run_git(["init", "-b", "main"], repo)
            _configure_git_identity(repo)
            (repo / "README.md").write_text("repair test\n", encoding="utf-8")
            self.run_git(["add", "README.md"], repo)
            self.run_git(["commit", "-m", "initial"], repo)
            self.run_git(["remote", "add", "origin", str(bare)], repo)
            self.run_git(["push", "-u", "origin", "main"], repo)
            self.assertEqual(
                _verify_remote_main(repo),
                self.run_git(["rev-parse", "HEAD"], repo),
            )


if __name__ == "__main__":
    unittest.main()
