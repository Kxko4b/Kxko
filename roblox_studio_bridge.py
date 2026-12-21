"""Authenticated localhost bridge between Kxko and the Roblox Studio plugin.

The HTTP server binds only to 127.0.0.1. Studio commands are queued in-process;
the plugin must poll and explicitly return each result. No eval/loadstring endpoint.
"""
from __future__ import annotations

import json
import math
import os
import queue
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from lua_check import lua_check_error


MAX_BODY = 8_000_000
MAX_SCENERY_PARTS = 10000
PLUGIN_PROTOCOL_VERSION = "2026.12.15.1"
ALLOWED_OPERATIONS = {
    "status", "explorer", "read_script", "create_instance", "scenery_batch",
    "write_script", "update_instance", "delete_instance", "output", "playtest",
}
ALLOWED_CLASSES = {
    # Geometry and model containers
    "Part", "MeshPart", "WedgePart", "CornerWedgePart", "TrussPart",
    "Seat", "VehicleSeat", "SpawnLocation", "Model", "Folder", "Configuration",
    # Scripts, values and interaction
    "Script", "LocalScript", "ModuleScript", "StringValue", "BoolValue",
    "IntValue", "NumberValue", "Vector3Value", "Vector2Value", "CFrameValue",
    "Color3Value", "ObjectValue", "ProximityPrompt", "ClickDetector",
    "RemoteEvent", "RemoteFunction",
    # Appearance and effects
    "Decal", "Texture", "SurfaceAppearance", "SpecialMesh", "PointLight",
    "SpotLight", "SurfaceLight", "ParticleEmitter", "Beam", "Trail", "Sound",
    "Animation",
    # Joints and physics
    "Attachment", "WeldConstraint", "Motor6D", "HingeConstraint",
    "BallSocketConstraint", "SpringConstraint", "RopeConstraint", "RodConstraint",
    "PrismaticConstraint", "CylindricalConstraint", "UniversalConstraint",
    "NoCollisionConstraint", "AlignPosition", "AlignOrientation", "VectorForce",
    "LinearVelocity", "AngularVelocity", "Torque",
    # UI
    "BillboardGui", "SurfaceGui", "ScreenGui", "Frame", "ScrollingFrame",
    "TextLabel", "TextButton", "TextBox", "ImageLabel", "ImageButton",
    "UIListLayout", "UIGridLayout", "UIPageLayout", "UIPadding",
    "UIAspectRatioConstraint", "UIScale", "UICorner", "UIStroke", "UIGradient",
}

SCENERY_SHAPES = {"Block", "Ball", "Cylinder"}
# Classes that occupy space in the 3D world. When a model creates one of these
# without geometry properties it otherwise inherits Roblox's tiny default
# 4x1x2 unanchored part, which falls out of the world and looks like a failed
# build. Give every spatial part a predictable, anchored default instead.
GEOMETRY_CLASSES = {
    "Part", "MeshPart", "WedgePart", "CornerWedgePart", "TrussPart",
    "Seat", "VehicleSeat", "SpawnLocation",
}
SCENERY_PROPERTIES = {
    "Anchored", "CanCollide", "CastShadow", "Material", "Color",
    "Shape", "Position", "Size", "Orientation", "MaterialVariant",
}


def normalize_scenery_batch_arguments(arguments):
    """Repair common model wrapper and roof-shape mistakes without widening the contract."""
    if not isinstance(arguments, dict):
        raise ValueError("scenery_batch arguments must be an object.")
    for _ in range(5):
        if len(arguments) == 1 and next(iter(arguments), None) in {
            "arguments", "payload", "data", "params", "input", "request"
        }:
            nested = next(iter(arguments.values()))
            if isinstance(nested, str):
                try:
                    nested = json.loads(nested)
                except (TypeError, ValueError):
                    nested = None
            if isinstance(nested, dict):
                arguments = nested
                continue
        if arguments.get("operation") == "scenery_batch":
            arguments = {key: value for key, value in arguments.items() if key != "operation"}
            continue
        break
    # The bridge owns exactly one scenery root. Normalize harmless model aliases
    # only when they still point at Workspace or that fixed root; unknown parents
    # remain untouched and are rejected by the strict root check below.
    parent_path = arguments.get("parent_path")
    if parent_path in {
        None, "", "game.Workspace", "Workspace",
        "game.Workspace.Kxko_Scenery", "Workspace.Kxko_Scenery",
    }:
        arguments = {
            **arguments,
            "name": "Kxko_Scenery",
            "parent_path": "game.Workspace",
        }
    if set(arguments) != {"name", "parent_path", "groups"}:
        raise ValueError("scenery_batch requires only name, parent_path and groups (payload wrappers are normalized).")

    # Recover the common model mistake where the fixed Kxko_Scenery root or
    # intermediate category wrappers (e.g. Village) are nested inside groups.
    # This operation supports a flat list of child Models only, so flatten
    # wrappers that contain groups but no parts. Keep the leaf groups and all
    # part properties unchanged; the normal validator still enforces bounds.
    raw_groups = arguments.get("groups")
    if isinstance(raw_groups, list) and any(
        isinstance(item, dict) and "groups" in item and "parts" not in item
        for item in raw_groups
    ):
        flattened = []

        def flatten_wrappers(items, depth=0):
            if depth > 5 or not isinstance(items, list):
                raise ValueError("Nested scenery group wrappers are too deep or malformed.")
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("Scenery groups must be objects.")
                keys = set(item)
                if keys == {"name", "parts"}:
                    flattened.append(item)
                    if len(flattened) > 40:
                        raise ValueError("Flattened scenery batch exceeds 40 groups.")
                    continue
                if (
                    "groups" in item
                    and "parts" not in item
                    and keys.issubset({"name", "parent_path", "groups"})
                    and isinstance(item.get("groups"), list)
                    and item.get("parent_path", "game.Workspace") == "game.Workspace"
                ):
                    flatten_wrappers(item["groups"], depth + 1)
                    continue
                # Preserve malformed leaves so the strict validator can report
                # their exact schema problem rather than silently dropping them.
                flattened.append(item)
                if len(flattened) > 40:
                    raise ValueError("Flattened scenery batch exceeds 40 groups.")

        flatten_wrappers(raw_groups)
        arguments["groups"] = flattened

    groups = arguments.get("groups")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("parts"), list):
                continue
            for part in group["parts"]:
                if not isinstance(part, dict) or not isinstance(part.get("properties"), dict):
                    continue
                props = part["properties"]
                shape = props.get("Shape")
                # Some model outputs mistakenly put the Roblox class name in
                # Material (e.g. "WedgePart"). It is not an Enum.Material.
                # Recover it as geometry metadata instead of letting Studio's
                # Enum.Material lookup abort the entire scenery transaction.
                material_class = {
                    "WedgePart": "WedgePart",
                    "CornerWedgePart": "CornerWedgePart",
                    "Wedge": "WedgePart",
                    "CornerWedge": "CornerWedgePart",
                }.get(props.get("Material"))
                if material_class:
                    if part.get("class_name") in (None, "Part"):
                        part["class_name"] = material_class
                    props["Material"] = "SmoothPlastic"
                    props.pop("Shape", None)
                    shape = None
                if part.get("class_name") is None and shape == "Wedge":
                    part["class_name"] = "WedgePart"
                    props.pop("Shape", None)
                elif part.get("class_name") is None and shape == "CornerWedge":
                    part["class_name"] = "CornerWedgePart"
                    props.pop("Shape", None)
                elif part.get("class_name", "Part") == "Part" and shape is None:
                    props["Shape"] = "Block"
    return arguments


def validate_scenery_batch_arguments(arguments):
    """Validate a bounded, geometry-only scenery batch before it reaches Studio."""
    arguments = normalize_scenery_batch_arguments(arguments)
    if arguments["name"] != "Kxko_Scenery" or arguments["parent_path"] != "game.Workspace":
        raise ValueError("scenery_batch is restricted to the Kxko_Scenery model under game.Workspace.")
    groups = arguments["groups"]
    if not isinstance(groups, list) or not 1 <= len(groups) <= 40:
        raise ValueError("scenery_batch requires between 1 and 40 geometry groups.")
    total_parts = 0
    seen_groups = set()
    for group in groups:
        if not isinstance(group, dict) or set(group) != {"name", "parts"}:
            raise ValueError("Each scenery group must contain only name and parts.")
        name = group["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,80}", name):
            raise ValueError("Scenery group names must be simple identifiers.")
        if name in seen_groups:
            raise ValueError("Scenery group names must be unique within a batch.")
        if name.casefold() == "kxko_scenery":
            raise ValueError("Kxko_Scenery is the fixed root model, not a child scenery group. Use names such as House01 or VillageGreen.")
        seen_groups.add(name)
        parts = group["parts"]
        if not isinstance(parts, list) or not 1 <= len(parts) <= 250:
            raise ValueError("Each scenery group must contain 1 to 250 parts.")
        total_parts += len(parts)
        fence_like_parts = sum(
            1 for item in parts
            if isinstance(item, dict)
            and any(marker in str(item.get("name", "")).casefold() for marker in ("fence", "post", "rail"))
        )
        if len(parts) < 16 and fence_like_parts >= max(3, math.ceil(len(parts) * 0.6)):
            raise ValueError(
                "Rejected a tiny fence-only batch. Build a complete coherent fence run or move on to houses, roads and village details; do not emit repeated 8-part fence snippets."
            )
        distinct_positions = set()
        for part in parts:
            if not isinstance(part, dict) or set(part) not in (
                {"name", "properties"}, {"name", "properties", "class_name"},
                {"name", "properties", "textures"},
                {"name", "properties", "class_name", "textures"},
                {"name", "properties", "decals"},
                {"name", "properties", "class_name", "decals"},
                {"name", "properties", "textures", "decals"},
                {"name", "properties", "class_name", "textures", "decals"},
            ):
                raise ValueError("Each scenery part must contain name, properties and optional class_name/textures/decals.")
            class_name = part.get("class_name", "Part")
            if class_name not in {"Part", "WedgePart", "CornerWedgePart"}:
                raise ValueError("Scenery class_name must be Part, WedgePart or CornerWedgePart.")
            part_name = part["name"]
            if not isinstance(part_name, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,80}", part_name):
                raise ValueError("Scenery part names must be simple identifiers.")
            properties = part["properties"]
            if not isinstance(properties, dict) or set(properties) - SCENERY_PROPERTIES:
                raise ValueError("Scenery part contains unsupported properties.")
            required = {"Anchored", "CanCollide", "Material", "Color", "Position", "Size"}
            if class_name == "Part":
                required.add("Shape")
            elif "Shape" in properties:
                raise ValueError("Wedge scenery classes do not support the Shape property.")
            if not required.issubset(properties):
                raise ValueError("Scenery part is missing required geometry/material properties.")
            if properties["Anchored"] is not True or not isinstance(properties["CanCollide"], bool):
                raise ValueError("Scenery parts must be anchored and have an explicit collision setting.")
            material = properties["Material"]
            if not isinstance(material, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", material):
                raise ValueError("Scenery material must be a Roblox Enum.Material name.")
            textures = part.get("textures", [])
            if not isinstance(textures, list) or len(textures) > 6:
                raise ValueError("Each scenery part may define up to six repeating face textures.")
            for texture in textures:
                if not isinstance(texture, dict) or set(texture) - {"face", "texture_id", "studs_per_tile_u", "studs_per_tile_v", "transparency"}:
                    raise ValueError("Invalid scenery texture definition.")
                if texture.get("face") not in {"Front", "Back", "Top", "Bottom", "Left", "Right"}:
                    raise ValueError("Texture face must be a Roblox NormalId.")
                texture_id = texture.get("texture_id")
                if not isinstance(texture_id, str) or not re.fullmatch(r"rbxassetid://[0-9]+", texture_id):
                    raise ValueError("Texture IDs must use rbxassetid://<numeric asset id>.")
                for field in ("studs_per_tile_u", "studs_per_tile_v"):
                    value = texture.get(field, 4)
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or not 0.1 <= float(value) <= 128:
                        raise ValueError("Texture tiling must be between 0.1 and 128 studs.")
                transparency = texture.get("transparency", 0)
                if isinstance(transparency, bool) or not isinstance(transparency, (int, float)) or not 0 <= float(transparency) <= 1:
                    raise ValueError("Texture transparency must be between 0 and 1.")
            decals = part.get("decals", [])
            if not isinstance(decals, list) or len(decals) > 6:
                raise ValueError("Each scenery part may define up to six non-repeating face decals.")
            seen_decal_faces = set()
            for decal in decals:
                if not isinstance(decal, dict) or set(decal) - {"face", "image_id", "transparency"}:
                    raise ValueError("Invalid scenery decal definition.")
                face = decal.get("face")
                if face not in {"Front", "Back", "Top", "Bottom", "Left", "Right"} or face in seen_decal_faces:
                    raise ValueError("Decal face must be a unique Roblox NormalId on each part.")
                seen_decal_faces.add(face)
                image_id = decal.get("image_id")
                if not isinstance(image_id, str) or not re.fullmatch(r"rbxassetid://[0-9]+", image_id):
                    raise ValueError("Decal image IDs must use rbxassetid://<numeric asset id>; external URLs are not supported.")
                transparency = decal.get("transparency", 0)
                if isinstance(transparency, bool) or not isinstance(transparency, (int, float)) or not math.isfinite(float(transparency)) or not 0 <= float(transparency) <= 1:
                    raise ValueError("Decal transparency must be between 0 and 1.")
            if class_name == "Part" and properties["Shape"] not in SCENERY_SHAPES:
                raise ValueError("Scenery shape is not allowlisted.")
            color = properties["Color"]
            if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
                raise ValueError("Scenery colours must be six-digit hexadecimal strings.")
            for field, positive in (("Position", False), ("Size", True)):
                values = properties[field]
                if not isinstance(values, list) or len(values) != 3:
                    raise ValueError(field + " must be a three-number array.")
                for value in values:
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        raise ValueError(field + " values must be finite numbers.")
                    if not math.isfinite(float(value)) or abs(float(value)) > 2000:
                        raise ValueError(field + " value is outside the scenery bounds.")
                    if positive and (float(value) <= 0 or float(value) > 250):
                        raise ValueError("Scenery part sizes must be positive and no larger than 250 studs.")
            distinct_positions.add(tuple(round(float(value), 3) for value in properties["Position"]))
            orientation = properties.get("Orientation", [0, 0, 0])
            if not isinstance(orientation, list) or len(orientation) != 3 or any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or abs(float(value)) > 360
                for value in orientation
            ):
                raise ValueError("Orientation must contain three finite angles between -360 and 360.")
        if len(parts) >= 3 and len(distinct_positions) == 1:
            raise ValueError(
                "All parts in this scenery group occupy the same position. Give each component a real, distinct position; never stack a placeholder village at [0,0,0]."
            )
    if total_parts > MAX_SCENERY_PARTS:
        raise ValueError(f"A scenery batch cannot create more than {MAX_SCENERY_PARTS} parts.")
    return total_parts


ALLOWED_PROPERTIES = {
    "Name", "Anchored", "CanCollide", "Transparency", "Material",
    "Size", "Position", "Color", "Orientation", "Shape",
    "CastShadow", "Reflectance", "Value", "Enabled", "Brightness",
    "Range", "MaxActivationDistance", "ActionText", "ObjectText", "TextureId", "Texture", "MeshId", "Scale", "Offset", "Face", "StudsPerTileU", "StudsPerTileV", "Text", "TextColor3", "TextSize", "Font", "BackgroundTransparency", "TextTransparency", "Image", "ImageColor3", "ImageTransparency", "PlaybackSpeed", "Volume", "Looped", "SoundId", "AnimationId", "RollOffMinDistance", "RollOffMaxDistance", "EmitterSize", "RollOffMode", "Rotation", "LightEmission", "ZIndex", "Visible", "Active", "ColorMap", "MetalnessMap", "NormalMap", "RoughnessMap", "MaterialVariant", "MeshType",
    # Common ScreenGui/GuiObject properties used by the track-builder interface.
    "AnchorPoint", "AutomaticSize", "BackgroundColor3", "BorderColor3", "BorderSizePixel",
    "CanvasPosition", "CanvasSize", "ClipsDescendants", "DisplayOrder", "IgnoreGuiInset",
    "LayoutOrder", "ResetOnSpawn", "ScrollBarThickness", "ScrollingDirection",
    "ScrollingEnabled", "TextXAlignment", "TextYAlignment", "TextWrapped", "TextScaled",
    "RichText", "TextTruncate", "TextStrokeColor3", "TextStrokeTransparency",
    "ZIndexBehavior", "SizeConstraint", "Thickness",
}


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


class RobloxStudioBridge:
    def __init__(self, token_path: Path, host="127.0.0.1", port=8766):
        if host != "127.0.0.1":
            raise ValueError("Roblox bridge must bind to loopback only.")
        self.host = host
        self.port = int(port)
        self.token_path = Path(token_path)
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token = self._load_token()
        self.evidence_path = self.token_path.with_name("roblox_studio_evidence.json")
        self.commands = queue.Queue(maxsize=32)
        self.pending = {}
        self.lock = threading.RLock()
        self.server = None
        self.thread = None
        self.plugin_last_seen = 0.0
        self.plugin_version = None

    def _load_token(self):
        try:
            token = self.token_path.read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
        if len(token) < 40:
            token = secrets.token_urlsafe(48)
            self.token_path.write_text(token, encoding="utf-8")
            try:
                os.chmod(self.token_path, 0o600)
            except OSError:
                pass
        return token

    def start(self):
        if self.server:
            return self
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "KxkoRobloxBridge/1.0"

            def log_message(self, *_args):
                return

            def _reply(self, status, payload=None):
                body = b"" if payload is None else _json_bytes(payload)
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _authorized(self):
                supplied = self.headers.get("X-Kxko-Token", "")
                return secrets.compare_digest(supplied, bridge.token)

            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/health":
                    connected = time.time() - bridge.plugin_last_seen < 30
                    self._reply(200, {
                        "ok": True,
                        "plugin_connected": connected,
                        "plugin_last_seen": bridge.plugin_last_seen or None,
                        "plugin_version": bridge.plugin_version,
                        "required_plugin_version": PLUGIN_PROTOCOL_VERSION,
                        "plugin_compatible": connected and bridge.plugin_version == PLUGIN_PROTOCOL_VERSION,
                        "bind": bridge.host,
                        "port": bridge.port,
                    })
                    return
                if path == "/v1/plugin/hello":
                    if not self._authorized():
                        self._reply(401, {"error": "unauthorized"})
                        return
                    bridge.plugin_last_seen = time.time()
                    bridge.plugin_version = self.headers.get("X-Kxko-Plugin-Version")
                    self._reply(200, {
                        "ok": True,
                        "plugin_connected": True,
                        "plugin_version": bridge.plugin_version,
                        "required_plugin_version": PLUGIN_PROTOCOL_VERSION,
                        "plugin_compatible": bridge.plugin_version == PLUGIN_PROTOCOL_VERSION,
                    })
                    return
                if path != "/v1/plugin/poll":
                    self._reply(404, {"error": "not_found"})
                    return
                if not self._authorized():
                    self._reply(401, {"error": "unauthorized"})
                    return
                bridge.plugin_last_seen = time.time()
                bridge.plugin_version = self.headers.get("X-Kxko-Plugin-Version")
                try:
                    command = bridge.commands.get(timeout=15)
                except queue.Empty:
                    self._reply(204)
                    return
                self._reply(200, command)

            def do_POST(self):
                if urlparse(self.path).path != "/v1/plugin/result":
                    self._reply(404, {"error": "not_found"})
                    return
                if not self._authorized():
                    self._reply(401, {"error": "unauthorized"})
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if size < 2 or size > MAX_BODY:
                        raise ValueError("invalid_body_size")
                    data = json.loads(self.rfile.read(size).decode("utf-8"))
                    command_id = data.get("id")
                    if not isinstance(command_id, str) or len(command_id) > 80:
                        raise ValueError("invalid_command_id")
                    with bridge.lock:
                        item = bridge.pending.get(command_id)
                        if item is None:
                            self._reply(404, {"error": "unknown_command"})
                            return
                        item["result"] = data.get("result")
                        item["event"].set()
                    bridge.plugin_last_seen = time.time()
                    bridge.plugin_version = self.headers.get("X-Kxko-Plugin-Version")
                    self._reply(200, {"ok": True})
                except (ValueError, UnicodeError, json.JSONDecodeError) as error:
                    self._reply(400, {"error": str(error)[:160]})

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            name="kxko-roblox-studio-bridge",
            daemon=True,
        )
        self.thread.start()
        return self

    def health(self):
        self.start()
        connected = time.time() - self.plugin_last_seen < 30
        return {
            "ok": True,
            "plugin_connected": connected,
            "plugin_last_seen": self.plugin_last_seen or None,
            "plugin_version": self.plugin_version,
            "required_plugin_version": PLUGIN_PROTOCOL_VERSION,
            "plugin_compatible": connected and self.plugin_version == PLUGIN_PROTOCOL_VERSION,
            "url": f"http://{self.host}:{self.port}",
            "token_file": str(self.token_path),
        }

    def execute(self, operation, arguments, timeout=35, approved=False):
        if operation not in ALLOWED_OPERATIONS:
            raise ValueError("Unsupported Roblox Studio operation.")
        connected = time.time() - self.plugin_last_seen < 30
        if connected and self.plugin_version != PLUGIN_PROTOCOL_VERSION:
            raise RuntimeError(
                "The connected Roblox Studio plugin is outdated or unverified "
                f"(reported {self.plugin_version!r}; required {PLUGIN_PROTOCOL_VERSION}). "
                "Reload/update the Kxko Roblox Studio plugin before sending more commands."
            )
        if not isinstance(arguments, dict):
            raise ValueError("Roblox Studio arguments must be a JSON object.")
        if len(_json_bytes(arguments)) > MAX_BODY:
            raise ValueError("Roblox Studio request is too large.")
        if operation == "delete_instance" and not arguments.get("path"):
            parent_path = arguments.get("parent_path")
            name = arguments.get("name")
            if isinstance(parent_path, str) and isinstance(name, str) and parent_path and name:
                arguments["path"] = parent_path.rstrip(".") + "." + name
        if operation == "explorer":
            # The Studio plugin consumes root_path, while model tool calls
            # conventionally provide path. Translate it here so a targeted
            # Explorer request cannot silently fall back to the entire game.
            requested_path = arguments.get("root_path") or arguments.get("path")
            if requested_path:
                if not isinstance(requested_path, str):
                    raise ValueError("Explorer path must be a string.")
                arguments["root_path"] = (
                    requested_path if requested_path == "game"
                    or requested_path.startswith("game.")
                    else "game." + requested_path
                )
            arguments.pop("path", None)
        if operation == "scenery_batch":
            arguments = normalize_scenery_batch_arguments(arguments)
            validate_scenery_batch_arguments(arguments)
        if operation == "create_instance":
            # Models and older tool schemas may spell the required class field
            # differently. Normalize only explicit class-name aliases; never
            # infer a class from unrelated fields such as "type".
            class_keys = ("class_name", "className", "ClassName", "instance_class", "instanceClass", "class")
            supplied = [(key, arguments[key]) for key in class_keys if key in arguments]
            if not supplied:
                raise ValueError(
                    "create_instance requires a class_name field (accepted aliases: "
                    "className, ClassName, instance_class, instanceClass, class)."
                )
            distinct = {value for _, value in supplied}
            if len(distinct) != 1:
                raise ValueError("Conflicting Roblox instance class fields were supplied.")
            class_name = supplied[0][1]
            if not isinstance(class_name, str) or class_name not in ALLOWED_CLASSES:
                raise ValueError(
                    f"Instance class {class_name!r} is not allowlisted. "
                    "Provide a supported Roblox class name in class_name."
                )
            arguments["class_name"] = class_name
            properties = arguments.get("properties", {})
            if not isinstance(properties, dict):
                raise ValueError("Instance properties must be an object.")
            unsupported = sorted(set(properties) - ALLOWED_PROPERTIES)
            if unsupported:
                raise ValueError(
                    "Unsupported Roblox instance property name(s): "
                    + ", ".join(unsupported)
                    + ". Remove those names or use only the bridge's documented allowlist."
                )
            if class_name in GEOMETRY_CLASSES:
                # Keep a spatial part in the world by default. Explicit values
                # from the model always win.
                properties.setdefault("Anchored", True)
                properties.setdefault("Position", [0, 0, 0])
                properties.setdefault("Size", [4, 1, 2])
                if class_name == "Part":
                    properties.setdefault("Shape", "Block")
                arguments["properties"] = properties
            if class_name in {"Script", "LocalScript", "ModuleScript"}:
                if "source" not in arguments and isinstance(properties.get("Source"), str):
                    arguments["source"] = properties.pop("Source")
                if not isinstance(arguments.get("source"), str):
                    raise ValueError(
                        "Creating a Roblox script requires the complete script text in arguments.source. "
                        "No empty script was created. Inspect the live Explorer and existing game structure first."
                    )
                if len(arguments["source"].encode("utf-8")) > 50000:
                    raise ValueError("New script source must be no larger than 50 KB.")
                lua_problem = lua_check_error(
                    arguments["source"], label="New " + class_name + " source"
                )
                if lua_problem:
                    raise ValueError(lua_problem)
        if operation in {"read_script", "write_script", "update_instance", "delete_instance"}:
            path = arguments.get("path")
            # Models sometimes omit the conventional "game." prefix. Accept
            # only known top-level Roblox services and normalize those paths;
            # never reinterpret parent_path or arbitrary filesystem-like input.
            if isinstance(path, str) and not path.startswith("game."):
                service_roots = {
                    "Workspace", "Players", "Lighting", "ReplicatedStorage",
                    "ReplicatedFirst", "ServerScriptService", "ServerStorage",
                    "StarterGui", "StarterPack", "StarterPlayer", "SoundService",
                    "Teams", "TextChatService", "MaterialService",
                }
                first = path.split(".", 1)[0]
                if first in service_roots:
                    path = "game." + path
                    arguments["path"] = path
            valid_path = (
                isinstance(path, str)
                and path.startswith("game.")
                and len(path) <= 300
                and all(
                    segment and segment not in {".", ".."}
                    and re.fullmatch(r"[A-Za-z0-9_ -]{1,100}", segment)
                    for segment in path.split(".")
                )
            )
            if not valid_path:
                supplied_keys = ", ".join(sorted(str(key) for key in arguments.keys())[:20])
                raise ValueError(
                    f"{operation} requires arguments.path as a bounded game-relative "
                    f"Explorer path (for example game.Workspace.Part); received "
                    f"{type(path).__name__} {str(path)[:100]!r}. "
                    f"Available argument keys: {supplied_keys}. "
                    "Use parent_path only with create_instance."
                )
            if operation == "delete_instance" and len(path.split(".")) < 3:
                raise ValueError("Deleting a top-level service or the game root is not allowed.")
        if operation == "write_script":
            # Accept common casing used by model-generated JSON, but normalize
            # only explicit source fields; never stringify arbitrary objects.
            if "source" not in arguments and isinstance(arguments.get("Source"), str):
                arguments["source"] = arguments.pop("Source")
            if "source" not in arguments:
                properties = arguments.get("properties")
                if isinstance(properties, dict) and isinstance(properties.get("Source"), str):
                    arguments["source"] = properties.pop("Source")
            source = arguments.get("source")
            if not isinstance(source, str):
                raise ValueError(
                    "write_script requires arguments.source to be the complete script text as a string. "
                    "No Studio command was sent. First inspect Explorer and read the exact existing script; "
                    "then provide its complete updated source. Do not invent a script path or use create_instance "
                    "as a workaround."
                )
            if len(source.encode("utf-8")) > 50000:
                raise ValueError("Script source must be no larger than 50 KB.")
            lua_problem = lua_check_error(source, label="write_script source")
            if lua_problem:
                raise ValueError(lua_problem)
        if operation == "update_instance":
            properties = arguments.get("properties", {})
            if not isinstance(properties, dict):
                raise ValueError("Instance properties must be an object.")
            unsupported = sorted(set(properties) - ALLOWED_PROPERTIES)
            if unsupported:
                raise ValueError(
                    "Unsupported Roblox instance property name(s): "
                    + ", ".join(unsupported)
                    + ". Remove those names or use only the bridge's documented allowlist."
                )
        self.start()
        command_id = secrets.token_hex(16)
        event = threading.Event()
        pending = {"event": event, "result": None}
        with self.lock:
            self.pending[command_id] = pending
        command = {
            "id": command_id,
            "operation": operation,
            "arguments": arguments,
        }
        try:
            self.commands.put(command, timeout=2)
        except queue.Full:
            with self.lock:
                self.pending.pop(command_id, None)
            return {"success": False, "error": "Studio command queue is full."}
        if not event.wait(max(1, min(int(timeout), 90))):
            with self.lock:
                self.pending.pop(command_id, None)
            return {
                "success": False,
                "error": "Timed out waiting for the Roblox Studio plugin. Confirm the plugin is installed, connected, and Studio is open.",
                "command_id": command_id,
            }
        with self.lock:
            self.pending.pop(command_id, None)
        result = pending["result"] if isinstance(pending["result"], dict) else {
            "success": False, "error": "Plugin returned an invalid result."
        }
        if operation == "playtest" and result.get("success") is True:
            running = result.get("is_playing") is True
            starting = result.get("start_requested") is True
            result["verification_status"] = (
                "verified" if running else "starting" if starting else "not_running"
            )
            result["verified"] = running
            if starting:
                result["next_step"] = (
                    "Kxko requested StudioTestService to start Play mode asynchronously. "
                    "Wait briefly, then call playtest again and only continue once verified is true."
                )
            elif not running:
                result["next_step"] = (
                    "Play mode is not running and no launch was requested. Check the Studio Output "
                    "for a Kxko playtest-start error before retrying."
                )
        if result.get("success") is True:
            self._record_evidence(operation, result)
        return result

    def _record_evidence(self, operation, result):
        try:
            evidence = json.loads(self.evidence_path.read_text(encoding="utf-8"))
            if not isinstance(evidence, dict):
                evidence = {}
        except (OSError, ValueError):
            evidence = {}
        place_id = result.get("place_id") if result.get("place_id") is not None else evidence.get("place_id")
        if operation == "status" and result.get("place_id") is not None:
            if evidence.get("place_id") != result.get("place_id"):
                evidence = {"place_id": result.get("place_id"), "operations": {}}
        if operation == "playtest" and result.get("is_playing") is not True:
            return
        if operation in {"status", "explorer", "create_instance", "playtest"}:
            operations = evidence.setdefault("operations", {})
            operations[operation] = {
                "at": time.time(),
                "place_id": place_id,
            }
            evidence["place_id"] = place_id
            temporary = self.evidence_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(evidence), encoding="utf-8")
            temporary.replace(self.evidence_path)

    def missing_verification_operations(self, max_age_seconds=86400):
        """Return the exact live-Studio checks still missing for the current place."""
        required = ("status", "explorer", "create_instance", "playtest")
        try:
            evidence = json.loads(self.evidence_path.read_text(encoding="utf-8"))
            operations = evidence.get("operations", {})
            place_id = evidence.get("place_id")
            if not isinstance(operations, dict) or place_id is None:
                return list(required)
            now = time.time()
            missing = []
            for name in required:
                item = operations.get(name)
                if not isinstance(item, dict):
                    missing.append(name)
                    continue
                try:
                    valid = (
                        item.get("place_id") == place_id
                        and 0 <= now - float(item.get("at", 0)) <= max_age_seconds
                    )
                except (TypeError, ValueError):
                    valid = False
                if not valid:
                    missing.append(name)
            return missing
        except (OSError, ValueError, TypeError, AttributeError):
            return list(required)

    def has_verified_integration(self, max_age_seconds=86400):
        return not self.missing_verification_operations(max_age_seconds)

    def close(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
            self.thread = None
