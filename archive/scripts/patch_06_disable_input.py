from pathlib import Path
import shutil

p = Path("kxko.py")
src = p.read_text(encoding="utf-8-sig")
shutil.copy2(p, "kxko.py.backup_06")

old = 'def watch_windows_input(stop_watcher, poll_seconds=0.1):\n    """Pause autonomy after any manual mouse or keyboard activity."""\n'
assert src.count(old) == 1, "watcher header not found"
new = old + "    return  # Input watching disabled at owner request.\n"
src = src.replace(old, new, 1)

p.write_text(src, encoding="utf-8")
print("Patch 06 applied. Backup: kxko.py.backup_06")
