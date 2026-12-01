"""Patch desktop_tools.py so input works in apps that a launched shortcut starts.

Run once from the Kxko project folder:  py patch_08_desktop_tracking.py

Problem: input was only allowed when the foreground window belonged to the exact
process ID that ShellExecute returned. Many apps start through a launcher that
exits or starts a child process, so the foreground window was never "tracked" and
every click, key and typed text was refused.

Fix: the foreground process counts as tracked when it is a tracked process or a
descendant of one (checked with a process snapshot). The desktop prompt also stops
advertising launch_program, which starts apps without tracking them.

Limit: if the launcher exits and the child is orphaned, its parent is gone and it
stays untracked. That case still needs a manual test on the Windows machine.

The script refuses to run unless each anchor matches exactly once, writes
desktop_tools.py.bak first, and does nothing if already applied.
"""

from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "desktop_tools.py"
MARKER = "def _is_tracked_process"

NEW_FUNCTIONS = '''TH32CS_SNAPPROCESS = 0x00000002


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


def _parent_map():
    """Map each process ID to its parent process ID (empty if unavailable)."""
    if os.name != "nt":
        return {}
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return {}
    parents = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return parents


def _is_tracked_process(pid):
    """True if pid was launched by Kxko or is a descendant of a launched process."""
    if pid in TRACKED_PROCESS_IDS:
        return True
    parents = _parent_map()
    seen = set()
    current = pid
    while current and current not in seen:
        seen.add(current)
        current = parents.get(current, 0)
        if current in TRACKED_PROCESS_IDS:
            return True
    return False


'''

OLD_CHECK = "        if foreground_pid is None or foreground_pid not in TRACKED_PROCESS_IDS:"
NEW_CHECK = "        if foreground_pid is None or not _is_tracked_process(foreground_pid):"

OLD_TITLE = "def _foreground_title():"

OLD_PROMPT_LINE = (
    'launch_program: {"type":"launch_program","name":"Program name","reason":"why"}'
    "  (only programs on the owner's list)\n"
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

    for anchor in (OLD_CHECK, OLD_TITLE, OLD_PROMPT_LINE):
        count = source.count(anchor)
        if count != 1:
            raise SystemExit(
                "Anchor found " + str(count) + " times, expected 1. "
                "desktop_tools.py differs from what this patch expects; nothing was changed."
            )

    patched = source.replace(OLD_CHECK, NEW_CHECK)
    patched = patched.replace(OLD_TITLE, NEW_FUNCTIONS + OLD_TITLE)
    patched = patched.replace(OLD_PROMPT_LINE, "")

    shutil.copyfile(TARGET, TARGET.with_name("desktop_tools.py.bak"))
    output = patched.replace("\n", "\r\n") if crlf else patched
    TARGET.write_text(output, encoding="utf-8")
    print("Patched desktop_tools.py. Backup saved as desktop_tools.py.bak.")
    print("Next: open an app with open_application, then check that click and type_text reach it.")


if __name__ == "__main__":
    main()
