"""Patch desktop_tools.py so Kxko never types into account-creation windows.

Run once from the Kxko project folder:  py patch_09_account_gate.py

Problem: the blocklist only covered sign-in and banking words. A sign-up or
registration page was allowed, so Kxko could create accounts without asking.

Fix:
1. Windows whose titles look like sign-up or registration pages (English and
   German) are blocked for typing and clicking, like sign-in windows.
2. The desktop prompt states the rule: never create accounts. If a page needs one,
   stop and ask the owner with phone_question.

Limit: this is a title check, so a sign-up form with a neutral title is not caught.
Owner approval for account creation still needs a dedicated permission flow via
the phone bridge. That is a separate change.

The script refuses to run unless each anchor matches exactly once, writes
desktop_tools.py.bak first, and does nothing if already applied.
"""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "desktop_tools.py"
MARKER = '"create account",'

OLD_BLOCKLIST_END = '    "paypal", "sign in", "credential", "2fa", "verification",\n)'
NEW_BLOCKLIST_END = (
    '    "paypal", "sign in", "credential", "2fa", "verification",\n'
    '    "sign up", "signup", "register", "registrier", "create account",\n'
    '    "konto erstellen", "neues konto", "account erstellen",\n'
    ')'
)

OLD_PROMPT_LINE = "- Never enter passwords, codes or personal data.\n"
NEW_PROMPT_LINE = (
    "- Never enter passwords, codes or personal data.\n"
    "- Never create accounts or sign up anywhere. If a page needs an account, stop, "
    "do not type anything, and ask the owner with phone_question.\n"
)


def main():
    if not TARGET.exists():
        raise SystemExit("desktop_tools.py not found next to this script.")

    raw = TARGET.read_text(encoding="utf-8")
    crlf = "\r\n" in raw
    source = raw.replace("\r\n", "\n")

    if MARKER in source:
        print("Patch already applied. Nothing changed.")
        return

    for anchor in (OLD_BLOCKLIST_END, OLD_PROMPT_LINE):
        count = source.count(anchor)
        if count != 1:
            raise SystemExit(
                "Anchor found " + str(count) + " times, expected 1. "
                "desktop_tools.py differs from what this patch expects; nothing was changed."
            )

    patched = source.replace(OLD_BLOCKLIST_END, NEW_BLOCKLIST_END)
    patched = patched.replace(OLD_PROMPT_LINE, NEW_PROMPT_LINE)

    shutil.copyfile(TARGET, TARGET.with_name("desktop_tools.py.bak"))
    output = patched.replace("\n", "\r\n") if crlf else patched
    TARGET.write_text(output, encoding="utf-8")
    print("Patched desktop_tools.py. Backup saved as desktop_tools.py.bak.")


if __name__ == "__main__":
    main()
