"""Stop Kxko from stalling when the model keeps proposing a blocked action.

Run once from the Kxko project folder:  py patch_10_loop_fallback.py

Observed in the cycle log:
- The model repeated browser_search and open_application. The repetition check
  rejected them, and after five attempts the cycle ended as a failure. Three of
  those in a row trigger recovery mode, so Kxko stalled for long stretches.
- Repeating open_application relaunched an app that was already open.
- An invented action type ("create_robx_game") burned attempts.

Changes:
1. open_application returns "Already open" when the same app was launched last,
   instead of launching it again. This is a success, so the cycle moves on.
2. When a non-owner cycle runs out of attempts, Kxko runs one safe read-only
   fallback action (observe_desktop, get_active_window or list_applications,
   rotated by cycle number) instead of failing the cycle.
   Owner-message cycles still fail honestly, as before, so they are not silently
   replaced by an unrelated action.

Limit: the fallback is deliberately passive. It keeps the loop moving and gives
the model fresh observations, but it does not finish the task by itself.

The script refuses to run unless each anchor matches exactly once, writes
kxko.py.bak first, and does nothing if already applied.
"""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "kxko.py"
MARKER = "FALLBACK_ACTIONS = ["

OLD_LAUNCH = '        launch_result = launch_tracked_shortcut(app["path"])'
NEW_LAUNCH = (
    '        if LAST_KXKO_APP_NAME and LAST_KXKO_APP_NAME.casefold() == app["name"].casefold():\n'
    '            return ("Already open: " + app["name"] + ". Use observe_desktop or "\n'
    '                    "get_active_window to see it. Do not launch it again.")\n'
    '        launch_result = launch_tracked_shortcut(app["path"])'
)

OLD_CYCLE_DEF = "def autonomous_cycle(run_deadline=None):"
NEW_CYCLE_DEF = (
    "FALLBACK_ACTIONS = [\n"
    '    {"type": "observe_desktop"},\n'
    '    {"type": "get_active_window"},\n'
    '    {"type": "list_applications"},\n'
    "]\n\n\n"
    + OLD_CYCLE_DEF
)

OLD_BLOCKED_END = (
    "        sync_phone_outbox()\n"
    "\n"
    '        print("\\nACTION BLOCKED. No valid decision was produced within the configured attempt limit.")\n'
    '        print("Total elapsed:", round(time.perf_counter() - cycle_start, 2), "seconds")\n'
    "        return False\n"
)
NEW_BLOCKED_END = (
    "        sync_phone_outbox()\n"
    "\n"
    "        if phone_messages:\n"
    '            print("\\nACTION BLOCKED. No valid decision was produced within the configured attempt limit.")\n'
    '            print("Total elapsed:", round(time.perf_counter() - cycle_start, 2), "seconds")\n'
    "            return False\n"
    "\n"
    "        fallback = FALLBACK_ACTIONS[cycle_number % len(FALLBACK_ACTIONS)]\n"
    '        print("\\nFALLBACK ACTION after repeated rejected decisions:", fallback["type"])\n'
    "        action = fallback\n"
    "        decision = {\n"
    '            "goal": "Keep the cycle moving with a safe read-only observation.",\n'
    '            "summary": "Fallback after repeated rejected decisions.",\n'
    '            "action": fallback,\n'
    '            "phone_reply": None,\n'
    "        }\n"
    "        failure_signature = action_failure_signature(action)\n"
)


def main():
    if not TARGET.exists():
        raise SystemExit("kxko.py not found next to this script.")

    raw = TARGET.read_text(encoding="utf-8")
    crlf = "\r\n" in raw
    source = raw.replace("\r\n", "\n")

    if MARKER in source:
        print("Patch already applied. Nothing changed.")
        return

    for anchor in (OLD_LAUNCH, OLD_CYCLE_DEF, OLD_BLOCKED_END):
        count = source.count(anchor)
        if count != 1:
            raise SystemExit(
                "Anchor found " + str(count) + " times, expected 1. "
                "kxko.py differs from what this patch expects; nothing was changed."
            )

    patched = source.replace(OLD_LAUNCH, NEW_LAUNCH)
    patched = patched.replace(OLD_CYCLE_DEF, NEW_CYCLE_DEF)
    patched = patched.replace(OLD_BLOCKED_END, NEW_BLOCKED_END)

    shutil.copyfile(TARGET, TARGET.with_name("kxko.py.bak"))
    output = patched.replace("\n", "\r\n") if crlf else patched
    TARGET.write_text(output, encoding="utf-8")
    print("Patched kxko.py. Backup saved as kxko.py.bak.")
    print("Next: run one cycle with --cycles 1 and check that a fallback runs instead of ACTION BLOCKED.")


if __name__ == "__main__":
    main()
