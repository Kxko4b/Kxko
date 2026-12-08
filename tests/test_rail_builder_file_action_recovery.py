"""Regression tests for deterministic Rail Builder file-action recovery."""

from kxko import recover_rail_builder_file_action

TARGET = "roblox_studio/KxkoRailBuilder.plugin.lua"


def test_incomplete_write_file_recovers_to_exact_source_read():
    action = {"type": "write_file", "path": TARGET}
    assert recover_rail_builder_file_action(action, True) == {
        "type": "read_file",
        "path": TARGET,
    }


def test_wrong_or_missing_read_path_recovers_to_owner_designated_source():
    action = {"type": "read_file", "path": r"roblox studio/KxkoRailBuilder.plugin.lua"}
    assert recover_rail_builder_file_action(action, True) == {
        "type": "read_file",
        "path": TARGET,
    }


def test_directory_discovery_does_not_repeat_during_feature_work():
    action = {"type": "list_external_files", "path": r"C:\Users\halea\Kxko\roblox_studio", "pattern": "*"}
    assert recover_rail_builder_file_action(action, True) == {
        "type": "read_file",
        "path": TARGET,
    }


def test_recovery_is_scoped_to_active_rail_builder_feature_work():
    action = {"type": "write_file", "path": TARGET}
    assert recover_rail_builder_file_action(action, False) is None


def test_cached_source_is_not_read_again_or_mutated_automatically():
    action = {"type": "write_file", "path": TARGET}
    context = {"previous_file_read": {"path": TARGET, "content": "local source"}}
    assert recover_rail_builder_file_action(action, True, context) is None
