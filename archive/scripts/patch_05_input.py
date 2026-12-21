from pathlib import Path
import shutil

p = Path("kxko.py")
src = p.read_text(encoding="utf-8-sig")
shutil.copy2(p, "kxko.py.backup_05")

# 1. Replace the input pause with a temporary app-use block.
start = src.index("def pause_for_user_input():")
end = src.index("def watch_windows_input(", start)
new_pause = r'''APP_BLOCK_SECONDS = 300
APP_BLOCK_UNTIL = 0.0


def pause_for_user_input():
    """Owner input only blocks opening apps for a short time. Autonomy continues."""
    global APP_BLOCK_UNTIL
    APP_BLOCK_UNTIL = time.monotonic() + APP_BLOCK_SECONDS
    print("\nOwner input detected. Kxko will not open applications for a while.")


'''
src = src[:start] + new_pause + src[end:]

# 2. Keep the watcher running after input is seen.
old_watch = "            pause_for_user_input()\n            return\n"
assert src.count(old_watch) == 1, "watcher block not found"
src = src.replace(old_watch, "            pause_for_user_input()\n", 1)

# 3. Reject opening apps while the owner is using the computer.
old_app = 'def application_action(action):\n    global LAST_KXKO_APP_NAME\n    kind = action.get("type")\n'
assert src.count(old_app) == 1, "application_action header not found"
new_app = old_app + r'''
    if kind == "open_application" and time.monotonic() < APP_BLOCK_UNTIL:
        return "Rejected: the owner is using the computer, so Kxko will not open applications right now."
'''
src = src.replace(old_app, new_app, 1)

p.write_text(src, encoding="utf-8")
print("Patch 05 applied. Backup: kxko.py.backup_05")
