"""Durable per-task working folders for the continuous agent.

Each task gets a persistent folder under workspace/cycles/<task-id>. File edits
are staged there and copied back into the repository only after host completion
verification succeeds. The folder also records observations so a replacement
model can continue without repeating completed research or reads.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Mapping


_SENSITIVE_KEYS = {
    "token", "access_token", "refresh_token", "password", "secret",
    "api_key", "authorization", "cookie", "credential",
}

# Names that describe or restate work instead of delivering it. These are
# legitimate only when the owner explicitly asks for that document/file.
_AUXILIARY_NAME_RE = re.compile(
    r"(?:^|[._\-\s])(?:notes?\d*|status|checklist|verification|verify|changelog|"
    r"summary|plan|patch[_-]?plan|features?|draft|next[_-]?steps|readme|"
    r"implementation(?:[_-]?notes?)?|snippets?|ui[_-]?notes|merge[_-]?notes|"
    r"acceptance|integration[_-]?notes|manual[_-]?test|test)(?:[._\-\s]|\d|$)",
    re.IGNORECASE,
)

# Version/copy words that create a new file instead of improving the canonical one.
_VARIANT_WORD_RE = re.compile(
    r"(?:^|[._\-\s])(?:v|version|rev|revision)?\d+(?:[._\-\s]|$)"
    r"|(?:^|[._\-\s])(?:new|old|final|full|updated|update|impl|implementation|"
    r"implemented|draft|copy|backup|ready|complete|completed|fixed|verified|"
    r"verification|check|checks|status|summary|notes?|changelog|plans?|checklist|"
    r"specs?|patches?|patch|snippets?|extensions?|validation|acceptance|merge|test)"
    r"(?:[._\-\s]|\d|$)",
    re.IGNORECASE,
)

_DOCUMENT_SUFFIXES = {
    ".md", ".markdown", ".txt", ".rst", ".adoc", ".log",
}

_SOURCE_SUFFIXES = {
    ".py", ".pyw", ".lua", ".luau", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".java", ".kt", ".kts", ".cs", ".c", ".cc", ".cpp", ".h", ".hpp", ".rb", ".go",
    ".rs", ".php", ".html", ".htm", ".css", ".scss", ".sh", ".ps1", ".bat", ".cmd",
    ".swift", ".m", ".mm", ".rs", ".sql", ".vue", ".svelte",
}

_CREATIVE_DOCUMENT_SUFFIXES = _DOCUMENT_SUFFIXES | {
    ".docx", ".pdf", ".epub", ".odt", ".rtf",
}
_CREATIVE_PATH_RE = re.compile(
    r"(?:story|stories|novel|novella|tale|manuscript|essay|poem|screenplay|"
    r"geschichte|erzaehl|erzähl|book)",
    re.IGNORECASE,
)


def _safe_value(value: Any, depth: int = 0) -> Any:
    if depth > 8:
        return "[depth limited]"
    if isinstance(value, Mapping):
        return {
            str(key): ("[redacted]" if str(key).casefold() in _SENSITIVE_KEYS
                       else _safe_value(item, depth + 1))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_safe_value(item, depth + 1) for item in value[-100:]]
    if isinstance(value, str):
        value = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[redacted]", value)
        value = re.sub(r"(?i)(api[_-]?key|token|password|secret)(\s*[:=]\s*)[^\s,;]+",
                       r"\1\2[redacted]", value)
        return value[:12000]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:2000]


class CycleWorkspace:
    """Persistent scratch space shared by every model handling one task."""

    def __init__(
        self,
        task_id: str,
        *,
        workspace_root: str | Path,
        repo_root: str | Path,
        max_mutated_files: int | None = None,
        implementation_task: bool = False,
        creative_deliverable: bool = False,
        task_text: str = "",
    ):
        if max_mutated_files is not None and (
            isinstance(max_mutated_files, bool) or int(max_mutated_files) < 1
        ):
            raise ValueError("max_mutated_files must be None or a positive integer.")
        self.max_mutated_files = (
            None if max_mutated_files is None else int(max_mutated_files)
        )
        self.implementation_task = bool(implementation_task)
        self.creative_deliverable = bool(creative_deliverable)
        self.task_text = str(task_text or "").casefold()
        self._mutated_file_keys: set[str] = set()
        raw_id = str(task_id or "unassigned")
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", raw_id).strip("-.")[:72]
        if not safe_id:
            safe_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:20]
        self.workspace_root = Path(workspace_root).resolve()
        self.repo_root = Path(repo_root).resolve()
        self.cycle_id = safe_id
        self.root = self.workspace_root / "cycles" / safe_id
        self.files_root = self.root / "files"
        self.backups_root = self.root / "backups"
        self.manifest_path = self.root / "manifest.json"
        self.observations_path = self.root / "observations.jsonl"
        self.state_path = self.root / "state.json"
        self.cache_path = self.root / "read_cache.json"
        self.root.mkdir(parents=True, exist_ok=True)
        # Read-only source files are never copied into cycles/files. That tree
        # is created lazily only when an actual project file is staged for edit.
        self._files: dict[str, dict[str, Any]] = {}
        self._read_cache: dict[str, dict[str, Any]] = {}
        self._load_manifest()
        try:
            cache_payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(cache_payload, dict):
                self._read_cache = cache_payload
        except (OSError, ValueError, TypeError):
            self._read_cache = {}

    def _load_manifest(self) -> None:
        try:
            payload = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            rows = payload.get("files", {})
            if isinstance(rows, dict):
                self._files = {
                    str(key): dict(value) for key, value in rows.items()
                    if isinstance(value, Mapping)
                }
                self._refresh_mutated_file_keys()
        except (OSError, ValueError, TypeError):
            self._files = {}
            self._mutated_file_keys = set()

    def _refresh_mutated_file_keys(self) -> None:
        """Restore the set of files already changed in this task cycle."""
        mutated = set()
        for key, record in self._files.items():
            staged_rel = str(record.get("staged_path") or "")
            staged = self.workspace_root / staged_rel
            if not staged.is_file():
                continue
            try:
                staged_hash = self._sha256(staged)
            except OSError:
                continue
            if (
                not record.get("original_existed")
                or staged_hash != record.get("original_sha256")
            ):
                mutated.add(key)
        self._mutated_file_keys = mutated

    def _creative_scope_result(self, target: Path) -> dict[str, Any] | None:
        """Block project/code edits that are clearly unrelated to a requested story."""
        if not self.creative_deliverable:
            return None
        try:
            relative = target.relative_to(self.workspace_root).as_posix()
            in_workspace = True
        except ValueError:
            in_workspace = False
            try:
                relative = target.relative_to(self.repo_root).as_posix()
            except ValueError:
                relative = str(target)
        suffix = target.suffix.casefold()
        looks_like_story_path = bool(_CREATIVE_PATH_RE.search(relative))
        # Any ordinary document created under the workspace is a valid home for
        # the requested story, even when the filename/folder does not happen to
        # contain a word like "story" or "chapter". Outside the workspace keep
        # the tighter story/explicitly-named-path rule so unrelated project docs
        # and code/config remain protected.
        allowed = (
            not target.name.startswith(".")
            and suffix in _CREATIVE_DOCUMENT_SUFFIXES
            and suffix != ".log"
            and (
                in_workspace
                or looks_like_story_path
                or self._task_requests_path(target)
            )
        )
        if allowed:
            return None
        return {
            "success": False,
            "status": "blocked",
            "error_type": "task_scope_mismatch",
            "rejected_path": str(target),
            "error": (
                "The current owner task requests one creative writing deliverable (a story/"
                "document). Do not edit unrelated project source, configuration, HTML or "
                "application files. Write or improve the requested story in a document file "
                "such as stories/<story-name>.md. Supporting reads remain allowed."
            ),
        }

    def _single_file_limit_result(self, key: str, target: Path) -> dict[str, Any] | None:
        """Block a second distinct deliverable when the owner explicitly requested one file."""
        if (
            self.max_mutated_files is None
            or key in self._mutated_file_keys
            or len(self._mutated_file_keys) < self.max_mutated_files
        ):
            return None
        existing = [
            str(self._files[item].get("original_path") or item)
            for item in sorted(self._mutated_file_keys)
            if item in self._files
        ]
        return {
            "success": False,
            "status": "blocked",
            "error_type": "single_deliverable_limit",
            "allowed_mutated_files": self.max_mutated_files,
            "already_modified_files": existing,
            "rejected_path": str(target),
            "error": (
                "The owner explicitly requested one deliverable file. This task has already "
                "modified its permitted result file; do not create or edit another project "
                "file. Continue improving the existing result file. Supporting reads remain allowed."
            ),
        }

    @staticmethod
    def _project_core(name: str) -> str:
        """Reduce a filename to the project stem, ignoring copy/version words."""
        stem = re.sub(r"(?:\.[A-Za-z0-9]{1,10})+$", "", str(name))
        core = re.sub(r"[^a-z0-9]+", "", stem.casefold())
        core = re.sub(r"(?:v|version|rev|revision)\d+", "", core)
        core = re.sub(
            r"(?:new|old|final|full|updated|update|impl|implementation|implemented|"
            r"draft|copy|backup|ready|complete|completed|fixed|verified|verification|"
            r"verify|check|checks|status|summary|notes?\d*|changelog|plans?|checklist|"
            r"specs?|patches?|patch|snippets?|extensions?|validation|acceptance|merge|test)",
            "",
            core,
        )
        return core or re.sub(r"[^a-z0-9]+", "", stem.casefold())

    @staticmethod
    def _is_auxiliary_name(name: str) -> bool:
        return bool(_AUXILIARY_NAME_RE.search(str(name)))

    @staticmethod
    def _is_document_name(name: str) -> bool:
        return Path(str(name)).suffix.casefold() in _DOCUMENT_SUFFIXES

    @staticmethod
    def _is_source_name(name: str) -> bool:
        return Path(str(name)).suffix.casefold() in _SOURCE_SUFFIXES

    @staticmethod
    def _looks_like_variant_name(name: str) -> bool:
        lowered = str(name).casefold()
        if lowered.endswith((".new", ".old", ".bak", ".copy", ".orig")):
            return True
        if _VARIANT_WORD_RE.search(lowered):
            return True
        # CamelCase copies such as RailBuilderCopy and plain sidecars like
        # projectnotes1 are also duplicates even without a separator.
        return any(
            token in lowered
            for token in (
                "copy", "backup", "final", "updated", "implemented", "draft",
                "verified", "verification", "checklist", "changelog", "notes",
                "snippet", "acceptance",
            )
        )

    def _task_requests_path(self, target: Path) -> bool:
        """True when the owner explicitly named this file in the task brief."""
        if not self.task_text:
            return False
        name = target.name.casefold()
        if name and name in self.task_text:
            return True
        for root in (self.workspace_root, self.repo_root):
            try:
                relative = target.relative_to(root).as_posix().casefold()
            except ValueError:
                continue
            if relative and relative in self.task_text:
                return True
        return False

    def _related_project_files(self, target: Path) -> tuple[list[Path], list[Path]]:
        """Return canonical project siblings and other source files in the folder."""
        related: list[Path] = []
        sources: list[Path] = []
        new_core = self._project_core(target.name)
        if not target.parent.is_dir():
            return related, sources
        # Never use the task's own cycle-control tree as a source of canonical files.
        if self._is_cycle_control_path(str(target.parent)):
            return related, sources
        for candidate in target.parent.iterdir():
            try:
                if not candidate.is_file() or candidate == target or candidate.name.startswith("."):
                    continue
            except OSError:
                continue
            if self._is_source_name(candidate.name) and not self._is_auxiliary_name(candidate.name):
                sources.append(candidate)
            core = self._project_core(candidate.name)
            if not new_core or not core:
                continue
            if new_core == core or (
                len(new_core) >= 5
                and len(core) >= 5
                and (new_core in core or core in new_core)
            ):
                related.append(candidate)
        target_suffix = target.suffix.casefold()

        def canonical_rank(candidate: Path) -> tuple[int, int, int, int, int, int]:
            core = self._project_core(candidate.name)
            return (
                0 if core == new_core else 1,
                0 if not self._is_auxiliary_name(candidate.name) else 1,
                0 if not self._looks_like_variant_name(candidate.name) else 1,
                0 if self._is_source_name(candidate.name) else 1,
                0 if candidate.suffix.casefold() == target_suffix else 1,
                len(candidate.name),
            )

        related.sort(key=canonical_rank)
        sources.sort(key=lambda candidate: (
            0 if not self._looks_like_variant_name(candidate.name) else 1,
            len(candidate.name),
        ))
        return related, sources

    def _duplicate_content_file(self, target: Path, content: Any) -> Path | None:
        """Find an existing sibling with byte-identical text under another name."""
        if not isinstance(content, str) or len(content.strip()) < 20:
            return None
        if not target.parent.is_dir():
            return None
        wanted = content.replace("\r\n", "\n").strip()
        if not wanted:
            return None
        for candidate in target.parent.iterdir():
            try:
                if not candidate.is_file() or candidate == target or candidate.name.startswith("."):
                    continue
                if candidate.stat().st_size > 2_000_000:
                    continue
                if candidate.suffix.casefold() not in _SOURCE_SUFFIXES | _DOCUMENT_SUFFIXES:
                    continue
                existing = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if existing.replace("\r\n", "\n").strip() == wanted:
                return candidate
        return None

    def _deliverable_guard_result(self, target: Path, content: Any) -> dict[str, Any] | None:
        """Stop version/notes/sidecar file explosion for implementation tasks.

        Editing an existing canonical file is always allowed. Creating a new file
        is only allowed when it is a genuinely new deliverable, not a copy, a
        numbered version, or a document that merely describes the work.
        """
        if not self.implementation_task or target.is_file():
            return None
        if self._task_requests_path(target):
            return None

        name = target.name
        is_variant = self._looks_like_variant_name(name)
        is_auxiliary = self._is_auxiliary_name(name) or self._is_document_name(name)
        related, _sources = self._related_project_files(target)

        if is_variant and related:
            canonical = related[0]
            return {
                "success": False,
                "status": "blocked",
                "error_type": "duplicate_deliverable",
                "rejected_path": str(target),
                "canonical_path": str(canonical),
                "error": (
                    "This would create a version/copy of an existing project file. "
                    "Kxko must improve the canonical file in place instead of creating "
                    "numbered versions, renamed copies, notes, checklists or verification files. "
                    "Use edit_file on the canonical path shown here, then run the relevant test."
                ),
            }

        if is_auxiliary and related:
            canonical = related[0]
            return {
                "success": False,
                "status": "blocked",
                "error_type": "auxiliary_artifact_not_deliverable",
                "rejected_path": str(target),
                "canonical_path": str(canonical),
                "error": (
                    "The owner asked for working implementation, not a description of it. "
                    "Do not create notes, status, checklist, verification, changelog, README, "
                    "summary or test sidecar files unless the owner explicitly named that file. "
                    "Implement the change in the canonical file shown here and verify it with "
                    "an existing test or a one-off command that creates no new project files."
                ),
            }

        duplicate = self._duplicate_content_file(target, content)
        if duplicate is not None:
            return {
                "success": False,
                "status": "blocked",
                "error_type": "duplicate_file_content",
                "rejected_path": str(target),
                "canonical_path": str(duplicate),
                "error": (
                    "The proposed new file is byte-for-byte identical to an existing project "
                    "file. Do not create renamed duplicates. Edit the existing canonical file "
                    "shown here instead."
                ),
            }
        return None

    def _write_json(self, path: Path, payload: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                             encoding="utf-8")
        os.replace(temporary, path)

    def _save_manifest(self, status: str | None = None) -> None:
        self._write_json(self.manifest_path, {
            "cycle_id": self.cycle_id,
            "task_id": self.cycle_id,
            "updated_at": time.time(),
            "status": status or "active",
            "files": self._files,
        })

    @property
    def _cycles_root(self) -> Path:
        return self.workspace_root / "cycles"

    def _is_cycle_control_path(self, raw_path: Any) -> bool:
        """True for paths inside the cycle bookkeeping folders.

        Tool calls must never address staged copies directly. Doing so bypasses
        the manifest, creates recursive ``cycles/...`` files, and makes the
        original file mapping impossible to recover.
        """
        if not isinstance(raw_path, str) or not raw_path.strip():
            return False
        expanded = Path(os.path.expandvars(raw_path.strip())).expanduser()
        candidates = [expanded] if expanded.is_absolute() else [
            self.workspace_root / expanded,
            self.repo_root / expanded,
        ]
        cycle_id = str(self.cycle_id).casefold()
        control_roots = [
            self._cycles_root.resolve(),
            (self.repo_root / "cycles").resolve(),
            # Historical path bugs staged files under workspace/files and
            # workspace/repo. Those are never project locations.
            (self.workspace_root / "files").resolve(),
            (self.workspace_root / "repo").resolve(),
        ]
        if cycle_id:
            control_roots.extend([
                (self._cycles_root / cycle_id).resolve(),
                (self.repo_root / "cycles" / cycle_id).resolve(),
            ])

        raw_parts = [
            part.casefold() for part in expanded.parts if part not in ("", ".")
        ]
        # Staged trees are addressed as files/repo/... or files/workspace/...
        # (and sometimes workspace/workspace/...). These prefixes only appear
        # because a tool call reused a staged path; they are never project paths.
        if not expanded.is_absolute() and len(raw_parts) >= 2:
            if raw_parts[0] == "files" and raw_parts[1] in {"repo", "workspace"}:
                return True
        for left, right in zip(raw_parts, raw_parts[1:]):
            if left == right and left in {"workspace", "repo"}:
                return True
        if cycle_id and cycle_id in raw_parts:
            return True

        for candidate in candidates:
            try:
                resolved = candidate.resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            parts = [part.casefold() for part in resolved.parts]
            if cycle_id and cycle_id in parts:
                return True
            for control_root in control_roots:
                if resolved == control_root or control_root in resolved.parents:
                    return True
            # A cycle directory is cycles/<id>; reject any descendant even when
            # an extra prefix was prepended before resolution.
            for index, part in enumerate(parts):
                if part != "cycles" or index + 1 >= len(parts):
                    continue
                if not cycle_id or parts[index + 1] == cycle_id:
                    return True
        return False

    def _resolve_target(self, raw_path: Any) -> Path | None:
        if not isinstance(raw_path, str) or not raw_path.strip():
            return None
        if self._is_cycle_control_path(raw_path):
            return None
        expanded = Path(os.path.expandvars(raw_path.strip())).expanduser()
        candidates: list[Path] = []
        if expanded.is_absolute():
            candidates.append(expanded)
        else:
            parts = expanded.parts
            workspace_name = self.workspace_root.name.casefold()
            # A repository-relative path that already starts with the workspace
            # folder (workspace/roblox_studio/x.lua) must not be prepended with
            # workspace_root a second time. Try the canonical repository-relative
            # location first so new files never land in workspace/workspace.
            if parts and parts[0].casefold() == workspace_name:
                candidates.extend([
                    self.repo_root / expanded,
                    self.workspace_root / Path(*parts[1:]),
                    self.workspace_root / expanded,
                ])
            else:
                candidates.extend([
                    self.workspace_root / expanded,
                    self.repo_root / expanded,
                ])
            if parts and parts[0].casefold() == self.repo_root.name.casefold():
                candidates.append(self.repo_root / Path(*parts[1:]))

        resolved_candidates: list[Path] = []
        seen: set[Path] = set()
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
                if resolved != self.repo_root and self.repo_root not in resolved.parents:
                    continue
                if self._is_cycle_control_path(str(resolved)):
                    continue
                if resolved in seen:
                    continue
                seen.add(resolved)
                resolved_candidates.append(resolved)
            except (OSError, RuntimeError, ValueError):
                continue

        for resolved in resolved_candidates:
            if resolved.is_file():
                return resolved
        if not resolved_candidates:
            return None
        if not expanded.is_absolute():
            first = expanded.parts[0].casefold() if expanded.parts else ""
            if first == self.repo_root.name.casefold():
                return resolved_candidates[0]
        # For a new file prefer a location whose parent already exists (the
        # real project folder) over a mistakenly nested duplicate path.
        for resolved in resolved_candidates:
            if resolved.parent.is_dir():
                return resolved
        return resolved_candidates[0]

    def _file_key(self, target: Path) -> str:
        # The workspace normally lives inside the repository. Check it first,
        # otherwise every workspace file is misclassified as a repo file.
        try:
            return "workspace:" + target.relative_to(self.workspace_root).as_posix()
        except ValueError:
            return "repo:" + target.relative_to(self.repo_root).as_posix()

    def _staged_relative(self, target: Path) -> str:
        try:
            relative = Path("workspace") / target.relative_to(self.workspace_root)
        except ValueError:
            relative = Path("repo") / target.relative_to(self.repo_root)
        return (Path("cycles") / self.cycle_id / "files" / relative).as_posix()

    @staticmethod
    def _with_target_path(
        name: str,
        arguments: dict[str, Any],
        wrapped: bool,
        file_args: dict[str, Any],
        target: Path,
    ) -> dict[str, Any]:
        rewritten_args = dict(file_args)
        rewritten_args["path"] = str(target)
        if not wrapped:
            return rewritten_args
        rewritten = dict(arguments)
        rewritten["arguments"] = rewritten_args
        return rewritten

    def _stage_existing(self, target: Path) -> dict[str, Any] | None:
        if not target.is_file():
            return None
        key = self._file_key(target)
        existing = self._files.get(key)
        staged_rel = str(existing.get("staged_path")) if existing else self._staged_relative(target)
        staged = self.workspace_root / staged_rel
        staged.parent.mkdir(parents=True, exist_ok=True)
        if not staged.is_file():
            shutil.copy2(target, staged)
        record = {
            "original_path": str(target),
            "staged_path": staged_rel,
            "original_existed": True,
            "original_sha256": self._sha256(target),
            "staged_sha256": self._sha256(staged),
        }
        self._files[key] = record
        self._save_manifest()
        return record

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _tool_identity(name: str, arguments: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
        if name == "invoke_capability":
            capability = str(arguments.get("name") or "").casefold()
            nested = arguments.get("arguments")
            return capability, nested if isinstance(nested, Mapping) else {}
        return name.casefold(), arguments

    @classmethod
    def _read_cache_key(cls, name: str, arguments: Mapping[str, Any]) -> str | None:
        identity, payload = cls._tool_identity(name, arguments)
        leaf = identity.rsplit(".", 1)[-1]
        cacheable = {
            "browser_search", "browser_open", "search_text", "directory_tree",
            "file_metadata", "file_hash", "extract_research_brief",
            "summarize_research", "inspect_blender_file", "list_files",
            "list_external_files",
        }
        if leaf not in cacheable:
            return None
        raw = json.dumps({"tool": identity, "arguments": payload},
                         sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _is_mutating_tool(name: str, arguments: Mapping[str, Any]) -> bool:
        identity, _payload = CycleWorkspace._tool_identity(name, arguments)
        leaf = identity.rsplit(".", 1)[-1]
        if leaf in {"read_file", "list_files", "list_external_files", "search_text",
                    "directory_tree", "file_metadata", "file_hash", "browser_search",
                    "browser_open", "extract_research_brief", "summarize_research",
                    "inspect_blender_file"}:
            return False
        if leaf in {"click", "type_text", "press_key"}:
            return True
        return leaf.startswith((
            "write_", "create_", "delete_", "remove_", "move_", "rename_",
            "install_", "update_", "uninstall_", "apply_", "set_", "edit_",
            "add_", "upload_", "run_", "execute_",
        ))

    def _save_read_cache(self) -> None:
        # Keep the most recent 120 observations; cache entries expire after 15 minutes.
        now = time.time()
        self._read_cache = {
            key: value for key, value in self._read_cache.items()
            if isinstance(value, Mapping) and now - float(value.get("timestamp", 0)) <= 900
        }
        # Full source text is cached only to avoid repeat reads, not as a second
        # project copy. Keep at most twelve bounded (<=1 MB) file-read entries.
        file_read_entries = [
            (key, value) for key, value in self._read_cache.items()
            if key.startswith("file-read:")
        ]
        if len(file_read_entries) > 12:
            oldest = sorted(
                file_read_entries,
                key=lambda item: float(item[1].get("timestamp", 0)),
            )
            for key, _value in oldest[:-12]:
                self._read_cache.pop(key, None)
        if len(self._read_cache) > 120:
            ordered = sorted(self._read_cache.items(),
                             key=lambda item: float(item[1].get("timestamp", 0)))
            self._read_cache = dict(ordered[-120:])
        self._write_json(self.cache_path, self._read_cache)

    def _cached_result(self, key: str) -> Any | None:
        entry = self._read_cache.get(key)
        if not isinstance(entry, Mapping) or time.time() - float(entry.get("timestamp", 0)) > 900:
            self._read_cache.pop(key, None)
            return None
        result = copy.deepcopy(entry.get("result"))
        if isinstance(result, Mapping):
            result = dict(result)
            result["cached_observation"] = True
            result["source"] = str(entry.get("source") or "cycle_workspace")
            result["note"] = "This successful observation is already recorded in this task cycle; no new tool call was made."
        return result

    def _file_read_cache_key(self, target: Path) -> str | None:
        """Fingerprint an unchanged source file without creating a staged duplicate."""
        try:
            stat = target.stat()
        except OSError:
            return None
        fingerprint = (
            str(target),
            int(stat.st_size),
            int(stat.st_mtime_ns),
        )
        raw = json.dumps(fingerprint, ensure_ascii=False, separators=(",", ":"))
        return "file-read:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _invalidate_read_cache(self) -> None:
        self._read_cache.clear()
        try:
            self._save_read_cache()
        except OSError:
            pass

    def _record_observation(self, name: str, arguments: Mapping[str, Any], result: Any) -> None:
        row = {
            "timestamp": time.time(),
            "tool": name,
            "arguments": _safe_value(arguments),
            "result": _safe_value(result),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            with self.observations_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        except OSError:
            # Observation persistence must never turn a successful real action
            # into a reported tool failure. The checkpoint writer retries state.
            return

    @staticmethod
    def _successful(result: Any) -> bool:
        if isinstance(result, Mapping):
            return result.get("success") is not False and result.get("ok") is not False and not result.get("error")
        return not (isinstance(result, str) and result.lstrip().casefold().startswith(("error:", "failed:")))

    @staticmethod
    def _read_content(result: Any) -> str | bytes | None:
        if isinstance(result, Mapping):
            for key in ("content", "text", "file_content"):
                value = result.get(key)
                if isinstance(value, (str, bytes)):
                    return value
        if isinstance(result, str) and not result.lstrip().startswith(("{", "[")):
            return result
        return None

    def _nested_file_action(self, name: str, arguments: Mapping[str, Any]):
        """Unwrap invoke_capability without changing the registered tool contract."""
        if name != "invoke_capability" or not isinstance(arguments, Mapping):
            return None
        capability = str(arguments.get("name") or "")
        nested = arguments.get("arguments")
        if capability.rsplit(".", 1)[-1] in {
            "read_file", "write_file", "edit_file", "patch_file"
        } and isinstance(nested, Mapping):
            return capability, dict(nested), True
        return None

    def execute(self, executor, name: str, arguments: dict[str, Any]):
        """Execute a file action against the cycle copy, preserving its original target."""
        nested = self._nested_file_action(name, arguments)
        if nested:
            file_name, file_args, wrapped = nested
        else:
            file_name, file_args, wrapped = name, dict(arguments), False
        leaf = file_name.rsplit(".", 1)[-1]
        cache_key = self._read_cache_key(name, arguments)
        if cache_key:
            cached = self._cached_result(cache_key)
            if cached is not None:
                self._record_observation(name, arguments, cached)
                return cached

        if leaf not in {"read_file", "write_file", "edit_file", "patch_file"}:
            result = executor(name, arguments)
            if self._successful(result) and cache_key:
                self._read_cache[cache_key] = {
                    "timestamp": time.time(),
                    "result": _safe_value(result),
                }
                try:
                    self._save_read_cache()
                except OSError:
                    pass
            elif self._successful(result) and self._is_mutating_tool(name, arguments):
                self._invalidate_read_cache()
            self._record_observation(name, arguments, result)
            return result

        target = self._resolve_target(file_args.get("path"))
        if target is None:
            if self._is_cycle_control_path(file_args.get("path")):
                result = {
                    "success": False,
                    "status": "blocked",
                    "error_type": "cycle_control_path",
                    "error": (
                        "Do not address files inside workspace/cycles directly. "
                        "Use the original project path; the cycle workspace manages "
                        "the staged copy automatically."
                    ),
                }
            else:
                result = executor(name, arguments)
            self._record_observation(name, arguments, result)
            return result

        key = self._file_key(target)
        record = self._files.get(key)
        if leaf in {"write_file", "edit_file", "patch_file"}:
            scope_result = self._creative_scope_result(target)
            if scope_result is not None:
                self._record_observation(name, arguments, scope_result)
                return scope_result
            limit_result = self._single_file_limit_result(key, target)
            if limit_result is not None:
                self._record_observation(name, arguments, limit_result)
                return limit_result
        if leaf == "read_file" and record is None:
            # A supporting source read is an observation, not a deliverable.
            # Read the original path directly and cache small results in the
            # task's single read_cache.json instead of copying every inspected
            # file into cycles/files. If the owner later edits this target,
            # _stage_existing creates exactly one working copy at that point.
            read_cache_key = self._file_read_cache_key(target)
            if read_cache_key:
                cached = self._cached_result(read_cache_key)
                if cached is not None:
                    self._record_observation(name, arguments, cached)
                    return cached

            read_result = executor(
                name,
                self._with_target_path(name, arguments, wrapped, file_args, target),
            )
            if self._successful(read_result) and isinstance(read_result, Mapping):
                content = self._read_content(read_result)
                # read_file is a text operation. Do not put binary/non-JSON
                # payloads into the persistent task cache.
                content_size = (
                    len(content.encode("utf-8"))
                    if isinstance(content, str) else 1_000_001
                )
                current_key = self._file_read_cache_key(target)
                if (
                    read_cache_key
                    and current_key == read_cache_key
                    and content_size <= 1_000_000
                ):
                    # Keep exact text in the one task cache; _safe_value would
                    # truncate it and turn a cache hit into a partial source read.
                    self._read_cache[read_cache_key] = {
                        "timestamp": time.time(),
                        "source": "cycle_read_cache",
                        "result": dict(read_result),
                    }
                    try:
                        self._save_read_cache()
                    except OSError:
                        pass
            self._record_observation(name, arguments, read_result)
            return read_result

        record = self._files.get(key)
        if leaf == "read_file":
            if record:
                staged = self.workspace_root / str(record.get("staged_path") or "")
                if staged.is_file():
                    current_hash = self._sha256(target) if target.is_file() else None
                    expected_hash = record.get("original_sha256")
                    if current_hash == expected_hash:
                        try:
                            cached_content = staged.read_text(encoding="utf-8")
                            result = {
                                "success": True,
                                "content": cached_content,
                                "cached_observation": True,
                                "source": "cycle_workspace",
                                "note": "Returned the existing cycle copy; no source-file read was repeated.",
                            }
                            self._record_observation(name, arguments, result)
                            return result
                        except (OSError, UnicodeError):
                            pass
                    else:
                        result = {
                            "success": False,
                            "status": "conflict",
                            "error": "The original file changed outside this cycle. The staged copy was preserved; do not overwrite either version.",
                            "original_path": str(target),
                            "staged_path": str(record.get("staged_path")),
                        }
                        self._record_observation(name, arguments, result)
                        return result
            result = executor(name, arguments)
            if self._successful(result):
                content = self._read_content(result)
                if content is not None:
                    staged_rel = str(record.get("staged_path")) if record else self._staged_relative(target)
                    staged = self.workspace_root / staged_rel
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    if isinstance(content, bytes):
                        staged.write_bytes(content)
                    else:
                        staged.write_text(content, encoding="utf-8")
                    self._files[key] = {
                        "original_path": str(target),
                        "staged_path": staged_rel,
                        "original_existed": target.is_file(),
                        "original_sha256": self._sha256(target) if target.is_file() else None,
                        "staged_sha256": self._sha256(staged),
                    }
                    self._save_manifest()
            self._record_observation(name, arguments, result)
            return result

        if leaf in {"edit_file", "patch_file"} and record is None:
            record = self._stage_existing(target)
            if record is None:
                result = {"success": False, "error": "Cycle staging cannot edit a file that has not been read or staged."}
                self._record_observation(name, arguments, result)
                return result
        elif leaf == "write_file" and record is None:
            guard_result = self._deliverable_guard_result(
                target, file_args.get("content")
            )
            if guard_result is not None:
                self._record_observation(name, arguments, guard_result)
                return guard_result
            record = {
                "original_path": str(target),
                "staged_path": self._staged_relative(target),
                "original_existed": target.is_file(),
                "original_sha256": self._sha256(target) if target.is_file() else None,
                "staged_sha256": None,
            }
            if record["original_existed"]:
                result = {"success": False, "error": "The original target already exists; read it first and use edit_file."}
                self._record_observation(name, arguments, result)
                return result
            self._files[key] = record
            self._save_manifest()

        staged_rel = str(record["staged_path"])
        staged = self.workspace_root / staged_rel
        before_hash = self._sha256(staged) if staged.is_file() else None
        staged_args = dict(file_args)
        staged_args["path"] = staged_rel
        if wrapped:
            rewritten = dict(arguments)
            rewritten["arguments"] = staged_args
            result = executor(name, rewritten)
        else:
            result = executor(name, staged_args)
        if self._successful(result):
            if staged.is_file():
                after_hash = self._sha256(staged)
                unchanged_from_previous = before_hash is not None and after_hash == before_hash
                unchanged_from_original = (
                    bool(record.get("original_existed"))
                    and after_hash == record.get("original_sha256")
                )
                if unchanged_from_previous or unchanged_from_original:
                    result = {
                        "success": False,
                        "status": "blocked",
                        "error_type": "unchanged_file_edit",
                        "path": str(target),
                        "error": (
                            "The proposed edit did not improve the existing file: its contents are "
                            "unchanged from the previous staged version or original. Read the actual "
                            "source, compare it against the owner's acceptance criteria, and make a "
                            "substantive, working improvement in this same file. Do not create a copy, "
                            "placeholder, feature-list document or sidecar artifact."
                        ),
                    }
                else:
                    record["staged_sha256"] = after_hash
                    self._files[key] = record
                    self._save_manifest()
                    if (
                        not record.get("original_existed")
                        or after_hash != record.get("original_sha256")
                    ):
                        self._mutated_file_keys.add(key)
                    self._invalidate_read_cache()
            else:
                result = {
                    "success": False,
                    "status": "error",
                    "error_type": "staged_file_missing",
                    "path": str(target),
                    "error": "The staged result file was not created by the file operation.",
                }
        self._record_observation(name, arguments, result)
        return result

    def checkpoint(self, snapshot: Mapping[str, Any]) -> None:
        messages = snapshot.get("messages") or []
        summary = []
        for message in messages[-40:]:
            if not isinstance(message, Mapping):
                continue
            if message.get("role") == "tool":
                summary.append({
                    "role": "tool",
                    "name": message.get("name"),
                    "content": _safe_value(str(message.get("content") or "")[:5000]),
                })
            elif message.get("role") == "assistant" and message.get("content"):
                summary.append({"role": "assistant", "content": _safe_value(str(message["content"])[:2000])})
        self._write_json(self.state_path, {
            "cycle_id": self.cycle_id,
            "status": snapshot.get("status", "active"),
            "reason": snapshot.get("reason"),
            "model": snapshot.get("model"),
            "turns": snapshot.get("turns", 0),
            "tool_calls": snapshot.get("tool_calls", 0),
            "updated_at": time.time(),
            "recent_work": summary,
            "files": list(self._files.values()),
            "instructions": (
                "Continue this task from the recorded observations and staged files. "
                "Do not repeat successful reads, research, or operations already documented. "
                "Inspect the staged copy before editing; original files are updated only "
                "after host-side completion verification."
            ),
        })
        self._save_manifest(str(snapshot.get("status") or "active"))

    def prompt_context(self) -> str:
        return (
            "\n\nACTIVE CYCLE WORKSPACE:\n"
            f"- Internal folder: workspace/cycles/{self.cycle_id}/ (managed automatically).\n"
            "- Address project files by their normal workspace-relative or repository-relative path.\n"
            "- Never pass a path containing workspace/cycles or a bare cycles/ prefix to a file tool.\n"
            "- Existing project files are staged automatically; continue editing the original path.\n"
            "- Keep all discoveries, decisions, generated files and test results in this task session.\n"
            "- The host copies staged repository files back only after completion is verified.\n"
            + (
                "- SINGLE-DELIVERABLE LIMIT: this task may create or modify only one distinct project file. Supporting reads are allowed; do not create sidecar docs, versions, scripts or extra tests.\n"
                if self.max_mutated_files == 1 else ""
            )
            + (
                "- CREATIVE DELIVERABLE SCOPE: deliver the requested story/document in a story or Markdown/text file. Do not edit unrelated code, configuration, HTML or old project files.\n"
                if self.creative_deliverable else ""
            )
            + "- This folder persists across model/provider handoffs and task resumes.\n"
            "- Keep working in this same active task session: do not stop after planning, research, or one tool call. Continue implementation, testing, and verification until complete or a genuine blocker, owner stop, or required approval prevents progress.\n"
        )

    def finalize(self) -> dict[str, Any]:
        """Copy verified staged repository files back, refusing concurrent source changes."""
        copied = []
        conflicts = []
        candidates = []
        for key, record in self._files.items():
            staged = self.workspace_root / str(record.get("staged_path") or "")
            original = Path(str(record.get("original_path") or "")).resolve()
            if not staged.is_file():
                continue
            if self._creative_scope_result(original) is not None:
                # Older checkpoints from before the scope guard may have staged
                # unrelated project edits. Never copy those back on completion.
                continue
            if original != self.repo_root and self.repo_root not in original.parents:
                continue
            staged_hash = self._sha256(staged)
            expected_hash = record.get("original_sha256")
            if original.is_file():
                current_hash = self._sha256(original)
                if record.get("original_existed") and staged_hash == expected_hash:
                    # A read-only observation must never rewrite the source file.
                    continue
                if not record.get("original_existed"):
                    conflicts.append({"path": str(original), "reason": "new_target_created_during_cycle"})
                    continue
                if expected_hash and current_hash != expected_hash:
                    conflicts.append({"path": str(original), "reason": "original_changed_during_cycle"})
                    continue
            elif record.get("original_existed"):
                if staged_hash == expected_hash:
                    continue
                conflicts.append({"path": str(original), "reason": "original_disappeared_during_cycle"})
                continue
            candidates.append((key, record, staged, original))
        if self.max_mutated_files is not None and len(candidates) > self.max_mutated_files:
            self._save_manifest("single_deliverable_limit")
            return {
                "success": False,
                "copied_back": [],
                "conflicts": [],
                "error_type": "single_deliverable_limit",
                "allowed_mutated_files": self.max_mutated_files,
                "changed_files": [str(item[3]) for item in candidates],
                "cycle_folder": str(self.root),
            }
        if conflicts:
            self._save_manifest("commit_conflict")
            return {"success": False, "copied_back": [], "conflicts": conflicts,
                    "cycle_folder": str(self.root)}
        for key, record, staged, original in candidates:
            if original.is_file():
                backup = self.backups_root / Path(str(key).split(":", 1)[-1])
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original, backup)
            original.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=original.name + ".", suffix=".cycle-tmp", dir=str(original.parent))
            os.close(fd)
            try:
                shutil.copy2(staged, temp_name)
                os.replace(temp_name, original)
            finally:
                try:
                    Path(temp_name).unlink(missing_ok=True)
                except OSError:
                    pass
            copied.append(str(original))
        self._save_manifest("completed" if not conflicts else "completed_with_conflicts")
        return {"success": not conflicts, "copied_back": copied, "conflicts": conflicts,
                "cycle_folder": str(self.root)}
