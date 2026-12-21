"""Add an exact-text edit_script operation and stop repeated script reads.

Run once from the Kxko project folder:  py patch_12_roblox_edit_script.py

Problem: write_script needs the whole script as text. The model cannot reliably
reproduce a 190-line script, so it kept reading the same script and never edited.
Preflight also accepted the same read_script again and again.

Changes:
- Plugin: edit_script replaces one exact snippet in an existing script. It refuses
  if old_text is missing or matches more than once.
- Bridge: edit_script is allowlisted and its text fields are size-checked.
- kxko.py: the decision prompts describe edit_script; preflight requires a prior
  read of the exact script before an edit; a repeated read of the same script is
  redirected to another existing script or to Explorer.

Limit: after an edit, Kxko does not force a verification read. A verification read
of the same script may be redirected once by the repeated-read guard.

Files are checked before anything is written. Each changed file gets a .bak.
"""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
PLUGIN = ROOT / "roblox_studio" / "RobloxStudioBridge.plugin.lua"
BRIDGE = ROOT / "roblox_studio_bridge.py"
KXKO = ROOT / "kxko.py"
MARKER = 'operation == "edit_script"'

# Each entry: (file, old text, new text). Every old text must occur exactly once.
EDITS = {
    PLUGIN: [
        (
            '    elseif op == "write_script" then\n',
            '''    elseif op == "edit_script" then
        local target = resolvePath(args.path)
        if not target or not (target:IsA("Script") or target:IsA("LocalScript") or target:IsA("ModuleScript")) then
            error("Script not found at the requested Explorer path")
        end
        local oldText, newText = args.old_text, args.new_text
        if type(oldText) ~= "string" or oldText == "" or type(newText) ~= "string" then
            error("edit_script requires non-empty old_text and a new_text string")
        end
        local source = target.Source
        local first, last = string.find(source, oldText, 1, true)
        if not first then
            error("old_text was not found in the script; read the script again and copy the exact text")
        end
        if string.find(source, oldText, last + 1, true) then
            error("old_text matches more than once; include more surrounding lines so it is unique")
        end
        local updated = string.sub(source, 1, first - 1) .. newText .. string.sub(source, last + 1)
        if #updated > 50000 then error("Edited script would exceed 50 KB") end
        target.Source = updated
        return {success = true, path = target:GetFullName(), bytes = #updated, edited = true}
    elseif op == "write_script" then
''',
        ),
    ],
    BRIDGE: [
        (
            '    "write_script", "update_instance", "delete_instance", "output", "playtest",\n}',
            '    "write_script", "edit_script", "update_instance", "delete_instance", "output", "playtest",\n}',
        ),
        (
            '        if operation in {"read_script", "write_script", "update_instance", "delete_instance"}:',
            '        if operation in {"read_script", "write_script", "edit_script", "update_instance", "delete_instance"}:',
        ),
        (
            '        if operation == "update_instance":\n',
            '''        if operation == "edit_script":
            old_text = arguments.get("old_text")
            new_text = arguments.get("new_text")
            if not isinstance(old_text, str) or not old_text or len(old_text.encode("utf-8")) > 20000:
                raise ValueError(
                    "edit_script requires arguments.old_text: a non-empty string of at most 20 KB "
                    "copied exactly from the existing script."
                )
            if not isinstance(new_text, str) or len(new_text.encode("utf-8")) > 20000:
                raise ValueError("edit_script requires arguments.new_text as a string of at most 20 KB.")
        if operation == "update_instance":
''',
        ),
    ],
    KXKO: [
        (
            '"write_script", "output", "playtest"}:',
            '"write_script", "edit_script", "output", "playtest"}:',
        ),
        (
            'if action["operation"] in {"read_script", "write_script", "update_instance", "delete_instance"}:',
            'if action["operation"] in {"read_script", "write_script", "edit_script", "update_instance", "delete_instance"}:',
        ),
        (
            "Supported operations: status, explorer, read_script, create_instance, update_instance, delete_instance, write_script, output and playtest.",
            "Supported operations: status, explorer, read_script, create_instance, update_instance, delete_instance, write_script, edit_script, output and playtest. edit_script replaces one exact snippet of an existing script (arguments: path, old_text, new_text); old_text must match exactly once, so prefer it for small changes.",
        ),
        (
            "Supported operations: status, explorer, read_script, create_instance, update_instance, delete_instance, write_script, output, and playtest.",
            "Supported operations: status, explorer, read_script, create_instance, update_instance, delete_instance, write_script, edit_script, output, and playtest.",
        ),
        (
            "use write_script to create a complete replacement for an existing Script, LocalScript or ModuleScript.",
            "use write_script to create a complete replacement for an existing Script, LocalScript or ModuleScript. For small changes prefer edit_script with arguments {\"path\": ..., \"old_text\": \"exact existing text\", \"new_text\": \"replacement\"}; old_text must appear exactly once in the script.",
        ),
        (
            '            if studio_operation in {"read_script", "write_script"}:',
            '            if studio_operation in {"read_script", "write_script", "edit_script"}:',
        ),
        (
            "        # Deterministic Studio preflight: script paths must be present in the",
            '''        # Repeated-read guard: the same script read twice in a row is redirected
        # to another existing script, or to Explorer, so the next step can edit.
        if roblox_game_scope and kind == "roblox_studio" and action.get("operation") == "read_script":
            try:
                repeat_args = json.loads(action.get("arguments", "{}"))
            except (TypeError, ValueError):
                repeat_args = {}
            cached_read = context.get("previous_roblox_script_read")
            cached_read_path = None
            if isinstance(cached_read, dict):
                try:
                    cached_read_path = json.loads(cached_read.get("path", "{}")).get("path")
                except (TypeError, ValueError, AttributeError):
                    cached_read_path = None
            if cached_read_path and repeat_args.get("path") == cached_read_path:
                fresh_paths = [
                    path for path in roblox_verified_script_paths(context.get("previous_roblox_explorer"))
                    if path != cached_read_path
                ]
                if fresh_paths:
                    action = {
                        "type": "roblox_studio",
                        "operation": "read_script",
                        "arguments": json.dumps({"path": fresh_paths[0]}, separators=(",", ":")),
                    }
                    decision["summary"] = (
                        "That script was already read; inspecting another existing script. "
                        "To change a script, use edit_script with exact old_text and new_text."
                    )
                else:
                    action = {
                        "type": "roblox_studio",
                        "operation": "explorer",
                        "arguments": json.dumps({"root_path": "game", "max_depth": 5}),
                    }
                    decision["summary"] = "That script was already read; refreshing the Explorer snapshot."
                decision["action"] = action
                print("ROBLOX REPEAT READ GUARD: redirected a repeated read_script.")

        # Deterministic Studio preflight: script paths must be present in the''',
        ),
        (
            '                elif studio_operation == "write_script":',
            '''                elif studio_operation == "edit_script":
                    cached_read = context.get("previous_roblox_script_read")
                    cached_path = None
                    if isinstance(cached_read, dict):
                        try:
                            cached_path = json.loads(cached_read.get("path", "{}")).get("path")
                        except (TypeError, ValueError, AttributeError):
                            cached_path = None
                    if cached_path != target_path:
                        action = {
                            "type": "roblox_studio",
                            "operation": "read_script",
                            "arguments": json.dumps({"path": target_path}),
                        }
                        decision["action"] = action
                        decision["summary"] = (
                            "Preflight requires reading the exact existing script before editing its text."
                        )
                        kind = "roblox_studio"
                        print("ROBLOX SCRIPT PREFLIGHT: forcing exact existing-script read before edit_script.")
                elif studio_operation == "write_script":''',
        ),
    ],
}


def main():
    for path in EDITS:
        if not path.exists():
            raise SystemExit(str(path.name) + " not found next to this script.")

    prepared = {}
    for path, edits in EDITS.items():
        raw = path.read_text(encoding="utf-8")
        crlf = "\r\n" in raw
        source = raw.replace("\r\n", "\n")
        if MARKER in source:
            print("Patch already applied to", path.name, "- nothing changed.")
            return
        for old, _new in edits:
            count = source.count(old)
            if count != 1:
                raise SystemExit(
                    "Anchor found " + str(count) + " times in " + path.name + ", expected 1. "
                    "The file differs from what this patch expects; nothing was changed."
                )
        patched = source
        for old, new in edits:
            patched = patched.replace(old, new)
        prepared[path] = (patched, crlf)

    for path, (patched, crlf) in prepared.items():
        shutil.copyfile(path, path.with_name(path.name + ".bak"))
        output = patched.replace("\n", "\r\n") if crlf else patched
        path.write_text(output, encoding="utf-8")
        print("Patched", path.name, "(backup:", path.name + ".bak)")
    print("Next: restart Roblox Studio so the plugin reloads, then restart Kxko.")


if __name__ == "__main__":
    main()
