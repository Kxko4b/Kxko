import tempfile
import unittest
from pathlib import Path

from kxko_runtime.capabilities import CapabilityRegistry
from kxko_runtime.tool_forge import SelfAuthoredToolForge


GOOD_CODE = """
def main(arguments):
    return {"echo": arguments.get("value", ""), "doubled": arguments.get("value", "") * 2}
"""


class SelfAuthoredToolForgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.directory = root / "kxko_tools"
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.forge = SelfAuthoredToolForge(self.directory, self.workspace)

    def tearDown(self):
        self.temp.cleanup()

    def test_create_persists_and_invokes_tool(self):
        result = self.forge.create(
            name="echo_pair",
            description="Echo a value and its double.",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            code=GOOD_CODE,
            test_arguments={"value": "ab"},
        )
        self.assertTrue(result["success"])
        self.assertTrue(result["smoke_test"]["success"])
        self.assertEqual(result["smoke_test"]["result"]["echo"], "ab")
        self.assertEqual(result["smoke_test"]["result"]["doubled"], "abab")
        self.assertTrue((self.directory / "tool_echo_pair.py").exists())

        reloaded = SelfAuthoredToolForge(self.directory, self.workspace)
        self.assertEqual([item["name"] for item in reloaded.list_tools()], ["echo_pair"])
        invoked = reloaded.invoke("echo_pair", {"value": "x"})
        self.assertTrue(invoked["success"])
        self.assertEqual(invoked["result"]["doubled"], "xx")

    def test_tool_registers_as_capability(self):
        self.forge.create(
            name="echo_pair",
            description="Echo.",
            code=GOOD_CODE,
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
        )
        registry = CapabilityRegistry()
        self.assertEqual(self.forge.register(registry), 1)
        result = registry.invoke("custom.echo_pair", {"value": "ok"})
        self.assertTrue(result["success"])
        self.assertEqual(result["result"]["echo"], "ok")

    def test_bare_property_map_is_wrapped_into_an_object_schema(self):
        # Exact shape a live model used: argument map without the type wrapper.
        result = self.forge.create(
            name="list_python_files",
            description="List Python files.",
            parameters={
                "directory": {
                    "type": "string",
                    "description": "Directory to search",
                    "default": ".",
                    "required": False,
                }
            },
            code="def main(arguments):\n    return {'directory': arguments.get('directory', '.')}\n",
            test_arguments={"directory": "."},
        )
        self.assertTrue(result["success"])
        self.assertTrue(result["smoke_test"]["success"])
        stored = self.forge.list_tools()[0]
        self.assertEqual(stored["parameters"]["type"], "object")
        self.assertIn("directory", stored["parameters"]["properties"])
        self.assertFalse(stored["parameters"]["additionalProperties"])

    def test_per_property_required_flags_and_open_schemas_are_normalised(self):
        self.forge.create(
            name="needs_directory",
            description="Needs a directory.",
            parameters={
                "type": "object",
                "properties": {
                    "directory": {"type": "string", "required": True},
                },
                "additionalProperties": True,
            },
            code="def main(arguments):\n    return arguments\n",
        )
        stored = self.forge.list_tools()[0]
        self.assertEqual(stored["parameters"]["required"], ["directory"])
        self.assertFalse(stored["parameters"]["additionalProperties"])
        self.assertNotIn("required", stored["parameters"]["properties"]["directory"])

    def test_json_string_schema_is_accepted(self):
        self.forge.create(
            name="json_schema_tool",
            description="Schema supplied as a string.",
            parameters=(
                '{"type": "object", "properties": {"value": {"type": "string"}},'
                ' "required": ["value"]}'
            ),
            code="def main(arguments):\n    return arguments\n",
        )
        self.assertEqual(self.forge.list_tools()[0]["parameters"]["required"], ["value"])

    def test_non_object_schema_error_is_actionable(self):
        with self.assertRaises(ValueError) as caught:
            self.forge.create(
                name="wrong_shape",
                description="Wrong schema type.",
                parameters={"type": "array", "items": {"type": "string"}},
                code="def main(arguments):\n    return {}\n",
            )
        self.assertIn("parameters.type must be 'object'", str(caught.exception))
        self.assertIn('"properties"', str(caught.exception))

    def test_invalid_name_and_missing_main_are_rejected(self):
        with self.assertRaises(ValueError):
            self.forge.create(name="Bad-Name", description="Bad.", code=GOOD_CODE)
        with self.assertRaises(ValueError):
            self.forge.create(
                name="no_main",
                description="Missing entry point.",
                code="def other(arguments):\n    return {}\n",
            )
        with self.assertRaises(ValueError):
            self.forge.create(name="run_shell", description="Reserved.", code=GOOD_CODE)

    def test_overwrite_requires_explicit_flag(self):
        self.forge.create(name="echo_pair", description="Echo.", code=GOOD_CODE)
        with self.assertRaises(ValueError):
            self.forge.create(name="echo_pair", description="Replacement.", code=GOOD_CODE)
        replaced = self.forge.create(
            name="echo_pair",
            description="Replacement.",
            code=GOOD_CODE,
            overwrite=True,
        )
        self.assertTrue(replaced["replaced"])

    def test_failing_tool_reports_real_error(self):
        self.forge.create(
            name="explode",
            description="Always fails.",
            code="def main(arguments):\n    raise RuntimeError('boom')\n",
        )
        result = self.forge.invoke("explode", {})
        self.assertFalse(result["success"])
        self.assertIn("boom", result["error"])

    def test_delete_removes_metadata_and_script(self):
        self.forge.create(name="echo_pair", description="Echo.", code=GOOD_CODE)
        result = self.forge.delete("echo_pair")
        self.assertTrue(result["success"])
        self.assertEqual(self.forge.list_tools(), [])
        self.assertFalse((self.directory / "tool_echo_pair.py").exists())


    def test_corrupt_index_is_preserved_before_overwrite(self):
        self.forge.create(name="echo_pair", description="Echo.", code=GOOD_CODE)
        corrupt = "{not valid json!!!"
        (self.directory / "tools.json").write_text(corrupt, encoding="utf-8")

        reloaded = SelfAuthoredToolForge(self.directory, self.workspace)
        self.assertEqual(reloaded.list_tools(), [])

        backups = sorted(self.directory.glob("tools.json.corrupt-*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), corrupt)

        # A later create overwrites the corrupt index but must not lose the backup,
        # and re-reading the same corrupt content must not duplicate it.
        reloaded.list_tools()
        self.assertEqual(len(list(self.directory.glob("tools.json.corrupt-*.bak"))), 1)
        reloaded.create(name="fresh_tool", description="Fresh.", code=GOOD_CODE)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), corrupt)
        self.assertEqual([t["name"] for t in reloaded.list_tools()], ["fresh_tool"])


if __name__ == "__main__":
    unittest.main()
