import json
import unittest

from kxko_runtime.agent import (
    ActionToolAdapter,
    ContinuousToolAgent,
    ToolSpec,
)


class RobloxToolContractTests(unittest.TestCase):
    def make_adapter(self, validated=None, executed=None):
        validated = validated if validated is not None else []
        executed = executed if executed is not None else []
        adapter = ActionToolAdapter(
            action_fields={"roblox_studio": {"operation", "arguments"}},
            validate_action=lambda action: validated.append(action),
            execute_action=lambda action: executed.append(action) or {"success": True},
        )
        return adapter, validated, executed

    def test_roblox_operation_schema_excludes_execute(self):
        adapter, _, _ = self.make_adapter()
        spec = next(tool for tool in adapter.tools if tool.name == "roblox_studio")
        operation = spec.parameters["properties"]["operation"]

        self.assertIn("scenery_batch", operation["enum"])
        self.assertIn("status", operation["enum"])
        self.assertNotIn("execute", operation["enum"])
        self.assertIn("arbitrary Lua/code execution", spec.description)

    def test_execute_operation_is_rejected_without_dispatch(self):
        adapter, validated, executed = self.make_adapter()

        result = adapter.execute(
            "roblox_studio",
            {
                "operation": "execute",
                "arguments": {
                    "code": "arbitrary code",
                    "parent_path": "game.Workspace",
                },
            },
        )

        self.assertIs(result["success"], False)
        self.assertEqual(result["error_type"], "unsupported_operation")
        self.assertIn("Do not retry execute", result["error"])
        self.assertEqual(validated, [])
        self.assertEqual(executed, [])

    def test_scenery_batch_nested_root_alias_is_normalized(self):
        adapter, validated, executed = self.make_adapter()
        args = {
            "name": "RuralScenery",
            "parent_path": "game.Workspace.Kxko_Scenery",
            "groups": [{"name": "TreeLine", "parts": []}],
        }

        result = adapter.execute(
            "roblox_studio",
            {"operation": "scenery_batch", "arguments": args},
        )

        self.assertIs(result["success"], True)
        self.assertEqual(len(validated), 1)
        normalized = json.loads(validated[0]["arguments"])
        self.assertEqual(normalized["name"], "Kxko_Scenery")
        self.assertEqual(normalized["parent_path"], "game.Workspace")
        self.assertEqual(normalized["groups"], args["groups"])
        self.assertEqual(len(executed), 1)

    def test_scenery_batch_alias_is_normalized_from_json_string_too(self):
        adapter, validated, _ = self.make_adapter()
        args = {
            "name": "RuralScenery",
            "parent_path": "game.Workspace.Kxko_Scenery",
            "groups": [{"name": "Farm", "parts": []}],
        }

        adapter.execute(
            "roblox_studio",
            {"operation": "scenery_batch", "arguments": json.dumps(args)},
        )

        normalized = json.loads(validated[0]["arguments"])
        self.assertEqual(normalized["name"], "Kxko_Scenery")
        self.assertEqual(normalized["parent_path"], "game.Workspace")

    def test_scenery_batch_payload_envelopes_are_unwrapped(self):
        adapter, validated, executed = self.make_adapter()
        args = {
            "operation": "scenery_batch",
            "payload": {
                "name": "VillageScenery",
                "parent_path": "game.Workspace.Kxko_Scenery",
                "groups": [{"name": "Village", "parts": []}],
            },
        }

        result = adapter.execute(
            "roblox_studio",
            {"operation": "scenery_batch", "arguments": args},
        )

        self.assertIs(result["success"], True)
        normalized = json.loads(validated[0]["arguments"])
        self.assertEqual(set(normalized), {"name", "parent_path", "groups"})
        self.assertEqual(normalized["name"], "Kxko_Scenery")
        self.assertEqual(normalized["parent_path"], "game.Workspace")
        self.assertEqual(normalized["groups"], args["payload"]["groups"])
        self.assertEqual(len(executed), 1)

    def test_unsupported_execute_attempts_share_one_failure_signature(self):
        spec = ToolSpec(
            name="roblox_studio",
            description="Roblox Studio",
            parameters={"type": "object"},
        )
        agent = ContinuousToolAgent(
            transport=lambda *_args, **_kwargs: {},
            tools=[spec],
            execute_tool=lambda *_args, **_kwargs: {
                "success": False,
                "error_type": "unsupported_operation",
                "error": "execute is unsupported",
            },
        )

        for code in ("first payload", "different payload", "third payload"):
            agent._execute_one({
                "id": code,
                "name": "roblox_studio",
                "arguments": {
                    "operation": "execute",
                    "arguments": {"code": code, "parent_path": "game.Workspace"},
                },
            })

        self.assertEqual(len(agent._failure_counts), 1)
        self.assertEqual(next(iter(agent._failure_counts.values())), 3)


if __name__ == "__main__":
    unittest.main()
