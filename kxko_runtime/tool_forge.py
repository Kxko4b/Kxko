"""Self-authored tools for Kxko.

Kxko may write small Python tools that are persisted in a managed directory and
exposed through the normal capability registry. Every tool is host-validated
before it is registered, and every invocation runs in a separate process with a
timeout so a broken tool cannot take the agent process down with it.

A generated tool is a Python module that defines::

    def main(arguments: dict) -> object:
        ...

The returned value is serialised to JSON and returned to the model. Tools are
trusted local code: Kxko can already run shell commands, so the forge adds
persistence and a stable contract rather than pretending to sandbox Python.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Mapping


_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_RESERVED_NAMES = {
    "create_tool",
    "delete_custom_tool",
    "list_custom_tools",
    "invoke_capability",
    "discover_capabilities",
    "run_shell",
}

_INDEX_FILENAME = "tools.json"
_MAX_CODE_BYTES = 200_000
_MAX_OUTPUT_BYTES = 1_000_000


def _empty_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    }


_SCHEMA_EXAMPLE = (
    '{"type": "object", "properties": {"directory": {"type": "string"}}, '
    '"required": ["directory"], "additionalProperties": false}'
)
_SCHEMA_HINT = (
    " Pass either a full object schema, for example " + _SCHEMA_EXAMPLE
    + ', or a bare map of argument name -> type, for example '
    '{"directory": {"type": "string"}}.'
)


def _looks_like_property_map(value: Mapping[str, Any]) -> bool:
    if not value:
        return False
    return all(
        isinstance(item, Mapping) and ("type" in item or "description" in item)
        for item in value.values()
    )


def _parameter_schema(value: Any) -> dict[str, Any]:
    """Normalise several common argument-schema shapes into an object schema.

    Models often pass a bare map of argument name -> schema instead of a full
    JSON Schema. Accept that shape (and a JSON-encoded string) rather than
    failing a useful tool over a cosmetic wrapper difference.
    """
    if value in (None, ""):
        return _empty_schema()
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as error:
            raise ValueError("parameters must be JSON." + _SCHEMA_HINT) from error
    if not isinstance(value, Mapping):
        raise ValueError("parameters must be a JSON object." + _SCHEMA_HINT)

    schema = copy.deepcopy(dict(value))
    declared_type = schema.get("type")
    if declared_type is None:
        if isinstance(schema.get("properties"), Mapping):
            schema["type"] = "object"
        elif _looks_like_property_map(schema):
            # Bare properties map: {"directory": {"type": "string"}}.
            schema = {"type": "object", "properties": schema}
        elif not schema:
            return _empty_schema()
        else:
            raise ValueError(
                "parameters is missing the object wrapper." + _SCHEMA_HINT
            )
    elif declared_type != "object":
        raise ValueError(
            "parameters.type must be 'object' (got " + repr(declared_type) + ")."
            + _SCHEMA_HINT
        )

    properties = schema.get("properties")
    if properties is None:
        schema["properties"] = {}
        properties = schema["properties"]
    elif not isinstance(properties, Mapping):
        raise ValueError("parameters.properties must be an object." + _SCHEMA_HINT)

    normalised_properties: dict[str, Any] = {}
    implicit_required: list[str] = []
    for name, property_schema in properties.items():
        if not isinstance(property_schema, Mapping):
            raise ValueError(
                "parameters.properties." + str(name) + " must be a schema object."
            )
        item = copy.deepcopy(dict(property_schema))
        if item.get("required") is True:
            implicit_required.append(str(name))
        item.pop("required", None)
        normalised_properties[str(name)] = item
    schema["properties"] = normalised_properties

    required = schema.get("required")
    if required is None:
        schema["required"] = implicit_required
    elif isinstance(required, str):
        schema["required"] = [required]
    elif not isinstance(required, list) or not all(isinstance(item, str) for item in required):
        raise ValueError("parameters.required must be a list of strings.")
    else:
        schema["required"] = [str(item) for item in required]

    # The capability registry requires a closed schema. Some models set this
    # to true out of habit; normalise instead of rejecting the whole tool.
    schema["additionalProperties"] = False
    return schema


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


_RUNNER = r"""
import importlib.util
import json
import sys

script_path = sys.argv[1]
arguments = json.loads(sys.stdin.read() or "{}")
spec = importlib.util.spec_from_file_location("kxko_generated_tool", script_path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
main = getattr(module, "main", None)
if not callable(main):
    raise SystemExit("generated tool has no callable main(arguments)")
result = main(arguments)
try:
    print(json.dumps(result, ensure_ascii=False, default=str))
except TypeError:
    print(json.dumps(str(result), ensure_ascii=False))
"""


class SelfAuthoredToolForge:
    """Persist, validate and execute Kxko-authored Python tools."""

    def __init__(self, directory: Path, workspace: Path):
        self.directory = Path(directory).resolve()
        self.workspace = Path(workspace).resolve()
        self._directory_meta = self.directory / _INDEX_FILENAME
        self._lock = threading.RLock()
        self._corrupt_backups: set[str] = set()

    # ------------------------------------------------------------------
    # Index handling
    # ------------------------------------------------------------------
    def _preserve_corrupt_index(self, text: str) -> None:
        """Keep a copy of an unreadable index before it can be overwritten.

        ``_load_index`` falls back to an empty index on parse failure, and
        the next ``create``/``delete`` would then save that empty index over
        the corrupt file, silently destroying every tool's metadata. Preserve
        the corrupt bytes (once per distinct content) so they stay recoverable.
        Best-effort: never let preservation break loading.
        """
        try:
            digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
            if digest in self._corrupt_backups:
                return
            self._corrupt_backups.add(digest)
            backup = self.directory / (_INDEX_FILENAME + ".corrupt-" + digest[:12] + ".bak")
            if not backup.exists():
                _atomic_write(backup, text)
        except Exception:
            pass

    def _load_index(self) -> dict[str, Any]:
        if not self._directory_meta.exists():
            return {"version": 1, "tools": {}}
        try:
            text = self._directory_meta.read_text(encoding="utf-8")
        except OSError:
            return {"version": 1, "tools": {}}
        try:
            raw = json.loads(text)
        except (ValueError, TypeError):
            self._preserve_corrupt_index(text)
            return {"version": 1, "tools": {}}
        if not isinstance(raw, dict) or not isinstance(raw.get("tools"), dict):
            self._preserve_corrupt_index(text)
            return {"version": 1, "tools": {}}
        raw.setdefault("version", 1)
        return raw

    def _save_index(self, index: Mapping[str, Any]) -> None:
        _atomic_write(
            self._directory_meta,
            json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str):
            raise ValueError("Tool name must be a string.")
        normalised = name.strip().casefold()
        if not _NAME_RE.fullmatch(normalised):
            raise ValueError(
                "Tool names must be lowercase identifiers: start with a letter, "
                "then letters, digits or underscores (2-48 characters)."
            )
        if normalised in _RESERVED_NAMES:
            raise ValueError("That name is reserved for a built-in tool.")
        return normalised

    def _script_path(self, name: str) -> Path:
        return self.directory / ("tool_" + name + ".py")

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------
    def list_tools(self, include_code: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            index = self._load_index()
            rows: list[dict[str, Any]] = []
            for name, stored in index["tools"].items():
                if not isinstance(stored, dict):
                    continue
                row = {
                    "name": name,
                    "description": str(stored.get("description") or "")[:2000],
                    "category": str(stored.get("category") or "Self-authored tools")[:60],
                    "parameters": copy.deepcopy(stored.get("parameters") or _empty_schema()),
                    "created_at": stored.get("created_at"),
                    "updated_at": stored.get("updated_at"),
                    "verified": bool(stored.get("verified")),
                    "script": str(self._script_path(name)),
                }
                if include_code:
                    try:
                        row["code"] = self._script_path(name).read_text(encoding="utf-8")
                    except OSError:
                        row["code"] = ""
                rows.append(row)
            rows.sort(key=lambda item: item["name"])
            return rows

    def get(self, name: str, include_code: bool = False) -> dict[str, Any] | None:
        wanted = self._validate_name(name)
        with self._lock:
            for row in self.list_tools(include_code=include_code):
                if row["name"] == wanted:
                    return row
        return None

    def create(
        self,
        *,
        name: str,
        description: str,
        code: str,
        parameters: Any = None,
        category: str = "Self-authored tools",
        test_arguments: Mapping[str, Any] | None = None,
        overwrite: bool = False,
        timeout_seconds: int = 60,
    ) -> dict[str, Any]:
        normalised = self._validate_name(name)
        if not isinstance(description, str) or not description.strip():
            raise ValueError("A self-authored tool needs a useful description.")
        if len(description) > 2000:
            raise ValueError("Tool descriptions must be at most 2000 characters.")
        if not isinstance(category, str) or not category.strip() or len(category) > 60:
            raise ValueError("The tool category must be 1-60 characters.")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("Tool code cannot be empty.")
        if len(code.encode("utf-8")) > _MAX_CODE_BYTES:
            raise ValueError("Tool code is larger than the 200 KB limit.")
        schema = _parameter_schema(parameters)
        arguments = dict(test_arguments) if isinstance(test_arguments, Mapping) else {}
        timeout = max(1, min(300, int(timeout_seconds or 60)))

        try:
            tree = ast.parse(code, filename="<self-authored-tool>", mode="exec")
        except SyntaxError as error:
            raise ValueError(
                "Tool code has a syntax error: "
                + str(error.msg)
                + " (line "
                + str(error.lineno or "?")
                + ")."
            ) from error
        if not any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "main"
            for node in tree.body
        ):
            raise ValueError(
                "Tool code must define a top-level function: "
                "def main(arguments): ..."
            )

        with self._lock:
            index = self._load_index()
            existing = index["tools"].get(normalised)
            if existing is not None and not overwrite:
                raise ValueError(
                    "A tool named '" + normalised + "' already exists. "
                    "Pass overwrite=true to replace it."
                )
            timestamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            script_path = self._script_path(normalised)
            _atomic_write(script_path, code.rstrip() + "\n")
            record = {
                "description": description.strip(),
                "category": category.strip(),
                "parameters": schema,
                "created_at": (
                    existing.get("created_at") if isinstance(existing, dict) else None
                ) or timestamp,
                "updated_at": timestamp,
                "verified": False,
                "script": script_path.name,
            }
            index["tools"][normalised] = record
            self._save_index(index)

        # A smoke test is optional because many tools depend on real system
        # state. When the model supplies test arguments, run it immediately and
        # report the real result instead of claiming the tool works.
        smoke = None
        if test_arguments is not None:
            smoke = self.invoke(normalised, arguments, timeout_seconds=timeout)
            with self._lock:
                index = self._load_index()
                stored = index["tools"].get(normalised)
                if isinstance(stored, dict):
                    stored["verified"] = bool(smoke.get("success"))
                    stored["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                    self._save_index(index)
        smoke_failed = bool(
            isinstance(smoke, dict) and smoke.get("success") is not True
        )
        return {
            "success": True,
            "created": normalised,
            "replaced": bool(overwrite and existing is not None),
            "tool": normalised,
            "tool_verified": not smoke_failed if smoke is not None else False,
            "invoke_with": "custom_" + normalised,
            "capability_name": "custom." + normalised,
            "script": str(self._script_path(normalised)),
            "smoke_test": smoke,
            "next_step": (
                (
                    "The tool was saved, but its smoke test failed. Fix the reported "
                    "error with overwrite=true before relying on it."
                )
                if smoke_failed
                else (
                    "Use custom_"
                    + normalised
                    + " directly, or invoke_capability with name 'custom."
                    + normalised
                    + "'. The tool persists across restarts."
                )
            ),
        }

    def delete(self, name: str) -> dict[str, Any]:
        normalised = self._validate_name(name)
        with self._lock:
            index = self._load_index()
            if normalised not in index["tools"]:
                return {"success": False, "error": "No self-authored tool named '" + normalised + "'."}
            index["tools"].pop(normalised, None)
            self._save_index(index)
            script = self._script_path(normalised)
            try:
                script.unlink()
            except FileNotFoundError:
                pass
            except OSError as error:
                return {
                    "success": False,
                    "error": "Removed the tool entry but could not delete its script: " + str(error),
                }
        return {"success": True, "deleted": normalised}

    def invoke(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        *,
        timeout_seconds: int = 60,
    ) -> dict[str, Any]:
        normalised = self._validate_name(name)
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, Mapping):
            return {"success": False, "error_type": "invalid_arguments", "error": "Arguments must be an object."}
        with self._lock:
            index = self._load_index()
            stored = index["tools"].get(normalised)
        if not isinstance(stored, dict):
            return {
                "success": False,
                "error_type": "unknown_custom_tool",
                "error": "No self-authored tool named '" + normalised + "'. Use list_custom_tools first.",
            }
        script = self._script_path(normalised)
        if not script.exists():
            return {
                "success": False,
                "error_type": "missing_script",
                "error": "The tool metadata exists but its script is missing: " + str(script),
            }
        timeout = max(1, min(300, int(timeout_seconds or 60)))
        started = time.perf_counter()
        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-c", _RUNNER, str(script)],
                input=json.dumps(dict(arguments), ensure_ascii=False, default=str),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(self.workspace),
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "error_type": "custom_tool_timeout",
                "error": "The tool did not finish within " + str(timeout) + " seconds.",
                "tool": normalised,
            }
        except OSError as error:
            return {
                "success": False,
                "error_type": "custom_tool_launch_failed",
                "error": str(error),
                "tool": normalised,
            }
        duration = round(time.perf_counter() - started, 3)
        stdout = (completed.stdout or "")[:_MAX_OUTPUT_BYTES]
        stderr = (completed.stderr or "")[:_MAX_OUTPUT_BYTES]
        parsed: Any = stdout.strip()
        if stdout.strip():
            try:
                parsed = json.loads(stdout)
            except (TypeError, ValueError):
                parsed = stdout.strip()
        if completed.returncode != 0:
            return {
                "success": False,
                "error_type": "custom_tool_failed",
                "error": (stderr.strip() or stdout.strip() or "The tool exited with code " + str(completed.returncode))[:4000],
                "tool": normalised,
                "exit_code": completed.returncode,
                "result": parsed,
                "duration_seconds": duration,
            }
        result = {
            "success": True,
            "tool": normalised,
            "result": parsed,
            "duration_seconds": duration,
        }
        if stderr.strip():
            result["stderr"] = stderr.strip()[:4000]
        return result

    def register_one(self, registry: Any, name: str, prefix: str = "custom.") -> bool:
        """Register or replace a single persisted tool in a live registry."""
        normalised = self._validate_name(name)
        row = self.get(normalised)
        if row is None:
            return False
        capability_name = prefix + normalised
        unregister = getattr(registry, "unregister", None)
        if callable(unregister):
            unregister(capability_name)
        registry.register(
            name=capability_name,
            category=row["category"],
            description=row["description"],
            parameters=row["parameters"],
            handler=lambda arguments, selected=normalised: self.invoke(selected, arguments),
            source="self_authored_tool",
        )
        return True

    def register(self, registry: Any, prefix: str = "custom.") -> int:
        """Register every persisted tool in a CapabilityRegistry."""
        registered = 0
        for row in self.list_tools():
            name = prefix + row["name"]
            try:
                registry.register(
                    name=name,
                    category=row["category"],
                    description=row["description"],
                    parameters=row["parameters"],
                    handler=lambda arguments, selected=row["name"]: self.invoke(selected, arguments),
                    source="self_authored_tool",
                )
                registered += 1
            except ValueError:
                # A tool with a colliding or invalid capability name must not
                # prevent the other tools from loading.
                continue
        return registered
