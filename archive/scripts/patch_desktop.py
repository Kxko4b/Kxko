from pathlib import Path
import shutil

p = Path("kxko.py")
src = p.read_text(encoding="utf-8-sig")
shutil.copy2(p, "kxko.py.backup_desktop")

def once(old, new):
    global src
    count = src.count(old)
    if count != 1:
        raise SystemExit("Expected 1 match, found " + str(count) + " for: " + old[:70] + "\nNo changes made.")
    src = src.replace(old, new, 1)

once("import vision_tools\n",
     "import vision_tools\n"
     "from desktop_tools import desktop_action, DESKTOP_ACTION_FIELDS, DESKTOP_PROMPT\n"
     "DESKTOP_BUDGET = {\"used\": 0}\n")

once("def validate_action(action):",
     "ACTION_FIELDS.update(DESKTOP_ACTION_FIELDS)\n\n\ndef validate_action(action):")

once('        "blender_project_id": 32,\n    }',
     '        "blender_project_id": 32,\n        "text": 1000,\n        "key": 40,\n        "button": 10,\n    }')

once('    for field in expected - {"type", "id"}:\n',
     '    for coord in ("x", "y"):\n'
     '        if coord in action and (isinstance(action[coord], bool) or not isinstance(action[coord], int)):\n'
     '            raise ValueError("Field \'" + coord + "\' must be an integer.")\n'
     '    for field in expected - {"type", "id", "x", "y"}:\n')

once('    if kind in ("browser_search", "browser_open"):\n        print("BROWSER',
     '    if kind in DESKTOP_ACTION_FIELDS:\n'
     '        result = desktop_action(action, CONFIG, DESKTOP_BUDGET)\n'
     '        if result is not None:\n'
     '            return result\n\n'
     '    if kind in ("browser_search", "browser_open"):\n        print("BROWSER')

once("    cycle_start = time.perf_counter()\n",
     "    cycle_start = time.perf_counter()\n    DESKTOP_BUDGET[\"used\"] = 0\n")

once("INTERNET RESEARCH:\n",
     "DESKTOP CONTROL (guarded; dry run may be active):\n"
     "move_mouse: {\"type\":\"move_mouse\",\"x\":100,\"y\":200}\n"
     "click: {\"type\":\"click\",\"x\":100,\"y\":200,\"button\":\"left\"}\n"
     "type_text: {\"type\":\"type_text\",\"text\":\"text to type\"}\n"
     "press_key: {\"type\":\"press_key\",\"key\":\"enter\"}  (enter, tab, escape, backspace, space, arrows, home, end, pageup, pagedown)\n"
     "launch_program: {\"type\":\"launch_program\",\"name\":\"Program name\",\"reason\":\"why\"}  (only the owner's list)\n"
     "Never enter passwords or personal data. Never send messages, submit forms, buy, delete or change settings.\n\n"
     "INTERNET RESEARCH:\n")

p.write_text(src, encoding="utf-8")
print("Desktop patch applied. Backup: kxko.py.backup_desktop")
