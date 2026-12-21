"""Regression tests for read-only external directory discovery."""
import ast
import json
import os
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "kxko.py"


DOMAIN_SOURCES = sorted((ROOT / "kxko_domains").glob("*.py"))


def load_functions(*names, extra_globals=None):
    remaining = set(names)
    nodes = []
    for source in [SOURCE, *DOMAIN_SOURCES]:
        if not remaining:
            break
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in tree.body:
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name in remaining
            ):
                nodes.append(node)
                remaining.discard(node.name)
    if remaining:
        raise AssertionError(f"Missing functions: {remaining}")
    namespace = {"__builtins__": __builtins__}
    namespace.update(extra_globals or {})
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace


class ExternalListingPolicyTests(unittest.TestCase):
    def test_missing_external_directory_is_resolved_without_filesystem_error(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            workspace = root / "workspace"
            workspace.mkdir()
            missing = root / "ProgramData" / "Roblox" / "Plugins"
            namespace = load_functions(
                "external_path_target",
                extra_globals={
                    "os": os,
                    "Path": Path,
                    "WORKSPACE": workspace,
                    "normalize_workspace_path": lambda value: Path(value),
                },
            )
            target = namespace["external_path_target"]({
                "type": "list_external_files",
                "path": str(missing),
            })
            self.assertEqual(target, missing.resolve())
            self.assertFalse(target.exists())

    def test_workspace_listing_does_not_become_external_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            workspace.mkdir()
            namespace = load_functions(
                "external_path_target",
                extra_globals={
                    "os": os,
                    "Path": Path,
                    "WORKSPACE": workspace,
                    "normalize_workspace_path": lambda value: Path(value),
                },
            )
            self.assertIsNone(namespace["external_path_target"]({
                "type": "list_external_files",
                "path": str(workspace / "Plugins"),
            }))

    def test_preflight_has_no_owner_approval_queue(self):
        source = SOURCE.read_text(encoding="utf-8")
        self.assertNotIn("_v2_queue_owner_approval(\n", source)
        self.assertIn('if kind == "list_external_files":', source)

    def test_not_found_listing_envelope_is_not_a_failed_action(self):
        namespace = load_functions(
            "_action_payload_failed",
            "action_result_failed",
            extra_globals={"json": json},
        )
        result = json.dumps({
            "success": True,
            "status": "not_found",
            "entries": [],
            "message": "Directory does not exist. Choose an existing location.",
        })
        self.assertFalse(namespace["action_result_failed"](result))


if __name__ == "__main__":
    unittest.main()
