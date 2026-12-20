import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kxko_runtime.cycle_workspace import CycleWorkspace


class CycleWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.workspace = self.repo / "workspace"
        self.workspace.mkdir()
        self.plugin = self.repo / "roblox_studio" / "KxkoRailBuilder.plugin.lua"
        self.plugin.parent.mkdir()
        self.plugin.write_text("-- original plugin\n", encoding="utf-8")

    def executor(self, name, arguments):
        path = Path(arguments["path"])
        if not path.is_absolute():
            path = self.workspace / path
        if name == "read_file":
            return {"success": True, "content": path.read_text(encoding="utf-8")}
        if name == "edit_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(arguments["content"], encoding="utf-8")
            return {"success": True, "path": str(path)}
        if name == "write_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                return {"success": False, "error": "already exists"}
            path.write_text(arguments["content"], encoding="utf-8")
            return {"success": True, "path": str(path)}
        raise AssertionError(name)

    def test_relative_repository_path_is_read_from_repo(self):
        cycle = CycleWorkspace("relative-repo-task", workspace_root=self.workspace, repo_root=self.repo)
        result = cycle.execute(self.executor, "read_file", {
            "path": "roblox_studio/KxkoRailBuilder.plugin.lua",
        })
        self.assertTrue(result["success"])
        self.assertEqual(result["content"], "-- original plugin\n")
        self.assertNotIn("repo:roblox_studio/KxkoRailBuilder.plugin.lua", cycle._files)
        self.assertFalse(cycle.files_root.exists(), "supporting reads must not create staged file copies")

    def test_cycle_control_paths_are_rejected_without_creating_nested_files(self):
        cycle = CycleWorkspace("guard-task", workspace_root=self.workspace, repo_root=self.repo)
        result = cycle.execute(self.executor, "write_file", {
            "path": "cycles/guard-task/files/repo/example.py",
            "content": "nested\n",
        })
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "cycle_control_path")
        self.assertFalse((cycle.root / "files" / "repo" / "cycles").exists())

    def test_staged_file_prefixes_are_rejected_without_nested_directories(self):
        cycle = CycleWorkspace("guard-prefix", workspace_root=self.workspace, repo_root=self.repo)
        for raw in (
            "workspace/cycles/guard-prefix/files/repo/example.py",
            "files/repo/workspace/roblox_studio/example.py",
            "files/workspace/example.py",
            "workspace/workspace/roblox_studio/example.py",
        ):
            result = cycle.execute(self.executor, "write_file", {
                "path": raw, "content": "nested\n",
            })
            self.assertFalse(result["success"], raw)
            self.assertEqual(result["error_type"], "cycle_control_path", raw)
        self.assertFalse((self.workspace / "workspace").exists())
        self.assertFalse((self.workspace / "files").exists())

    def test_workspace_prefixed_new_file_uses_canonical_workspace_location(self):
        cycle = CycleWorkspace("prefixed-path", workspace_root=self.workspace, repo_root=self.repo)
        result = cycle.execute(self.executor, "write_file", {
            "path": "workspace/roblox_studio/new_module.lua",
            "content": "return 1\n",
        })
        self.assertTrue(result["success"])
        expected = self.workspace / "roblox_studio" / "new_module.lua"
        self.assertIn("workspace:roblox_studio/new_module.lua", cycle._files)
        self.assertFalse((self.workspace / "workspace").exists())
        committed = cycle.finalize()
        self.assertTrue(committed["success"])
        self.assertEqual(expected.read_text(encoding="utf-8"), "return 1\n")

    def test_workspace_file_is_classified_as_workspace_not_repo(self):
        cycle = CycleWorkspace("workspace-key-task", workspace_root=self.workspace, repo_root=self.repo)
        target = self.workspace / "notes" / "plan.md"
        result = cycle.execute(self.executor, "write_file", {
            "path": "notes/plan.md", "content": "# plan\n",
        })
        self.assertTrue(result["success"])
        self.assertIn("workspace:notes/plan.md", cycle._files)
        record = cycle._files["workspace:notes/plan.md"]
        self.assertTrue((self.workspace / record["staged_path"]).is_file())
        committed = cycle.finalize()
        self.assertTrue(committed["success"])
        self.assertEqual(target.read_text(encoding="utf-8"), "# plan\n")

    def test_read_only_file_is_not_copied_back(self):
        cycle = CycleWorkspace("read-only-task", workspace_root=self.workspace, repo_root=self.repo)
        cycle.execute(self.executor, "read_file", {"path": str(self.plugin)})
        result = cycle.finalize()
        self.assertTrue(result["success"])
        self.assertEqual(result["copied_back"], [])
        self.assertEqual(self.plugin.read_text(encoding="utf-8"), "-- original plugin\n")
        self.assertFalse(cycle.files_root.exists(), "read-only tasks must not create a files tree")

    def test_single_deliverable_allows_supporting_reads_but_blocks_second_file_edit(self):
        second = self.repo / "roblox_studio" / "support.lua"
        second.write_text("-- support source\n", encoding="utf-8")
        cycle = CycleWorkspace(
            "single-output-task",
            workspace_root=self.workspace,
            repo_root=self.repo,
            max_mutated_files=1,
        )
        self.assertTrue(cycle.execute(self.executor, "read_file", {
            "path": str(self.plugin),
        })["success"])
        self.assertTrue(cycle.execute(self.executor, "read_file", {
            "path": str(second),
        })["success"])

        first_edit = cycle.execute(self.executor, "edit_file", {
            "path": str(self.plugin),
            "content": "-- improved plugin\n",
        })
        second_edit = cycle.execute(self.executor, "edit_file", {
            "path": str(second),
            "content": "-- changed support source\n",
        })
        self.assertTrue(first_edit["success"])
        self.assertFalse(second_edit["success"])
        self.assertEqual(second_edit["error_type"], "single_deliverable_limit")
        self.assertEqual(second_edit["allowed_mutated_files"], 1)

        result = cycle.finalize()
        self.assertTrue(result["success"])
        self.assertEqual(result["copied_back"], [str(self.plugin)])
        self.assertEqual(self.plugin.read_text(encoding="utf-8"), "-- improved plugin\n")
        self.assertEqual(second.read_text(encoding="utf-8"), "-- support source\n")

    def test_single_deliverable_limit_persists_across_cycle_resume(self):
        first = CycleWorkspace(
            "single-output-resume",
            workspace_root=self.workspace,
            repo_root=self.repo,
            max_mutated_files=1,
        )
        first.execute(self.executor, "read_file", {"path": str(self.plugin)})
        first.execute(self.executor, "edit_file", {
            "path": str(self.plugin),
            "content": "-- first result\n",
        })

        resumed = CycleWorkspace(
            "single-output-resume",
            workspace_root=self.workspace,
            repo_root=self.repo,
            max_mutated_files=1,
        )
        second = self.repo / "roblox_studio" / "second.lua"
        second.write_text("-- second original\n", encoding="utf-8")
        resumed.execute(self.executor, "read_file", {"path": str(second)})
        blocked = resumed.execute(self.executor, "edit_file", {
            "path": str(second),
            "content": "-- second changed\n",
        })
        self.assertFalse(blocked["success"])
        self.assertEqual(blocked["error_type"], "single_deliverable_limit")

    def test_unchanged_edit_is_rejected_instead_of_claimed_as_progress(self):
        cycle = CycleWorkspace(
            "unchanged-edit-task",
            workspace_root=self.workspace,
            repo_root=self.repo,
            max_mutated_files=1,
        )
        original = self.plugin.read_text(encoding="utf-8")
        cycle.execute(self.executor, "read_file", {"path": str(self.plugin)})
        result = cycle.execute(self.executor, "edit_file", {
            "path": str(self.plugin),
            "content": original,
        })
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "unchanged_file_edit")
        self.assertEqual(self.plugin.read_text(encoding="utf-8"), original)
        committed = cycle.finalize()
        self.assertTrue(committed["success"])
        self.assertEqual(committed["copied_back"], [])

    def test_existing_repository_file_is_staged_then_copied_back(self):
        cycle = CycleWorkspace("rail-builder-task", workspace_root=self.workspace, repo_root=self.repo)
        read = cycle.execute(self.executor, "read_file", {"path": str(self.plugin)})
        self.assertTrue(read["success"])
        edited = cycle.execute(self.executor, "edit_file", {
            "path": str(self.plugin), "content": "-- improved plugin\n",
        })
        self.assertTrue(edited["success"])
        self.assertEqual(self.plugin.read_text(encoding="utf-8"), "-- original plugin\n")
        staged = next(iter(cycle._files.values()))["staged_path"]
        self.assertTrue((self.workspace / staged).is_file())

        result = cycle.finalize()
        self.assertTrue(result["success"])
        self.assertEqual(self.plugin.read_text(encoding="utf-8"), "-- improved plugin\n")
        self.assertTrue((cycle.backups_root / "roblox_studio" / self.plugin.name).is_file())
        self.assertTrue(cycle.observations_path.is_file())

    def test_repeat_read_uses_one_task_cache_without_creating_source_copies(self):
        cycle = CycleWorkspace("read-cache-task", workspace_root=self.workspace, repo_root=self.repo)
        calls = {"count": 0}

        def counting_executor(name, arguments):
            calls["count"] += 1
            return self.executor(name, arguments)

        first = cycle.execute(counting_executor, "read_file", {"path": str(self.plugin)})
        second = cycle.execute(counting_executor, "read_file", {"path": str(self.plugin)})
        self.assertTrue(first["success"])
        self.assertTrue(second["success"])
        self.assertTrue(second.get("cached_observation"))
        self.assertEqual(second.get("source"), "cycle_read_cache")
        self.assertEqual(second["content"], first["content"])
        self.assertEqual(calls["count"], 1)
        self.assertFalse(cycle.files_root.exists())
        self.assertTrue(cycle.cache_path.is_file())

    def test_source_change_does_not_replace_staged_copy(self):
        cycle = CycleWorkspace("read-conflict-task", workspace_root=self.workspace, repo_root=self.repo)
        cycle.execute(self.executor, "read_file", {"path": str(self.plugin)})
        cycle.execute(self.executor, "edit_file", {
            "path": str(self.plugin),
            "content": "-- staged owner work\\n",
        })
        staged = self.workspace / next(iter(cycle._files.values()))["staged_path"]
        self.assertTrue(staged.is_file())
        self.plugin.write_text("-- external change\\n", encoding="utf-8")
        result = cycle.execute(self.executor, "read_file", {"path": str(self.plugin)})
        self.assertFalse(result["success"])
        self.assertEqual(staged.read_text(encoding="utf-8"), "-- staged owner work\\n")

    def test_supporting_file_read_cache_persists_without_staging_the_file(self):
        first_cycle = CycleWorkspace("file-read-cache-resume", workspace_root=self.workspace, repo_root=self.repo)
        calls = {"count": 0}

        def counting_executor(name, arguments):
            calls["count"] += 1
            return self.executor(name, arguments)

        first = first_cycle.execute(
            counting_executor, "read_file", {"path": str(self.plugin)}
        )
        resumed_cycle = CycleWorkspace(
            "file-read-cache-resume", workspace_root=self.workspace, repo_root=self.repo
        )
        second = resumed_cycle.execute(
            counting_executor, "read_file", {"path": str(self.plugin)}
        )
        self.assertEqual(first["content"], second["content"])
        self.assertTrue(second["cached_observation"])
        self.assertEqual(second["source"], "cycle_read_cache")
        self.assertEqual(calls["count"], 1)
        self.assertFalse(resumed_cycle.files_root.exists())

    def test_read_only_research_is_cached_across_model_resume(self):
        first_cycle = CycleWorkspace("research-cache-task", workspace_root=self.workspace, repo_root=self.repo)
        calls = {"count": 0}

        def executor(name, arguments):
            calls["count"] += 1
            return {"success": True, "matches": ["already found"]}

        args = {
            "name": "workspace.search_text",
            "arguments": {"query": "rail builder plugin"},
        }
        first = first_cycle.execute(executor, "invoke_capability", args)
        resumed_cycle = CycleWorkspace("research-cache-task", workspace_root=self.workspace, repo_root=self.repo)
        second = resumed_cycle.execute(executor, "invoke_capability", args)
        self.assertTrue(first["success"])
        self.assertTrue(second["cached_observation"])
        self.assertEqual(calls["count"], 1)

    def test_successful_mutation_invalidates_read_only_cache(self):
        cycle = CycleWorkspace("research-invalidation-task", workspace_root=self.workspace, repo_root=self.repo)
        calls = {"count": 0}

        def executor(name, arguments):
            calls["count"] += 1
            return {"success": True, "matches": [calls["count"]]}

        args = {
            "name": "workspace.search_text",
            "arguments": {"query": "rail builder plugin"},
        }
        cycle.execute(executor, "invoke_capability", args)
        cycle.execute(executor, "run_shell", {"shell": "python", "command": "print('changed')"})
        refreshed = cycle.execute(executor, "invoke_capability", args)
        self.assertNotIn("cached_observation", refreshed)
        self.assertEqual(calls["count"], 3)

    def test_resumed_model_reuses_staged_deliverable_but_not_supporting_reads(self):
        first = CycleWorkspace("same-task", workspace_root=self.workspace, repo_root=self.repo)
        first.execute(self.executor, "read_file", {"path": str(self.plugin)})
        self.assertFalse(first._files)
        first.execute(self.executor, "edit_file", {
            "path": str(self.plugin),
            "content": "-- improved staged result\\n",
        })
        second = CycleWorkspace("same-task", workspace_root=self.workspace, repo_root=self.repo)
        self.assertEqual(second.root, first.root)
        self.assertIn("repo:roblox_studio/KxkoRailBuilder.plugin.lua", second._files)
        self.assertEqual(len(second._files), 1)

    def test_original_changed_during_task_is_not_overwritten(self):
        cycle = CycleWorkspace("conflict-task", workspace_root=self.workspace, repo_root=self.repo)
        cycle.execute(self.executor, "read_file", {"path": str(self.plugin)})
        cycle.execute(self.executor, "edit_file", {
            "path": str(self.plugin), "content": "-- staged edit\n",
        })
        self.plugin.write_text("-- concurrent owner edit\n", encoding="utf-8")
        result = cycle.finalize()
        self.assertFalse(result["success"])
        self.assertEqual(result["copied_back"], [])
        self.assertEqual(self.plugin.read_text(encoding="utf-8"), "-- concurrent owner edit\n")
        self.assertTrue((self.workspace / next(iter(cycle._files.values()))["staged_path"]).is_file())

    def test_new_file_is_staged_and_committed_only_at_finalize(self):
        cycle = CycleWorkspace("new-file-task", workspace_root=self.workspace, repo_root=self.repo)
        target = self.workspace / "generated" / "module.py"
        result = cycle.execute(self.executor, "write_file", {
            "path": str(target), "content": "VALUE = 42\n",
        })
        self.assertTrue(result["success"])
        self.assertFalse(target.exists())
        committed = cycle.finalize()
        self.assertTrue(committed["success"])
        self.assertEqual(target.read_text(encoding="utf-8"), "VALUE = 42\n")

    def _implementation_cycle(self, task_text="Update the Rail Builder plugin"):
        return CycleWorkspace(
            "implementation-guard",
            workspace_root=self.workspace,
            repo_root=self.repo,
            implementation_task=True,
            task_text=task_text,
        )

    def test_numbered_version_of_existing_file_is_blocked(self):
        cycle = self._implementation_cycle()
        target = self.repo / "roblox_studio" / "KxkoRailBuilder_v25.plugin.lua"
        result = cycle.execute(self.executor, "write_file", {
            "path": str(target), "content": "-- v25 copy\n",
        })
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "duplicate_deliverable")
        self.assertEqual(Path(result["canonical_path"]), self.plugin.resolve())
        self.assertFalse((self.workspace / next(iter(cycle._files), "missing")).exists())

    def test_auxiliary_notes_and_verification_files_are_blocked(self):
        cycle = self._implementation_cycle()
        for name in (
            "KxkoRailBuilder_notes1.txt",
            "KxkoRailBuilder_V20_VERIFICATION.md",
            "KxkoRailBuilder_checklist.md",
            "KxkoRailBuilder.plugin.lua.new",
        ):
            result = cycle.execute(self.executor, "write_file", {
                "path": str(self.repo / "roblox_studio" / name),
                "content": "Feature list only.\n",
            })
            self.assertFalse(result["success"], name)
            self.assertIn(
                result["error_type"],
                {"duplicate_deliverable", "auxiliary_artifact_not_deliverable"},
                name,
            )
        self.assertEqual(cycle._files, {})
        self.assertFalse(cycle.files_root.exists())

    def test_owner_explicitly_requested_document_is_allowed(self):
        cycle = self._implementation_cycle(
            "Write KxkoRailBuilder_notes1.txt with the test results."
        )
        target = self.repo / "roblox_studio" / "KxkoRailBuilder_notes1.txt"
        result = cycle.execute(self.executor, "write_file", {
            "path": str(target), "content": "real results\n",
        })
        self.assertTrue(result["success"])
        committed = cycle.finalize()
        self.assertTrue(committed["success"])
        self.assertEqual(target.read_text(encoding="utf-8"), "real results\n")

    def test_renamed_identical_copy_is_blocked(self):
        support = self.repo / "roblox_studio" / "support.lua"
        support.write_text("local VALUE = 42\nreturn VALUE\n", encoding="utf-8")
        cycle = self._implementation_cycle()
        target = self.repo / "roblox_studio" / "renamed.lua"
        result = cycle.execute(self.executor, "write_file", {
            "path": str(target), "content": support.read_text(encoding="utf-8"),
        })
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "duplicate_file_content")
        self.assertEqual(Path(result["canonical_path"]), support.resolve())

    def test_creative_task_blocks_unrelated_project_files(self):
        cycle = CycleWorkspace(
            "story-scope",
            workspace_root=self.workspace,
            repo_root=self.repo,
            max_mutated_files=1,
            implementation_task=True,
            creative_deliverable=True,
            task_text=(
                "Write me a german story about two boys in school. "
                "It shouldn't have to do anything with trains."
            ),
        )
        for relative in (
            "Kxko-brief/gradle.properties",
            "diagrams/index.html",
            "Kxkfun/index.html",
        ):
            target = self.repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            result = cycle.execute(self.executor, "write_file", {
                "path": str(target), "content": "unrelated project change\n",
            })
            self.assertFalse(result["success"], relative)
            self.assertEqual(result["error_type"], "task_scope_mismatch", relative)
            self.assertFalse(target.exists(), relative)

        story = self.workspace / "stories" / "german_story_hale_russian_crush.md"
        result = cycle.execute(self.executor, "write_file", {
            "path": str(story), "content": "Es war einmal in einer Schule...\n",
        })
        self.assertTrue(result["success"])
        self.assertEqual(len(cycle._files), 1)

    def test_creative_deliverable_allows_any_workspace_document_path(self):
        cycle = CycleWorkspace(
            "story-path", workspace_root=self.workspace, repo_root=self.repo,
            max_mutated_files=1, implementation_task=True,
            creative_deliverable=True, task_text="Write me a short adventure.",
        )
        # The filename does not need a literal "story"/"novel" token when the
        # document lives under the task workspace.
        deliverable = self.workspace / "creative_output" / "chapter_one.md"
        result = cycle.execute(self.executor, "write_file", {
            "path": str(deliverable), "content": "Chapter one.\n",
        })
        self.assertTrue(result["success"])
        # Source/config files stay blocked even when their path says "story".
        source = self.repo / "story_engine" / "main.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        blocked = cycle.execute(self.executor, "write_file", {
            "path": str(source), "content": "print('no')\n",
        })
        self.assertFalse(blocked["success"])
        self.assertEqual(blocked["error_type"], "task_scope_mismatch")

    def test_creative_finalize_skips_legacy_unrelated_staged_files(self):
        cycle = CycleWorkspace(
            "story-legacy",
            workspace_root=self.workspace,
            repo_root=self.repo,
            max_mutated_files=1,
            implementation_task=True,
            creative_deliverable=True,
            task_text="Write me a story.",
        )
        unrelated = self.repo / "Kxko-brief" / "gradle.properties"
        unrelated.parent.mkdir(parents=True, exist_ok=True)
        unrelated.write_text("old-original\n", encoding="utf-8")
        staged_rel = "cycles/story-legacy/files/repo/Kxko-brief/gradle.properties"
        staged = self.workspace / staged_rel
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_text("unrelated staged edit\n", encoding="utf-8")
        cycle._files["repo:Kxko-brief/gradle.properties"] = {
            "original_path": str(unrelated.resolve()),
            "staged_path": staged_rel,
            "original_existed": True,
            "original_sha256": cycle._sha256(unrelated),
            "staged_sha256": cycle._sha256(staged),
        }
        story = self.workspace / "stories" / "story.md"
        result = cycle.execute(self.executor, "write_file", {
            "path": str(story), "content": "A real story.\n",
        })
        self.assertTrue(result["success"])
        finalized = cycle.finalize()
        self.assertTrue(finalized["success"])
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "old-original\n")
        self.assertEqual(story.read_text(encoding="utf-8"), "A real story.\n")

    def test_research_task_can_still_write_documents(self):
        cycle = CycleWorkspace(
            "research-notes",
            workspace_root=self.workspace,
            repo_root=self.repo,
            implementation_task=False,
            task_text="Research railway signalling and write notes.",
        )
        target = self.repo / "roblox_studio" / "KxkoRailBuilder_notes1.txt"
        result = cycle.execute(self.executor, "write_file", {
            "path": str(target), "content": "research notes\n",
        })
        self.assertTrue(result["success"])


if __name__ == "__main__":
    unittest.main()
