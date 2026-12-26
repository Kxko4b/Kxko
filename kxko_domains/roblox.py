"""Roblox/Rail Builder policy, scenery builders and action evaluation."""

from __future__ import annotations

import json
import re

from .actions import action_failure_signature, action_result_payload



def rail_builder_plugin_visibility_issue(messages):
    """Recognise owner reports that the Rail Builder Studio plugin has disappeared."""
    if not messages:
        return False
    latest = messages[-1]
    if not isinstance(latest, (list, tuple)) or len(latest) < 4:
        return False
    body = re.sub(r"\s+", " ", str(latest[3] or "").strip().casefold())
    if not body:
        return False
    identifies_plugin = any(term in body for term in (
        "rail builder", "rail-builder", "railbuilder",
    ))
    if not identifies_plugin:
        return False

    visibility_phrases = (
        "not showing", "isn't showing", "isnt showing", "wasn't showing", "wasnt showing",
        "not appearing", "isn't appearing", "isnt appearing", "no longer appears",
        "no longer shows", "not visible", "isn't visible", "isnt visible",
        "disappeared", "vanished", "missing", "is gone", "was gone",
        "not loading", "isn't loading", "isnt loading", "won't load", "wont load",
        "not listed", "can't see", "cannot see", "can't find", "cannot find",
        "toolbar is gone", "toolbar disappeared", "button disappeared",
    )
    if any(phrase in body for phrase in visibility_phrases):
        return True

    # Accept a short status report such as "the Rail Builder plugin isn't there
    # anymore", including common typing errors in "showing".
    negative_state = re.search(
        r"\b(?:isn't|isnt|wasn't|wasnt|doesn't|doesnt|won't|wont|not|no longer)\b",
        body,
    )
    missing_state = re.search(
        r"\b(?:show\w*|shwo\w*|appear\w*|visible|load\w*|listed|there|available)\b",
        body,
    )
    return bool(negative_state and missing_state and any(
        term in body for term in ("plugin", "toolbar", "button")
    ))


def roblox_explorer_instance_index(explorer_snapshot):
    """Return exact game-relative Instance paths and classes from a successful Explorer result."""
    if not isinstance(explorer_snapshot, dict):
        return {}
    cached_scripts = explorer_snapshot.get("script_index")
    if isinstance(cached_scripts, dict):
        return {
            str(path): str(class_name)
            for path, class_name in cached_scripts.items()
            if isinstance(path, str) and isinstance(class_name, str)
        }
    payload = action_result_payload(explorer_snapshot.get("result"))
    if not isinstance(payload, dict) or payload.get("success") is not True:
        return {}
    index = {}

    def walk(node, depth=0):
        if depth > 12:
            return
        if isinstance(node, dict):
            path = node.get("path")
            if isinstance(path, str) and path.strip():
                raw_path = path.strip()
                normalized_path = (
                    "game" if raw_path == "game"
                    else raw_path if raw_path.startswith("game.")
                    else "game." + raw_path
                )
                index[normalized_path] = str(node.get("class_name") or "")
            children = node.get("children", [])
            if isinstance(children, list):
                for child in children:
                    walk(child, depth + 1)
        elif isinstance(node, list):
            for child in node:
                walk(child, depth + 1)

    walk(payload.get("tree"))
    return index


def roblox_verified_script_paths(explorer_snapshot):
    """List existing scripts from a successful Explorer snapshot, prioritising railway systems."""
    index = roblox_explorer_instance_index(explorer_snapshot)
    keywords = ("rail", "track", "train", "switch", "signal", "lever", "point", "bogie", "vehicle")
    paths = [
        path for path, class_name in index.items()
        if class_name in {"Script", "LocalScript", "ModuleScript"}
    ]
    return sorted(
        paths,
        key=lambda path: (
            -sum(1 for word in keywords if word in path.casefold()),
            path.casefold(),
        ),
    )


def roblox_action_evaluation(action, result):
    """Evaluate the actual Roblox bridge envelope instead of its JSON-string wrapper."""
    payload = action_result_payload(result)
    if payload is None or payload.get("success") is not True:
        detail = (
            payload.get("error", "The bridge returned no successful result.")
            if isinstance(payload, dict) else str(result)
        )
        detail_text = str(detail)
        if "Script not found at the requested Explorer path" in detail_text:
            next_direction = (
                "The requested script path does not exist. Stop all script creation/editing attempts for now. "
                "The very next Roblox Studio action MUST be explorer with root_path=game and max_depth=5. "
                "Use only exact paths and class names in the returned tree. Do not invent BR648_DrivingServer "
                "or any other script name, do not target the bridge/plugin, and do not add arbitrary movement "
                "mechanics. After inspecting the real game structure, identify a feature grounded in existing "
                "game objects and scripts."
            )
        elif "write_script requires arguments.source" in detail_text or "Script source must be a string" in detail_text:
            next_direction = (
                "The write_script request was malformed because complete script text was not supplied as a "
                "string in arguments.source. No code change occurred. Do not retry write_script and do not "
                "create a new script. First run explorer on game, then read an exact existing script path "
                "returned by that tree. Only propose write_script after you have the full existing source "
                "and a specific game-related reason to change it; include the entire updated source as a "
                "plain string in arguments.source (under 50 KB)."
            )
        else:
            next_direction = (
                "Diagnose this exact operation error. Do not repeat the failed operation unchanged. "
                "If the issue concerns a script path or source, stop editing and inspect the live game "
                "Explorer before selecting another action."
            )
        return {
            "assessment": "The Roblox Studio operation did not succeed: " + detail_text[:220],
            "usefulness": "low",
            "next_direction": next_direction,
        }

    operation = str(action.get("operation", "Studio operation"))
    if operation == "status":
        return {
            "assessment": "Roblox Studio status succeeded and the existing live place is reachable.",
            "usefulness": "medium",
            "next_direction": (
                "Inspect the existing place's Explorer hierarchy, then continue with a concrete "
                "game-development operation instead of repeating setup checks."
            ),
        }
    if operation == "explorer":
        return {
            "assessment": (
                "Successfully inspected the live Roblox Studio Explorer hierarchy. "
                "This was a read-only inspection; no game objects were changed."
            ),
            "usefulness": "medium",
            "next_direction": (
                "Use the inspected hierarchy to make the next concrete improvement in the existing game. "
                "Choose a suitable create_instance operation or inspect a relevant existing script; "
                "do not repeat successful status/Explorer checks or recommend plugin installation."
            ),
        }
    if operation == "create_instance":
        return {
            "assessment": (
                "Roblox Studio successfully created the requested instance in the existing live place."
            ),
            "usefulness": "high",
            "next_direction": (
                "Verify the new instance at its returned Explorer path, then use Output or a playtest "
                "to check the change before adding more."
            ),
        }
    if operation == "output":
        entries = payload.get("entries", [])
        plugin_http_warnings = [
            str(item.get("message", ""))
            for item in entries
            if isinstance(item, dict)
            and "HttpService permission denied" in str(item.get("message", ""))
        ]
        error_count = int(payload.get("errors", 0) or 0)
        warning_count = int(payload.get("warnings", 0) or 0)
        if plugin_http_warnings and error_count:
            return {
                "assessment": (
                    "Studio Output retrieval succeeded, but diagnostics contain "
                    + str(error_count) + " error(s), "
                    + str(warning_count) + " warning(s), including "
                    + str(len(plugin_http_warnings))
                    + " third-party plugin HttpService warning(s). The actual error is not identified "
                    "by the supplied excerpt and must not be assumed to be caused by that plugin."
                ),
                "usefulness": "low",
                "next_direction": (
                    "Retrieve or inspect the complete Output entries and isolate entries whose severity "
                    "is Enum.MessageType.MessageError. Ignore the repeated third-party HttpService "
                    "warnings. Fix only an error proven to originate from Place1, then re-run Output."
                ),
            }
        if plugin_http_warnings:
            return {
                "assessment": (
                    "Studio Output was retrieved, and the visible diagnostics include "
                    + str(len(plugin_http_warnings))
                    + " HttpService permission warning(s) from a third-party plugin; these do not "
                    "establish that Place1 itself is broken."
                ),
                "usefulness": "low",
                "next_direction": (
                    "Do not repeat Output polling or edit Place1 to fix this third-party plugin warning. "
                    "Continue with the actual Place1 Explorer hierarchy and existing game scripts."
                ),
            }
        if error_count or warning_count:
            return {
                "assessment": (
                    "Studio Output was retrieved and reports "
                    + str(error_count) + " error(s) and "
                    + str(warning_count) + " warning(s)."
                ),
                "usefulness": "low" if error_count else "medium",
                "next_direction": (
                    "Inspect the specific game-related Output entries and fix only errors attributable "
                    "to Place1. Ignore unrelated third-party plugin warnings."
                ),
            }
        return {
            "assessment": "Studio Output was retrieved and reports no errors or warnings.",
            "usefulness": "medium",
            "next_direction": "Continue with the next evidence-based improvement in the existing Place1 game.",
        }
    if operation == "read_script":
        return {
            "assessment": "Successfully read the requested script from the existing live Roblox place.",
            "usefulness": "medium",
            "next_direction": (
                "Use the inspected source to identify a specific improvement. Existing-script changes "
                "may use write_script directly; the active Place1 development goal already authorises this edit."
            ),
        }
    if operation == "write_script":
        return {
            "assessment": "Roblox Studio successfully updated the script in the live place.",
            "usefulness": "high",
            "next_direction": "Inspect Output and run a playtest to verify the script change.",
        }
    if operation == "playtest":
        try:
            error_count = int(payload.get("errors", 0) or 0)
        except (TypeError, ValueError):
            error_count = 0
        try:
            warning_count = int(payload.get("warnings", 0) or 0)
        except (TypeError, ValueError):
            warning_count = 0
        if error_count:
            return {
                "assessment": (
                    "The playtest operation returned, but Studio reported "
                    + str(error_count) + " error(s) and "
                    + str(warning_count) + " warning(s); the test is not verified as passing."
                ),
                "usefulness": "low",
                "next_direction": (
                    "Inspect the returned entries and identify the exact error-severity messages. "
                    "Ignore third-party plugin HttpService warnings unless the owner asks for plugin repair. "
                    "Fix only a confirmed Place1 game error, then run one new playtest to verify."
                ),
            }
        if payload.get("is_playing") is False:
            return {
                "assessment": (
                    "Studio returned the playtest diagnostics, but is_playing is false; "
                    "this result does not prove that a live playtest is currently running."
                ),
                "usefulness": "medium",
                "next_direction": (
                    "Check the exact playtest operation response and Studio state before claiming the game "
                    "was tested. Start or resume a playtest only through the supported Roblox Studio action."
                ),
            }
        return {
            "assessment": "The Roblox Studio playtest returned with no reported errors.",
            "usefulness": "medium",
            "next_direction": "Continue with the next concrete game-development improvement.",
        }
    if operation == "output":
        return {
            "assessment": "Studio Output was retrieved successfully.",
            "usefulness": "medium",
            "next_direction": (
                "Inspect only game-related error entries; ignore unrelated third-party plugin warnings."
            ),
        }
    return {
        "assessment": "Roblox Studio operation '" + operation + "' returned success.",
        "usefulness": "medium",
        "next_direction": "Continue with the next useful operation in the existing Roblox game.",
    }


def roblox_game_development_requested(messages, goals=None):
    """Recognise an explicit Roblox game-building task, separate from plugin maintenance."""
    # A concrete report that the Rail Builder plugin has disappeared takes
    # priority over the persistent Place1 goal until the plugin issue is resolved.
    if rail_builder_plugin_visibility_issue(messages):
        return False
    message_text = " ".join(
        str(row[3]) for row in (messages or [])
        if isinstance(row, (list, tuple)) and len(row) > 3
    ).casefold()
    goal_text = " ".join(
        str(goal[1]) for goal in (goals or [])
        if isinstance(goal, (list, tuple)) and len(goal) > 1
    ).casefold()

    game_request = (
        "roblox" in message_text
        and any(term in message_text for term in (
            "roblox game", "game development", "building the game",
            "build the game", "existing place", "game project",
        ))
        and any(term in message_text for term in (
            "resume", "continue", "build", "develop", "highest-priority",
            "highest priority", "active goal", "focus on",
        ))
    )
    if game_request:
        return True

    return (
        "roblox" in goal_text
        and any(term in goal_text for term in (
            "roblox game development", "game development in existing place",
            "build the roblox game",
        ))
        and not any(term in goal_text for term in (
            "rail builder", "localscript.rbxmx", "duplicate toolbar",
            "plugin repair", "repository sync", "github sync",
        ))
    )


def _scenery_part(name, position, size, material, color, shape="Block",
                  orientation=None, can_collide=False):
    properties = {
        "Anchored": True,
        "CanCollide": bool(can_collide),
        "CastShadow": True,
        "Material": material,
        "Color": color,
        "Shape": shape,
        "Position": [round(float(value), 2) for value in position],
        "Size": [round(float(value), 2) for value in size],
    }
    if orientation is not None:
        properties["Orientation"] = [round(float(value), 2) for value in orientation]
    return {"name": name, "properties": properties}


def build_roblox_scenery_groups():
    """Build textured, anchored tree, farm, crop and farmhouse geometry."""
    groups = []

    # Three tree belts frame the existing railway without placing geometry
    # directly on the known BR648 track centre-lines.
    tree_positions = [
        (-760, -150), (-730, -45), (-760, 65), (-720, 175), (-650, 255), (-600, 325),
        (-210, -535), (-105, -570), (5, -550), (115, -585), (225, -545), (320, -510),
        (660, 245), (745, 285), (835, 255), (925, 290), (1010, 235), (1080, 165),
    ]
    for index, (x, z) in enumerate(tree_positions, 1):
        crown = "#477B3F" if index % 2 else "#568B45"
        lighter = "#67984D" if index % 3 else "#739F55"
        parts = [
            _scenery_part("Trunk", (x, 6, z), (12, 1.8, 1.8), "Wood", "#765035",
                          "Cylinder", (0, 0, 90), True),
            _scenery_part("Canopy_Lower", (x, 13, z), (12, 12, 12), "LeafyGrass", crown, "Ball"),
            _scenery_part("Canopy_Upper", (x + 1.2, 18, z - 0.4), (9, 9, 9), "LeafyGrass", lighter, "Ball"),
            _scenery_part("Canopy_Side", (x - 3.2, 14, z + 1.5), (8, 8, 8), "Grass", crown, "Ball"),
        ]
        groups.append({"name": "Tree_{:02d}".format(index), "parts": parts})

    # Two cultivated plots: earthy textured beds with repeated green stalks
    # and naturally straw-coloured seed heads, never blue placeholder wheat.
    for field_index, center_x in enumerate((735, 825), 1):
        parts = [
            _scenery_part(
                "Soil_Bed", (center_x, 0.35, -85), (58, 0.7, 92),
                "Ground", "#684A32", "Block", None, True,
            )
        ]
        for row in range(6):
            plant_x = center_x - 22 + row * 8.8
            for column in range(8):
                plant_z = -123 + column * 10.5 + (row % 2) * 2.5
                plant_number = row * 8 + column + 1
                parts.append(_scenery_part(
                    "CropStem_{:02d}_{:02d}".format(row + 1, column + 1),
                    (plant_x, 2.0, plant_z), (2.8, 0.26, 0.26),
                    "Grass", "#4D7B37", "Cylinder", (0, 0, 90),
                ))
                parts.append(_scenery_part(
                    "SeedHead_{:02d}_{:02d}".format(row + 1, column + 1),
                    (plant_x + 0.1, 3.55, plant_z), (0.85, 1.45, 0.85),
                    "Grass", "#C2A04A" if plant_number % 3 else "#D0B05A", "Ball",
                ))
        groups.append({"name": "CropField_{:02d}".format(field_index), "parts": parts})

    # Farmhouse and barn use separate textured materials and visible framing.
    house_parts = [
        _scenery_part("Timber_Floor", (870, 0.75, -250), (38, 1.5, 30), "WoodPlanks", "#76563A", "Block", None, True),
        _scenery_part("Back_Wall", (870, 8, -264), (38, 15, 1.2), "WoodPlanks", "#D0B98E", "Block", None, True),
        _scenery_part("Front_Wall", (870, 8, -236), (38, 15, 1.2), "WoodPlanks", "#D0B98E", "Block", None, True),
        _scenery_part("Left_Wall", (851, 8, -250), (1.2, 15, 28), "WoodPlanks", "#C7AD80", "Block", None, True),
        _scenery_part("Right_Wall", (889, 8, -250), (1.2, 15, 28), "WoodPlanks", "#C7AD80", "Block", None, True),
        _scenery_part("Roof", (870, 16.4, -250), (43, 3, 34), "Slate", "#743F31", "Block", None, True),
        _scenery_part("Door", (870, 4.5, -235.2), (5, 9, 0.5), "Wood", "#543923", "Block", None, True),
        _scenery_part("Window_Left", (859, 9, -235.15), (5, 4, 0.35), "Glass", "#8FB9C5"),
        _scenery_part("Window_Right", (881, 9, -235.15), (5, 4, 0.35), "Glass", "#8FB9C5"),
        _scenery_part("Chimney", (882, 20, -258), (4, 8, 4), "Brick", "#874D3B", "Block", None, True),
    ]
    groups.append({"name": "Farmhouse", "parts": house_parts})

    barn_parts = [
        _scenery_part("Barn_Floor", (950, 0.7, -250), (32, 1.4, 26), "WoodPlanks", "#60462F", "Block", None, True),
        _scenery_part("Barn_Back", (950, 8, -262), (32, 14, 1), "WoodPlanks", "#A64E3A", "Block", None, True),
        _scenery_part("Barn_Front", (950, 8, -238), (32, 14, 1), "WoodPlanks", "#A64E3A", "Block", None, True),
        _scenery_part("Barn_Left", (934, 8, -250), (1, 14, 24), "WoodPlanks", "#A64E3A", "Block", None, True),
        _scenery_part("Barn_Right", (966, 8, -250), (1, 14, 24), "WoodPlanks", "#A64E3A", "Block", None, True),
        _scenery_part("Barn_Roof", (950, 15.5, -250), (36, 2.5, 30), "Slate", "#563C34", "Block", None, True),
        _scenery_part("Barn_Door", (950, 5, -237), (10, 10, 0.5), "Wood", "#5B3828", "Block", None, True),
    ]
    groups.append({"name": "Barn", "parts": barn_parts})

    # A low timber fence defines the farm boundary and keeps the fields legible.
    fence_parts = []
    for z in (-142, -25):
        for x in range(700, 1001, 25):
            fence_parts.append(_scenery_part(
                "Fence_Post", (x, 2.3, z), (0.9, 4.6, 0.9), "Wood", "#765035", "Block", None, True,
            ))
        for segment_start in (700, 800, 900):
            segment_center = segment_start + 50
            fence_parts.append(_scenery_part(
                "Fence_Rail_Lower", (segment_center, 1.4, z), (100, 0.65, 0.65),
                "Wood", "#8A6642", "Block", None, True,
            ))
            fence_parts.append(_scenery_part(
                "Fence_Rail_Upper", (segment_center, 3.1, z), (100, 0.65, 0.65),
                "Wood", "#8A6642", "Block", None, True,
            ))
    for x in (700, 1000):
        for z in range(-130, -30, 25):
            fence_parts.append(_scenery_part(
                "Fence_Post", (x, 2.3, z), (0.9, 4.6, 0.9), "Wood", "#765035", "Block", None, True,
            ))
        fence_parts.append(_scenery_part(
            "Fence_Rail_Lower", (x, 1.4, -85), (0.65, 0.65, 120), "Wood", "#8A6642", "Block", None, True,
        ))
        fence_parts.append(_scenery_part(
            "Fence_Rail_Upper", (x, 3.1, -85), (0.65, 0.65, 120), "Wood", "#8A6642", "Block", None, True,
        ))
    groups.append({"name": "Farm_Fence", "parts": fence_parts})

    return groups


def roblox_scenery_batch_action():
    groups = build_roblox_scenery_groups()
    arguments = {
        "name": "Kxko_Scenery",
        "parent_path": "game.Workspace",
        "groups": groups,
    }
    return {
        "type": "roblox_studio",
        "operation": "scenery_batch",
        "arguments": json.dumps(arguments, ensure_ascii=False, separators=(",", ":")),
    }


def rail_builder_phone_reply_block_reason(owner_rows, conversation_id, message_ids, body):
    """Stop unsupported Rail Builder success claims and unbound phone replies."""
    rows = [
        row for row in (owner_rows or [])
        if isinstance(row, (list, tuple)) and len(row) > 3
    ]
    if not rows:
        return "A Rail Builder reply needs the exact current owner message; none is attached to this task."
    latest = rows[-1]
    expected_message_id = str(latest[0] or "").strip()
    expected_conversation_id = str(latest[1] or "").strip()
    if not expected_message_id or not expected_conversation_id:
        return "The current owner message is missing its stable message or conversation ID."
    if conversation_id != expected_conversation_id:
        return "Use the conversation ID attached to the latest owner message."
    if expected_message_id not in set(message_ids or []):
        return "Include the exact latest owner message ID when replying about Rail Builder."

    reply_text = str(body or "").casefold()
    owner_text = str(latest[3] or "").casefold()

    visibility_claim = any(marker in reply_text for marker in (
        "installed and active",
        "successfully installed",
        "is now installed",
        "now installed",
        "is active in roblox studio",
        "toolbar is visible",
        "is now visible",
        "now appears in the plugins",
        "is showing in the plugins",
        "you can use the 'rail builder'",
        "successfully restored",
        "has been restored",
        "is working again",
        "is fixed",
    ))
    removal_claim = any(marker in reply_text for marker in (
        "track-builder plugin has been removed",
        "track builder plugin has been removed",
        "removed the conflicting track-builder",
        "removed the previous track-builder",
        "uninstalled the conflicting track-builder",
    ))

    owner_confirms_visible = (
        "rail builder" in owner_text
        and any(marker in owner_text for marker in (
            "i can see", "is visible", "toolbar is back", "it's back",
            "it is back", "is showing now", "appears now", "works now",
        ))
    )
    owner_confirms_removed = (
        ("track-builder" in owner_text or "track builder" in owner_text)
        and any(marker in owner_text for marker in ("removed", "deleted", "uninstalled"))
    )
    if visibility_claim and not owner_confirms_visible:
        return (
            "Do not report Rail Builder as installed, active, visible, restored or working: "
            "there is no live confirmation from the owner that its toolbar is visible."
        )
    if removal_claim and not owner_confirms_removed:
        return (
            "Do not claim the conflicting Track-Builder plugin was removed: "
            "there is no owner confirmation of that exact change."
        )
    return None


def roblox_plugin_repair_explicitly_paused(messages):
    """Detect owner cancellation of the stale Rail Builder visibility/integration subtask."""
    rows = [
        row for row in (messages or [])
        if isinstance(row, (list, tuple)) and len(row) > 3
    ]
    latest_text = str(rows[-1][3] or "").casefold() if rows else ""
    mentions_plugin_task = any(
        marker in latest_text for marker in ("rail builder", "rail-builder", "plugin", "roblox studio")
    )
    # The owner may cancel only the Studio integration/visibility investigation
    # while still asking Kxko to develop the Rail Builder plugin itself. Treat
    # that distinction as an explicit cancellation of the stale subtask.
    integration_stop = bool(
        re.search(
            r"\b(?:do not|don't|dont)\s+(?:continue|resume|work on)\b"
            r".{0,100}\b(?:the\s+)?roblox studio integration\b",
            latest_text,
        )
        or (
            re.search(r"\b(?:roblox studio integration|studio integration)\b", latest_text)
            and re.search(r"\b(?:already done|already complete|already completed|finished)\b", latest_text)
            and re.search(r"\b(?:do not|don't|dont|stop|no longer)\b", latest_text)
        )
    )
    # Only treat an imperative aimed at the repair task as a cancellation.
    # Substring checks for "stop" incorrectly classified "the plugin stopped
    # showing" as an instruction to stop the repair.
    repair_targets = r"(?:rail[\s-]*builder|plugin repair|plugin work|plugin task)"
    action_before_target = re.search(
        r"\b(?:stop|pause|cancel|hold off on|put on hold)\b"
        r".{0,80}\b" + repair_targets + r"\b",
        latest_text,
    )
    action_after_target = re.search(
        r"\b" + repair_targets
        + r"\b.{0,80}\b(?:stop working on|pause|cancel|put on hold)\b",
        latest_text,
    )
    refusal_before_target = re.search(
        r"\b(?:do not|don't|dont)\s+(?:continue|resume|repair|work on)\b"
        r".{0,80}\b" + repair_targets + r"\b",
        latest_text,
    )
    explicit_pause = mentions_plugin_task and bool(
        integration_stop or action_before_target or action_after_target or refusal_before_target
    )
    explicit_switch = any(marker in latest_text for marker in (
        "not rail builder", "not the rail builder", "not plugin repair",
        "focus on game development instead", "game development, not plugin",
        "do not repair the rail builder", "don't repair the rail builder",
    ))
    return bool(explicit_pause or explicit_switch)


def rail_builder_plugin_issue_from_message_history(message_bodies):
    """Return True/False for the latest Rail Builder issue state, or None if unknown."""
    issue_active = None
    for raw_body in message_bodies or []:
        body = str(raw_body or "").strip()
        if not body:
            continue
        row = (None, None, "message", body)
        if roblox_plugin_repair_explicitly_paused([row]):
            issue_active = False
        elif rail_builder_plugin_visibility_issue([row]):
            issue_active = True
    return issue_active


def filter_rail_builder_agent_tools(tools, has_owner_messages=False):
    """Legacy compatibility wrapper; task focus never removes registered tools."""
    return list(tools or [])


def filter_rail_builder_feature_agent_tools(tools, has_owner_messages=False):
    """Keep the full registered tool surface available during Rail Builder engineering.

    Task focus belongs in the instructions, not a tool allowlist. The agent may
    need the Studio bridge, shell/linter, Git, browser research or file tools to
    inspect consumers and verify a complete implementation. Host-side path,
    permission, validation and consequential-action checks remain authoritative.
    """
    return list(tools or [])


def refresh_rail_builder_feature_directive(previous_system, directive):
    """Replace the legacy narrow Rail Builder prompt in a resumed task session."""
    previous_system = str(previous_system or "")
    directive = str(directive or "")
    if not directive:
        return previous_system
    legacy_marker = "ACTIVE OWNER TASK — IMPLEMENT RAIL BUILDER FEATURES"
    current_marker = "ACTIVE OWNER TASK — DELIVER A COMPLETE, PRODUCTION-QUALITY RAIL BUILDER"
    if legacy_marker in previous_system:
        previous_system = previous_system.split(legacy_marker, 1)[0].rstrip()
        return previous_system + "\n\n" + directive.lstrip()
    if current_marker not in previous_system:
        return previous_system.rstrip() + "\n\n" + directive.lstrip()
    return previous_system


def rail_builder_repair_evident_in_saved_session(messages):
    """Recover a plugin-repair subtask from the saved tool transcript if inbox context is gone."""
    try:
        transcript = json.dumps(messages or [], ensure_ascii=False, default=str).casefold()
    except (TypeError, ValueError):
        transcript = str(messages or "").casefold()
    if "rail builder" not in transcript and "rail-builder" not in transcript:
        return False

    # Direct evidence of the missing-toolbar report survives inside prior
    # user payloads, even if the corresponding phone inbox row was acknowledged.
    reported_missing = any(marker in transcript for marker in (
        "not showing", "isn't showing", "isnt showing", "wasn't showing",
        "wasnt showing", "not visible", "disappeared", "no longer appears",
        "no longer shows", "toolbar is gone", "button disappeared",
    ))
    if reported_missing:
        return True

    # Migration path for the corrupted session: identify a real assistant
    # tool call, not merely the updater name mentioned in a system prompt.
    # This updater only reinstalls KxkoBridge. Its success cannot verify the
    # separate Rail Builder plugin.
    attempted_wrong_updater = False
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls", []) or []:
            if not isinstance(call, dict):
                continue
            function = call.get("function", {})
            if isinstance(function, dict) and str(function.get("name") or "").casefold() == "update_roblox_studio_plugin":
                attempted_wrong_updater = True
                break
        if attempted_wrong_updater:
            break
    wrong_updater_loop = (
        attempted_wrong_updater
        and any(marker in transcript for marker in (
            "rail builder", "rail-builder", "railbuilder",
        ))
        and any(marker in transcript for marker in (
            "already up to date",
            "kxkobridge",
            "track-builder plugin has been removed",
            "track builder plugin has been removed",
            "rail builder plugin is now installed and active",
            "rail builder toolbar is visible",
        ))
    )
    return bool(wrong_updater_loop)


def rail_builder_feature_development_goal(goals):
    """Distinguish Rail Builder feature implementation from obsolete Studio visibility repair."""
    text = " ".join(
        str(goal[1]) for goal in (goals or [])
        if isinstance(goal, (list, tuple)) and len(goal) > 1
    ).casefold()
    if not text:
        return False
    feature_markers = (
        "snap highlight", "parallel track", "settings panel",
        "signal snapping", "signaledge", "numeric input for ramp",
        "s-curve", "grass clearing", "railpiece",
    )
    return "rail builder" in text and sum(marker in text for marker in feature_markers) >= 2


def roblox_plugin_repair_requested(messages, goals=None):
    """Recognise a focused Rail Builder repair even while Place1 remains active."""
    if roblox_plugin_repair_explicitly_paused(messages):
        return False
    rows = [
        row for row in (messages or [])
        if isinstance(row, (list, tuple)) and len(row) > 3
    ]
    latest_text = str(rows[-1][3] or "").casefold() if rows else ""

    # Do this before checking the persistent game-development goal. Otherwise
    # "Roblox game development in existing Place1" masks a later report that
    # the separate Rail Builder Studio plugin has vanished.
    if rail_builder_plugin_visibility_issue(messages):
        return True

    # A persistent Rail Builder goal that enumerates implementation features is
    # development work, not the older Studio toolbar/visibility investigation.
    # Do not let the generic "rail builder" goal marker reclassify it as plugin
    # installation repair.
    if rail_builder_feature_development_goal(goals):
        return False

    if roblox_game_development_requested(messages, goals):
        return False

    message_text = " ".join(str(row[3]) for row in rows).casefold()
    goal_text = " ".join(
        str(goal[1]) for goal in (goals or [])
        if isinstance(goal, (list, tuple)) and len(goal) > 1
    ).casefold()

    scope_text = message_text + " " + goal_text
    return (
        ("roblox" in scope_text or "rail builder" in message_text)
        and any(marker in scope_text for marker in (
            "rail builder", "plugin repair", "plugin maintenance",
            "localscript.rbxmx", "raw.githubusercontent.com",
            "10366079803", "duplicate toolbar", "duplicate button",
            "toolbar button", "cannot create more than one button",
        ))
        and any(marker in scope_text for marker in (
            "localscript.rbxmx", "raw.githubusercontent.com", "10366079803",
            "duplicate", "toolbar", "rail builder", "plugin repair",
            "plugin maintenance",
        ))
    )


def roblox_game_development_action(messages, goals=None, context=None):
    """Choose a bounded live-Studio inspection when AI decision providers fail."""
    if not roblox_game_development_requested(messages, goals):
        return None

    context = context if isinstance(context, dict) else {}
    recent = set(str(item) for item in context.get("recent_actions", []) if isinstance(item, str))
    failed = set(str(item) for item in context.get("recently_failed_actions", []) if isinstance(item, str))

    def unseen(action):
        signature = json.dumps(action, sort_keys=True, ensure_ascii=False)
        return signature not in recent and action_failure_signature(action) not in failed

    previous = context.get("previous_roblox_explorer")
    if isinstance(previous, dict):
        payload = action_result_payload(previous.get("result"))
        tree = payload.get("tree") if isinstance(payload, dict) else None
        script_paths = []

        def walk(node, depth=0):
            if depth > 7 or len(script_paths) >= 100:
                return
            if isinstance(node, dict):
                class_name = str(node.get("class_name", ""))
                path = node.get("path")
                if class_name in {"Script", "LocalScript", "ModuleScript"} and isinstance(path, str):
                    script_path = path if path.startswith("game.") else "game." + path
                    if script_path not in script_paths:
                        script_paths.append(script_path)
                children = node.get("children", [])
                if isinstance(children, list):
                    for child in children:
                        walk(child, depth + 1)
            elif isinstance(node, list):
                for child in node:
                    walk(child, depth + 1)

        walk(tree)
        for script_path in script_paths:
            action = {
                "type": "roblox_studio",
                "operation": "read_script",
                "arguments": json.dumps({"path": script_path}, separators=(",", ":")),
            }
            if unseen(action):
                return action

    for root in (
        "game.ServerScriptService",
        "game.ReplicatedStorage",
        "game.StarterPlayer",
        "game.Workspace.CustomRailLayout",
        "game",
    ):
        action = {
            "type": "roblox_studio",
            "operation": "explorer",
            "arguments": json.dumps({"root_path": root, "max_depth": 5}, separators=(",", ":")),
        }
        if unseen(action):
            return action
    return None


def is_forced_roblox_recovery_action(action, recovered_from_malformed_model_output):
    """Allow only the deterministic read-only replacement past duplicate guards."""
    return bool(
        recovered_from_malformed_model_output
        and isinstance(action, dict)
        and action.get("type") == "roblox_studio"
        and action.get("operation") in {"explorer", "read_script"}
    )


def deduplicate_rail_builder_plugin_xml(xml_text):
    """Remove only an exact second copy of the Rail Builder LocalScript in its XML source."""
    import xml.etree.ElementTree as ET

    if not isinstance(xml_text, str) or not xml_text:
        raise ValueError("The cached plugin XML is empty.")
    root = ET.fromstring(xml_text)
    source_nodes = root.findall(".//ProtectedString[@name='Source']")
    if len(source_nodes) != 1:
        raise ValueError("Expected exactly one ProtectedString named Source.")
    parsed_source = source_nodes[0].text or ""
    marker = "-- Kxko Rail Builder v3"
    if parsed_source.count(marker) != 2:
        raise ValueError("The plugin source does not contain exactly two Rail Builder script copies.")
    first_at = parsed_source.find(marker)
    second_at = parsed_source.find(marker, first_at + len(marker))
    first_script = parsed_source[first_at:second_at]
    second_script = parsed_source[second_at:]
    if first_script.strip() != second_script.strip():
        raise ValueError("The two Rail Builder script copies differ; refusing an unsafe automatic edit.")

    # Preserve every byte of the XML outside the CDATA payload. ElementTree is
    # used to validate structure, not to serialize/reformat Studio metadata.
    source_pattern = re.compile(
        r'(<ProtectedString\b(?=[^>]*\bname=["\']Source["\'])[^>]*>)(.*?)(</ProtectedString>)',
        re.DOTALL,
    )
    matches = list(source_pattern.finditer(xml_text))
    if len(matches) != 1:
        raise ValueError("Could not isolate exactly one raw Source element.")
    match = matches[0]
    inner = match.group(2)
    cdata_open = inner.find("<![CDATA[")
    cdata_close = inner.rfind("]]>")
    if cdata_open < 0 or cdata_close < cdata_open + len("<![CDATA["):
        raise ValueError("Source is not stored as a single CDATA section; refusing to reformat XML.")
    cdata_start = cdata_open + len("<![CDATA[")
    if inner[cdata_close + 3:].strip():
        raise ValueError("Unexpected content after the Source CDATA section.")
    raw_source = inner[cdata_start:cdata_close]
    if raw_source != parsed_source:
        raise ValueError("Raw CDATA and parsed XML source differ; refusing the edit.")

    cleaned_source = raw_source[:second_at]
    if (
        cleaned_source.count(marker) != 1
        or cleaned_source.count('plugin:CreateToolbar("Kxko Rail Builder")') != 1
        or cleaned_source.count("toolbar:CreateButton(") != 1
    ):
        raise ValueError("The cleaned source failed its duplicate-count checks.")
    updated_inner = inner[:cdata_start] + cleaned_source + inner[cdata_close:]
    updated_xml = xml_text[:match.start(2)] + updated_inner + xml_text[match.end(2):]
    verified_root = ET.fromstring(updated_xml)
    verified_nodes = verified_root.findall(".//ProtectedString[@name='Source']")
    verified_source = verified_nodes[0].text or ""
    if (
        len(verified_nodes) != 1
        or verified_source.count(marker) != 1
        or verified_source.count('plugin:CreateToolbar("Kxko Rail Builder")') != 1
        or verified_source.count("toolbar:CreateButton(") != 1
    ):
        raise ValueError("Updated plugin XML failed structural or source verification.")
    return updated_xml


def recover_rail_builder_file_action(action, enabled, context=None):
    """Keep Rail Builder edits on the known source without converting failed edits into repeated reads.

    A first discovery/read is redirected to the exact managed source. Once that
    source is cached, a complete write_file is normalized to edit_file because
    the target already exists. Incomplete edits are left intact so validation
    reports the missing field instead of silently rereading the same file.
    """
    if not enabled or not isinstance(action, dict):
        return None

    kind = action.get("type")
    if kind not in {
        "write_file", "edit_file", "read_file",
        "list_external_files", "list_files",
    }:
        return None

    target = "roblox_studio/KxkoRailBuilder.plugin.lua"
    previous_read = (context or {}).get("previous_file_read")
    has_cached_source = (
        isinstance(previous_read, dict)
        and str(previous_read.get("path", "")).replace("\\", "/").casefold()
        == target.casefold()
        and isinstance(previous_read.get("content"), str)
        and bool(previous_read.get("content"))
        and not previous_read.get("truncated")
    )
    raw_path = action.get("path")
    normalized_path = (
        str(raw_path).replace("\\", "/").casefold()
        if isinstance(raw_path, str) else ""
    )
    content = action.get("content")

    if has_cached_source:
        if kind == "write_file":
            # The target already exists, so a well-formed write is an edit.
            # A missing content field must reach validation as an error; never
            # turn it into another successful read that makes no task progress.
            if isinstance(content, str) and content and normalized_path in {"", target.casefold()}:
                return {"type": "edit_file", "path": target, "content": content}
            if normalized_path == target.casefold() and not isinstance(content, str):
                return action
            return {"type": "invalid_rail_builder_target"}
        if kind == "edit_file":
            if normalized_path == target.casefold() and isinstance(content, str):
                return None
            return {"type": "invalid_rail_builder_target"}
        if kind == "read_file" and normalized_path == target.casefold():
            return None
        return {"type": "invalid_rail_builder_target"}

    # Before the exact source has been read, keep all file work scoped to it.
    if (
        kind == "read_file"
        and normalized_path == target.casefold()
    ):
        return None
    return {"type": "read_file", "path": target}
