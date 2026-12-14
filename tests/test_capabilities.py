import unittest

from kxko_runtime.capabilities import CapabilityRegistry


class Tool:
    def __init__(self, name, description, parameters):
        self.name = name
        self.description = description
        self.parameters = parameters


class CapabilityRegistryTests(unittest.TestCase):
    def setUp(self):
        self.registry = CapabilityRegistry()

    def test_discovery_filters_by_query_and_category(self):
        self.registry.register(
            name="desktop.inspect",
            category="Desktop",
            description="Inspect the active application window.",
            parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            handler=lambda _args: {"success": True},
        )
        self.registry.register(
            name="roblox.health",
            category="Roblox Studio",
            description="Check the connected Studio plugin.",
            parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            handler=lambda _args: {"success": True},
        )

        result = self.registry.discover(query="plugin", category="Roblox")
        self.assertEqual(result["total_available"], 2)
        # With a query, category is a ranking preference: the Roblox
        # capability ranks first, while cross-category alias matches
        # (e.g. desktop tools supporting plugin work) are still included.
        self.assertEqual(result["capabilities"][0]["name"], "roblox.health")
        self.assertEqual(result["matched"], 2)
        # Without a query, category is a hard filter.
        category_only = self.registry.discover(category="Roblox")
        self.assertEqual(category_only["matched"], 1)
        self.assertEqual(category_only["capabilities"][0]["name"], "roblox.health")

    def test_discovery_accepts_underscored_roblox_category_alias(self):
        self.registry.register(
            name="roblox_studio",
            category="Roblox Studio",
            description="Create scenery with the scenery_batch operation.",
            parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            handler=lambda _args: {"success": True},
        )
        result = self.registry.discover(query="scenery", category="roblox_studio")
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["capabilities"][0]["name"], "roblox_studio")

    def test_invocation_validates_required_and_unknown_fields(self):
        self.registry.register(
            name="applications.focus",
            category="Applications",
            description="Focus a running application by its visible process name.",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string", "maxLength": 80}},
                "required": ["name"],
                "additionalProperties": False,
            },
            handler=lambda args: {"focused": args["name"]},
        )

        self.assertEqual(self.registry.invoke("applications.focus", {"name": "Roblox"})["focused"], "Roblox")
        self.assertFalse(self.registry.invoke("applications.focus", {})["success"])
        self.assertFalse(self.registry.invoke("applications.focus", {"name": "Roblox", "pid": 123})["success"])

    def test_unknown_capability_is_not_reflected_or_imported(self):
        result = self.registry.invoke("os.remove", {"path": "important.txt"})
        self.assertFalse(result["success"])
        self.assertEqual(result["error_type"], "unknown_capability")

    def test_action_tools_can_be_registered_as_searchable_capabilities(self):
        calls = []
        tool = Tool(
            "list_files",
            "List files in the active workspace.",
            {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        )
        self.registry.register_action_tools(
            [tool],
            lambda name, arguments: calls.append((name, arguments)) or ["README.md"],
        )

        result = self.registry.invoke("list_files", {})
        self.assertEqual(result, ["README.md"])
        self.assertEqual(calls, [("list_files", {})])
        self.assertEqual(self.registry.discover(category="Files")["matched"], 1)

    def test_duplicate_names_are_rejected(self):
        definition = {
            "name": "desktop.inspect",
            "category": "Desktop",
            "description": "Inspect the desktop.",
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            "handler": lambda _args: None,
        }
        self.registry.register(**definition)
        with self.assertRaises(ValueError):
            self.registry.register(**definition)


    def test_unregister_removes_capability_and_allows_reregistration(self):
        definition = {
            "name": "desktop.inspect",
            "category": "Desktop",
            "description": "Inspect the active application window.",
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            "handler": lambda _args: {"success": True},
        }
        self.registry.register(**definition)
        self.assertEqual(len(self.registry), 1)

        self.assertTrue(self.registry.unregister("desktop.inspect"))
        self.assertEqual(len(self.registry), 0)
        self.assertEqual(self.registry.discover(query="desktop.inspect")["matched"], 0)
        self.assertFalse(self.registry.invoke("desktop.inspect", {})["success"])

        # A second removal is a no-op, and the freed name can be registered
        # again (the self-authored tool replacement path).
        self.assertFalse(self.registry.unregister("desktop.inspect"))
        self.registry.register(**definition)
        self.assertEqual(len(self.registry), 1)
        self.assertTrue(self.registry.invoke("desktop.inspect", {})["success"])


if __name__ == "__main__":
    unittest.main()
