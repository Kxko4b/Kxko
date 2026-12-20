"""Extensible, host-owned capability catalogue for Kxko's continuous agent.

Only capabilities explicitly registered by trusted host code can be invoked.
Model output never becomes a Python import path or arbitrary function lookup.
"""

from __future__ import annotations

from dataclasses import dataclass
import copy
import re
import threading
from typing import Any, Callable, Iterable, Mapping


_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{1,95}$")


@dataclass(frozen=True)
class Capability:
    name: str
    category: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]
    source: str = "host"


class CapabilityRegistry:
    """Discover and invoke a dynamically extensible set of trusted capabilities."""

    def __init__(self) -> None:
        self._items: dict[str, Capability] = {}
        self._lock = threading.RLock()

    def register(
        self,
        *,
        name: str,
        category: str,
        description: str,
        parameters: Mapping[str, Any],
        handler: Callable[[dict[str, Any]], Any],
        source: str = "host",
    ) -> None:
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
            raise ValueError("Capability names must be stable identifiers.")
        if not isinstance(category, str) or not category.strip() or len(category) > 60:
            raise ValueError("A capability must have a short category.")
        if not isinstance(description, str) or not description.strip():
            raise ValueError("A capability must have a useful description.")
        if not callable(handler):
            raise TypeError("Capability handler must be callable.")
        if not isinstance(parameters, Mapping) or parameters.get("type") != "object":
            raise ValueError("Capability parameters must be an object schema.")
        schema = copy.deepcopy(dict(parameters))
        if not isinstance(schema.get("properties", {}), Mapping):
            raise ValueError("Capability schema properties must be an object.")
        if not isinstance(schema.get("required", []), list):
            raise ValueError("Capability schema required must be a list.")
        if schema.get("additionalProperties", False) is not False:
            raise ValueError("Capability schemas must reject additional properties.")

        item = Capability(
            name=name,
            category=category.strip(),
            description=description.strip(),
            parameters=schema,
            handler=handler,
            source=str(source or "host")[:40],
        )
        with self._lock:
            if name in self._items:
                raise ValueError("Capability is already registered: " + name)
            self._items[name] = item

    def unregister(self, name: str) -> bool:
        """Remove one capability so a self-authored replacement can be registered."""
        with self._lock:
            return self._items.pop(str(name), None) is not None

    def register_action_tools(
        self,
        tools: Iterable[Any],
        executor: Callable[[str, dict[str, Any]], Any],
        *,
        excluded: Iterable[str] = (),
    ) -> None:
        """Expose action-adapter tools through the same searchable registry."""
        excluded_names = set(excluded)
        for tool in tools:
            name = str(getattr(tool, "name", ""))
            if not name or name in excluded_names:
                continue
            category = self._category_for_action(name)
            self.register(
                name=name,
                category=category,
                description=str(getattr(tool, "description", "") or name.replace("_", " ")),
                parameters=getattr(tool, "parameters"),
                handler=lambda arguments, selected=name: executor(selected, arguments),
                source="host_action",
            )

    @staticmethod
    def _category_for_action(name: str) -> str:
        value = name.casefold()
        if "roblox" in value:
            return "Roblox Studio"
        if "blender" in value:
            return "Blender"
        if "browser" in value or "website" in value:
            return "Browser"
        if "desktop" in value or value in {"click", "move_mouse", "type_text", "press_key"}:
            return "Desktop"
        if "application" in value or value == "launch_program":
            return "Applications"
        if "project" in value or "goal" in value or value == "diary":
            return "Projects and memory"
        if value in {"read_file", "write_file", "edit_file", "list_files", "list_external_files"}:
            return "Files"
        if value == "run_shell":
            return "System and development"
        return "General"

    @staticmethod
    def _matches_schema(schema: Mapping[str, Any], value: Any, path: str = "arguments") -> None:
        expected_type = schema.get("type")
        type_checks = {
            "object": lambda item: isinstance(item, dict),
            "array": lambda item: isinstance(item, list),
            "string": lambda item: isinstance(item, str),
            "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
            "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
            "boolean": lambda item: isinstance(item, bool),
        }
        check = type_checks.get(expected_type)
        if check is not None and not check(value):
            raise ValueError(path + " must be " + expected_type + ".")

        if "enum" in schema and value not in schema["enum"]:
            raise ValueError(path + " must be one of the registered enum values.")
        if isinstance(value, str):
            if "minLength" in schema and len(value) < int(schema["minLength"]):
                raise ValueError(path + " is too short.")
            if "maxLength" in schema and len(value) > int(schema["maxLength"]):
                raise ValueError(path + " is too long.")
            if "pattern" in schema and re.fullmatch(str(schema["pattern"]), value) is None:
                raise ValueError(path + " has an invalid format.")
        if isinstance(value, list):
            if "minItems" in schema and len(value) < int(schema["minItems"]):
                raise ValueError(path + " has too few items.")
            if "maxItems" in schema and len(value) > int(schema["maxItems"]):
                raise ValueError(path + " has too many items.")
            item_schema = schema.get("items")
            if isinstance(item_schema, Mapping):
                for index, item in enumerate(value):
                    CapabilityRegistry._matches_schema(item_schema, item, f"{path}[{index}]")
        if isinstance(value, dict):
            properties = schema.get("properties", {})
            required = schema.get("required", [])
            if not isinstance(properties, Mapping) or not isinstance(required, list):
                raise ValueError("Registered capability schema is malformed.")
            missing = [key for key in required if key not in value]
            if missing:
                raise ValueError(path + " is missing required field(s): " + ", ".join(missing))
            if schema.get("additionalProperties", False) is False:
                extra = sorted(set(value) - set(properties))
                if extra:
                    raise ValueError(path + " contains unsupported field(s): " + ", ".join(extra))
            for key, item in value.items():
                child_schema = properties.get(key)
                if isinstance(child_schema, Mapping):
                    CapabilityRegistry._matches_schema(child_schema, item, path + "." + key)

    def discover(
        self,
        *,
        query: str = "",
        category: str = "",
        limit: int = 60,
    ) -> dict[str, Any]:
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError("Capability search query must be a string of at most 200 characters.")
        if not isinstance(category, str) or len(category) > 60:
            raise ValueError("Capability category must be a string of at most 60 characters.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 160:
            raise ValueError("Capability result limit must be an integer from 1 to 160.")

        def normalise_category(value: str) -> str:
            # Model tool requests often use schema identifiers (roblox_studio)
            # while capabilities are registered with display labels (Roblox Studio).
            return re.sub(r"\s+", " ", value.replace("_", " ").replace("-", " ").strip().casefold())

        query_key = query.strip().casefold()
        category_key = normalise_category(category)
        # Natural-language searches are rarely exact substrings of registered
        # tool names. Token matching plus a small domain vocabulary prevents a
        # query such as "Rail Builder plugin" from returning zero merely because
        # the catalogue calls the relevant tools list_external_files/read_file.
        query_tokens = {
            token for token in re.findall(r"[a-z0-9]+", query_key)
            if len(token) > 1
        }
        aliases = {
            "rail": {"roblox", "file", "files", "external"},
            "builder": {"roblox", "file", "files", "external"},
            "plugin": {
                "roblox", "file", "files", "external", "list", "read",
                "desktop", "applications", "observe", "screenshot", "ui",
            },
            "studio": {"roblox", "desktop", "applications"},
        }
        expanded_tokens = set(query_tokens)
        for token in query_tokens:
            expanded_tokens.update(aliases.get(token, set()))
        with self._lock:
            items = list(self._items.values())

        ranked = []
        for item in items:
            category_match = (
                not category_key
                or category_key in normalise_category(item.category)
            )
            searchable = " ".join((item.name, item.category, item.description)).casefold()
            searchable_tokens = set(re.findall(r"[a-z0-9]+", searchable))
            if query_key and query_key not in searchable:
                overlap = query_tokens & searchable_tokens
                alias_overlap = expanded_tokens & searchable_tokens
                # A supplied category is a ranking preference, not a hard
                # exclusion, when a natural-language query clearly refers to
                # cross-category support tools (e.g. Roblox plugin file/UI tools).
                if not overlap and not alias_overlap:
                    continue
                if not category_match and not alias_overlap:
                    continue
                score = (len(overlap) * 3) + len(alias_overlap)
            else:
                if not category_match and not query_key:
                    continue
                score = len(query_tokens) * 4 + 1
            if category_match:
                score += 5
            ranked.append((score, {
                "name": item.name,
                "category": item.category,
                "description": item.description,
                "parameters": copy.deepcopy(item.parameters),
                "source": item.source,
            }))

        ranked.sort(key=lambda row: (-row[0], row[1]["category"].casefold(), row[1]["name"].casefold()))
        matched = [entry for _score, entry in ranked]
        return {
            "total_available": len(items),
            "matched": len(matched),
            "returned": min(len(matched), limit),
            "capabilities": matched[:limit],
        }

    def invoke(self, name: str, arguments: dict[str, Any]) -> Any:
        if not isinstance(name, str):
            return {"success": False, "error": "Capability name must be a string."}
        if not isinstance(arguments, dict):
            return {"success": False, "error": "Capability arguments must be an object."}
        with self._lock:
            capability = self._items.get(name)
        if capability is None:
            return {
                "success": False,
                "error": "Unknown capability. Call discover_capabilities to inspect the registered catalogue.",
                "error_type": "unknown_capability",
            }
        try:
            self._matches_schema(capability.parameters, arguments)
            return capability.handler(copy.deepcopy(arguments))
        except Exception as error:
            return {
                "success": False,
                "error": type(error).__name__ + ": " + str(error)[:1500],
                "error_type": "capability_execution",
                "capability": name,
            }

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)