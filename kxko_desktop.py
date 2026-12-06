import json
import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox

STATE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "KxkoSync"
CMD = STATE / "desktop_command.json"
STATUS = STATE / "desktop_status.json"
LOG = STATE / "kxko_console.log"
MAX_VISIBLE_CYCLES = 30
INITIAL_TAIL_BYTES = 4 * 1024 * 1024
INITIAL_FALLBACK_BYTES = 300_000
CYCLE_MARKER = "KXKO CYCLE BRIEF"

BG = "#101318"
PANEL = "#191e26"
PANEL_ALT = "#202732"
BORDER = "#2b3441"
TEXT = "#edf1f6"
MUTED = "#8995a5"
ORANGE = "#3987f6"
ORANGE_HOVER = "#5b9cff"
GREEN = "#8fbaff"
RED = "#e07878"
MONO = "Arial"

def locate():
    options = [Path(os.environ["KXKO_HOME"])] if os.environ.get("KXKO_HOME") else []
    if getattr(sys, "frozen", False):
        options += [Path(sys.executable).resolve().parent, Path.home() / "Kxko"]
    else:
        options += [Path(__file__).resolve().parent]
    return next((p for p in options if (p / "sync_service.py").exists()), Path.home() / "Kxko")

ROOT = locate()


def select_initial_output(raw: str) -> str:
    """Return a bounded initial log view containing at most 30 cycle sections."""
    positions = []
    cursor = 0
    while True:
        pos = raw.find(CYCLE_MARKER, cursor)
        if pos < 0:
            break
        positions.append(pos)
        cursor = pos + len(CYCLE_MARKER)
    if len(positions) >= MAX_VISIBLE_CYCLES:
        return raw[positions[-MAX_VISIBLE_CYCLES]:]
    return raw[-INITIAL_FALLBACK_BYTES:]


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Kxko · Control Center")
        self.root.geometry("1180x790")
        self.root.minsize(940, 680)
        self.root.configure(bg=BG)
        self._rounding_job = None
        self.root.bind("<Map>", lambda _event: self._apply_rounded_window())
        self.root.bind("<Configure>", self._schedule_rounding)
        self.offset = 0
        self.history = []
        self.history_index = 0
        self._configure_styles()
        self._build()
        self.refresh()
        self.load_initial_output()
        self.tail()

    def _configure_styles(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Alt.TFrame", background=PANEL_ALT)
        style.configure("TLabel", background=BG, foreground=TEXT, font=("Segoe UI", 10))
        style.configure("Panel.TLabel", background=PANEL, foreground=TEXT, font=("Segoe UI", 10))
        style.configure("Muted.Panel.TLabel", background=PANEL, foreground=MUTED, font=("Segoe UI", 8, "bold"))
        style.configure("Value.Panel.TLabel", background=PANEL, foreground=TEXT, font=("Segoe UI Semibold", 18))
        style.configure("Title.TLabel", background=BG, foreground=TEXT, font=("Segoe UI Semibold", 22))
        style.configure("Sub.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Sidebar.TFrame", background="#0b1424")
        style.configure("Sidebar.TLabel", background="#0b1424", foreground=TEXT, font=("Segoe UI", 10))
        style.configure("SidebarMuted.TLabel", background="#0b1424", foreground=MUTED, font=("Segoe UI", 8, "bold"))
        style.configure("TButton", background=PANEL_ALT, foreground=TEXT, borderwidth=0,
                        padding=(12, 9), font=("Segoe UI Semibold", 9))
        style.map("TButton", background=[("active", "#303b49"), ("disabled", "#222831")])
        style.configure("Accent.TButton", background=ORANGE, foreground="#101318",
                        borderwidth=0, padding=(14, 10), font=("Segoe UI Semibold", 9))
        style.map("Accent.TButton", background=[("active", ORANGE_HOVER)])
        style.configure("Danger.TButton", background="#3a272b", foreground="#f0a0a0",
                        borderwidth=0, padding=(12, 9), font=("Segoe UI Semibold", 9))
        style.map("Danger.TButton", background=[("active", "#503238")])

    def _panel(self, parent, padding=16):
        return ttk.Frame(parent, style="Panel.TFrame", padding=padding)

    def _build(self):
        shell = ttk.Frame(self.root)
        shell.pack(fill="both", expand=True)

        side = ttk.Frame(shell, style="Sidebar.TFrame", width=224, padding=(20, 22))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)

        brand = ttk.Frame(side, style="Sidebar.TFrame")
        brand.pack(fill="x", pady=(2, 34))
        mark = tk.Canvas(brand, width=38, height=38, bg="#0b1424", highlightthickness=0)
        mark.pack(side="left")
        mark.create_rounded_rectangle = None
        mark.create_rectangle(2, 2, 36, 36, fill=ORANGE, outline="", width=0)
        mark.create_text(19, 19, text="K", fill="#0b1424", font=("Segoe UI Black", 20))
        names = ttk.Frame(brand, style="Sidebar.TFrame")
        names.pack(side="left", padx=10)
        ttk.Label(names, text="KXKO", style="Sidebar.TLabel", font=("Segoe UI Black", 16)).pack(anchor="w")
        ttk.Label(names, text="CONTROL CENTER", style="SidebarMuted.TLabel").pack(anchor="w")

        ttk.Label(side, text="WORKSPACE", style="SidebarMuted.TLabel").pack(anchor="w", pady=(0, 10))
        self._side_item(side, "◈", "Overview", active=True)
        self._side_item(side, "⌁", "Live output")
        self._side_item(side, "›_", "PowerShell")

        ttk.Label(side, text="AGENT CONTROL", style="SidebarMuted.TLabel").pack(anchor="w", pady=(30, 10))
        ttk.Button(side, text="▶   Start Kxko", style="Accent.TButton",
                   command=lambda: self.send("start")).pack(fill="x", pady=4)
        ttk.Button(side, text="↻   Restart agent", command=lambda: self.send("restart")).pack(fill="x", pady=4)
        ttk.Button(side, text="■   Turn off agent", style="Danger.TButton",
                   command=lambda: self.send("stop")).pack(fill="x", pady=4)

        ttk.Label(side, text="PERFORMANCE", style="SidebarMuted.TLabel").pack(anchor="w", pady=(28, 10))
        ttk.Button(side, text="◌   Efficient · 25% CPU", command=lambda: self.send("efficient")).pack(fill="x", pady=4)
        ttk.Button(side, text="↗   Full performance", command=lambda: self.send("full")).pack(fill="x", pady=4)

        spacer = ttk.Frame(side, style="Sidebar.TFrame")
        spacer.pack(fill="both", expand=True)
        ttk.Separator(side).pack(fill="x", pady=12)
        ttk.Label(side, text="LOCAL WINDOWS INSTANCE", style="SidebarMuted.TLabel").pack(anchor="w")
        ttk.Label(side, text="GitHub sync · 30 sec interval", style="Sidebar.TLabel",
                  font=("Segoe UI", 8)).pack(anchor="w", pady=(5, 0))

        main = ttk.Frame(shell, padding=(26, 22, 26, 18))
        main.pack(side="left", fill="both", expand=True)

        top = ttk.Frame(main)
        top.pack(fill="x", pady=(0, 20))
        title_box = ttk.Frame(top)
        title_box.pack(side="left")
        ttk.Label(title_box, text="Overview", style="Title.TLabel").pack(anchor="w")
        ttk.Label(title_box, text="Your local Kxko agent, at a glance.", style="Sub.TLabel").pack(anchor="w", pady=(3, 0))
        self.connection = tk.Label(top, text="●  CONNECTING", bg="#172640", fg="#e2b27e",
                                   font=("Segoe UI Semibold", 9), padx=12, pady=8)
        self.connection.pack(side="right", pady=5)

        self.metrics = ttk.Frame(main)
        self.metrics.pack(fill="x", pady=(0, 14))
        self.values = {}
        for title, key, hint in [
            ("AGENT STATUS", "agent", "Supervisor-managed process"),
            ("PERFORMANCE MODE", "mode", "Resource policy"),
            ("CPU POLICY", "cpu", "Windows process limit"),
            ("PROCESS ID", "pid", "Current agent PID"),
        ]:
            card = self._panel(self.metrics, 15)
            card.pack(side="left", fill="both", expand=True, padx=(0, 9))
            ttk.Label(card, text=title, style="Muted.Panel.TLabel").pack(anchor="w")
            self.values[key] = ttk.Label(card, text="—", style="Value.Panel.TLabel")
            self.values[key].pack(anchor="w", pady=(8, 3))
            ttk.Label(card, text=hint, style="Panel.TLabel", foreground=MUTED,
                      font=("Segoe UI", 8)).pack(anchor="w")

        details = self._panel(main, 15)
        details.pack(fill="x", pady=(0, 14))
        ttk.Label(details, text="SYSTEM DETAILS", style="Muted.Panel.TLabel").pack(anchor="w")
        self.details = ttk.Label(details, text="Waiting for sync manager…", style="Panel.TLabel",
                                 wraplength=850, justify="left")
        self.details.pack(anchor="w", pady=(9, 0))

        console_panel = self._panel(main, 14)
        console_panel.pack(fill="both", expand=True, pady=(0, 13))
        console_head = ttk.Frame(console_panel, style="Panel.TFrame")
        console_head.pack(fill="x", pady=(0, 10))
        ttk.Label(console_head, text="LIVE AGENT OUTPUT", style="Muted.Panel.TLabel").pack(side="left")
        ttk.Label(console_head, text="● STREAMING", style="Muted.Panel.TLabel",
                  foreground=GREEN).pack(side="right")
        ttk.Button(console_head, text="Copy last 3 cycles", command=self.copy_last_three_cycles).pack(side="right", padx=6)
        ttk.Button(console_head, text="Copy all", command=self.copy_output).pack(side="right", padx=6)
        ttk.Button(console_head, text="Clear view", command=self.clear_output).pack(side="right", padx=6)
        self.search_entry = ttk.Entry(console_head, width=20)
        self.search_entry.pack(side="right", padx=6)
        self.search_entry.insert(0, "Find in output")
        self.search_entry.bind("<Return>", lambda event: self.find_output())

        out_wrap = ttk.Frame(console_panel, style="Panel.TFrame")
        out_wrap.pack(fill="both", expand=True)
        self.out = tk.Text(out_wrap, bg="#0b0e13", fg="#cbd5e1", insertbackground=TEXT,
                           selectbackground="#46566a", font=("Arial", 10), relief="flat",
                           wrap="word", padx=13, pady=12, height=12, borderwidth=0)
        scroll = ttk.Scrollbar(out_wrap, orient="vertical", command=self.out.yview)
        self.out.configure(yscrollcommand=scroll.set)
        self.out.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.out.tag_configure("error", foreground="#ed9292")
        self.out.tag_configure("success", foreground="#a9caff")
        self.out.tag_configure("prompt", foreground=ORANGE)

        ps = self._panel(main, 13)
        ps.pack(fill="x")
        row = ttk.Frame(ps, style="Panel.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text="POWERSHELL", style="Muted.Panel.TLabel").pack(side="left", padx=(0, 12))
        self.entry = tk.Entry(row, bg="#0b0e13", fg=TEXT, insertbackground=TEXT,
                              font=("Arial", 10), relief="flat", borderwidth=0)
        self.entry.pack(side="left", fill="x", expand=True, ipady=10, padx=(0, 9))
        self.entry.bind("<Return>", lambda event: self.run_shell())
        self.entry.bind("<Up>", self.history_up)
        self.entry.bind("<Down>", self.history_down)
        ttk.Button(row, text="Run command  ↵", style="Accent.TButton",
                   command=self.run_shell).pack(side="right")
        ttk.Button(row, text="Copy debug command", command=self.copy_debug_command).pack(side="right", padx=7)
        debug_row = ttk.Frame(ps, style="Panel.TFrame")
        debug_row.pack(fill="x", pady=(10, 0))
        ttk.Label(debug_row, text="QUICK DIAGNOSTICS", style="Muted.Panel.TLabel").pack(side="left", padx=(0, 10))
        for label, key in [("Full snapshot", "snapshot"), ("AI providers", "providers"), ("Recent errors", "errors"), ("Sync status", "sync")]:
            ttk.Button(debug_row, text=label, command=lambda selected=key: self.prepare_debug_command(selected)).pack(side="left", padx=(0, 6))
        ttk.Label(ps, text=f"Working directory: {ROOT}   ·   Runs locally as your Windows user",
                  style="Panel.TLabel", foreground=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(9, 0))

    def _side_item(self, parent, icon, label, active=False):
        color = "#142b4d" if active else "#0b1424"
        fg = ORANGE_HOVER if active else "#aeb8c5"
        row = tk.Frame(parent, bg=color, padx=10, pady=10)
        row.pack(fill="x", pady=2)
        tk.Label(row, text=icon, bg=color, fg=ORANGE, font=("Segoe UI Semibold", 12)).pack(side="left")
        tk.Label(row, text=label, bg=color, fg=fg, font=("Segoe UI Semibold", 9)).pack(side="left", padx=10)

    def _schedule_rounding(self, _event=None):
        if self._rounding_job is not None:
            try:
                self.root.after_cancel(self._rounding_job)
            except Exception:
                pass
        self._rounding_job = self.root.after(90, self._apply_rounded_window)

    def _apply_rounded_window(self):
        self._rounding_job = None
        if os.name != "nt":
            return
        try:
            import ctypes
            from ctypes import wintypes
            self.root.update_idletasks()
            hwnd = wintypes.HWND(self.root.winfo_id())
            width, height = self.root.winfo_width(), self.root.winfo_height()
            if width < 100 or height < 100:
                return
            gdi = ctypes.WinDLL("gdi32", use_last_error=True)
            user = ctypes.WinDLL("user32", use_last_error=True)
            gdi.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
            gdi.CreateRoundRectRgn.restype = wintypes.HANDLE
            user.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
            user.SetWindowRgn.restype = ctypes.c_int
            region = gdi.CreateRoundRectRgn(0, 0, width + 1, height + 1, 30, 30)
            if region and not user.SetWindowRgn(hwnd, region, True):
                gdi.DeleteObject(region)
            try:
                corner = ctypes.c_int(2)
                ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), ctypes.sizeof(corner))
            except Exception:
                pass
        except Exception:
            pass

    def prepare_debug_command(self, kind):
        state = str(STATE)
        commands = {
            "snapshot": "$ErrorActionPreference='Continue'; Get-CimInstance Win32_Process | Where-Object {$_.CommandLine -match 'sync_service.py|kxko.py'} | Select-Object ProcessId,Name,CommandLine | Format-List; Get-Content '" + state + "\\desktop_status.json' -ErrorAction SilentlyContinue; Get-Content '" + state + "\\sync_service.log' -Tail 35; Get-Content '" + state + "\\kxko_console.log' -Tail 80",
            "providers": "Select-String -Path '" + state + "\\kxko_console.log' -Pattern 'MODEL ATTEMPT|AI ROUTE|AI PROVIDER FAILED|AI GATEWAY|TIMEOUT|HTTP=429' | Select-Object -Last 100",
            "errors": "Select-String -Path '" + state + "\\kxko_console.log','" + state + "\\sync_service.log' -Pattern 'ERROR|FAILED|Traceback|Exception|TIMEOUT|HTTP=429|PermissionError' | Select-Object -Last 100",
            "sync": "Get-Content '" + state + "\\sync_service.log' -Tail 60; Get-CimInstance Win32_Process | Where-Object {$_.CommandLine -match 'sync_service.py|kxko.py'} | Select-Object ProcessId,Name,CommandLine | Format-List"
        }
        command = commands.get(kind, commands["snapshot"])
        self.entry.delete(0, "end")
        self.entry.insert(0, command)
        self.root.clipboard_clear()
        self.root.clipboard_append(command)
        self._append_output("\n[DEBUG] " + kind.title() + " command prepared and copied to clipboard. Press Run command to execute it.\n")
        self.connection.config(text="●  DEBUG COMMAND COPIED", bg="#142b4d", fg=ORANGE_HOVER)

    def copy_debug_command(self):
        command = self.entry.get().strip()
        if not command:
            self.prepare_debug_command("snapshot")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(command)
        self._append_output("\n[DEBUG] Current PowerShell command copied to clipboard.\n")

    def copy_last_three_cycles(self):
        try:
            raw = LOG.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self._append_output("\n[ERROR] Cannot read Kxko log: " + str(exc) + "\n")
            return
        marker = "KXKO CYCLE BRIEF"
        starts = []
        cursor = 0
        while True:
            pos = raw.find(marker, cursor)
            if pos < 0:
                break
            starts.append(pos)
            cursor = pos + len(marker)
        if not starts:
            self._append_output("\n[INFO] No cycle markers found in the current Kxko log yet.\n")
            return
        latest = starts[-3:]
        chunks = [raw[start:(latest[i + 1] if i + 1 < len(latest) else len(raw))].strip() for i, start in enumerate(latest)]
        payload = ("\n\n" + ("=" * 70) + "\n\n").join(chunks)
        self.root.clipboard_clear()
        self.root.clipboard_append(payload[-180000:])
        self._append_output("\n[DEBUG] Copied " + str(len(chunks)) + " latest cycle section(s) to clipboard.\n")
        self.connection.config(text="●  LAST 3 CYCLES COPIED", bg="#142b4d", fg=ORANGE_HOVER)

    def send(self, action):
        if action == "stop" and not messagebox.askyesno(
            "Turn off Kxko", "Stop the Kxko agent?\n\nGitHub synchronisation will keep running."
        ):
            return
        STATE.mkdir(parents=True, exist_ok=True)
        data = {"action": "mode", "mode": action} if action in ("efficient", "full") else {"action": action}
        tmp = CMD.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, CMD)
        self.connection.config(text="●  COMMAND SENT", bg="#142b4d", fg=ORANGE_HOVER)

    def _output_is_at_bottom(self):
        try:
            return self.out.yview()[1] >= 0.999
        except tk.TclError:
            return True

    def _trim_output_cycles(self):
        # Keep exactly the newest 30 cycle sections in the UI. The source log
        # remains untouched so diagnostics and explicit copy commands retain
        # their full history.
        starts = []
        cursor = "1.0"
        while True:
            found = self.out.search(CYCLE_MARKER, cursor, stopindex="end")
            if not found:
                break
            starts.append(found)
            cursor = f"{found}+{len(CYCLE_MARKER)}c"
        if len(starts) > MAX_VISIBLE_CYCLES:
            self.out.delete("1.0", starts[-MAX_VISIBLE_CYCLES])

    def _append_output(self, text):
        follow_tail = self._output_is_at_bottom()
        start = self.out.index("end-1c")
        self.out.insert("end", text)
        end = self.out.index("end-1c")
        sample = text.lower()
        tag = "error" if ("error" in sample or "failed" in sample or "traceback" in sample) else (
            "success" if ("success" in sample or "ready" in sample or "started" in sample) else None
        )
        if tag:
            self.out.tag_add(tag, start, end)
        self._trim_output_cycles()
        # Never steal the viewport while the owner is reading or copying an
        # earlier section. Following resumes naturally once they scroll down.
        if follow_tail:
            self.out.see("end")

    def load_initial_output(self):
        """Load a bounded recent tail instead of replaying the entire log."""
        try:
            if not LOG.exists():
                self.offset = 0
                return
            size = LOG.stat().st_size
            read_from = max(0, size - INITIAL_TAIL_BYTES)
            with LOG.open("rb") as file:
                file.seek(read_from)
                raw = file.read().decode("utf-8", "replace")
            raw = select_initial_output(raw)
            self.offset = size
            if raw:
                self._append_output(raw)
                self.out.see("end")
        except OSError:
            self.offset = 0

    def clear_output(self):
        # Clear the visible history and advance the reader to the current EOF,
        # so old log bytes do not reappear on the next polling tick.
        self.out.delete("1.0", "end")
        try:
            self.offset = LOG.stat().st_size if LOG.exists() else 0
        except OSError:
            self.offset = 0

    def copy_output(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.out.get("1.0", "end-1c"))

    def find_output(self):
        term = self.search_entry.get().strip()
        if not term or term == "Find in output":
            return
        self.out.tag_remove("search_hit", "1.0", "end")
        pos = self.out.search(term, "1.0", stopindex="end", nocase=True)
        if pos:
            end = f"{pos}+{len(term)}c"
            self.out.tag_add("search_hit", pos, end)
            self.out.tag_configure("search_hit", background="#234c83", foreground="#ffffff")
            self.out.see(pos)

    def run_shell(self):
        command = self.entry.get().strip()
        if not command:
            return
        self.entry.delete(0, "end")
        self.history.append(command)
        self.history_index = len(self.history)
        self._append_output("\nPS> " + command + "\n")
        def worker():
            try:
                result = subprocess.run(
                    ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
                    cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=300
                )
                output = result.stdout + result.stderr
                if not output:
                    output = f"(exit code {result.returncode})\n"
                self.root.after(0, self._append_output, output[-24000:])
            except Exception as exc:
                self.root.after(0, self._append_output, f"ERROR: {exc}\n")
        threading.Thread(target=worker, daemon=True).start()

    def history_up(self, _event):
        if self.history:
            self.history_index = max(0, self.history_index - 1)
            self.entry.delete(0, "end")
            self.entry.insert(0, self.history[self.history_index])
        return "break"

    def history_down(self, _event):
        if self.history:
            self.history_index = min(len(self.history), self.history_index + 1)
            self.entry.delete(0, "end")
            if self.history_index < len(self.history):
                self.entry.insert(0, self.history[self.history_index])
        return "break"

    def refresh(self):
        try:
            data = json.loads(STATUS.read_text(encoding="utf-8"))
            for key, label in [("agent", "agent"), ("mode", "mode"), ("cpu_cap", "cpu"), ("pid", "pid")]:
                value = data.get(key, "—")
                self.values[key].config(text=str(value or "—").upper() if key != "pid" else str(value or "—"))
            online = data.get("agent") == "running"
            self.connection.config(
                text="●  AGENT ONLINE" if online else "●  MANAGER CONNECTED",
                bg="#142b4d" if online else "#172640",
                fg=GREEN if online else "#e2b27e"
            )
            self.details.config(text=(
                f"Project  {data.get('project', ROOT)}     ·     "
                f"Last sync  {data.get('sync', '—')}     ·     "
                f"Last action  {data.get('last_action', '—')}     ·     "
                f"Memory  {data.get('memory_cap', 'not capped')}"
            ))
        except Exception:
            self.connection.config(text="●  WAITING FOR MANAGER", bg="#142b4d", fg=ORANGE_HOVER)
        self.root.after(1500, self.refresh)

    def tail(self):
        try:
            if LOG.exists():
                size = LOG.stat().st_size
                if size < self.offset:
                    self.offset = 0
                if size > self.offset:
                    with LOG.open("rb") as file:
                        file.seek(self.offset)
                        chunk = file.read(20000).decode("utf-8", "replace")
                        self.offset = file.tell()
                    self._append_output(chunk)
        except OSError:
            pass
        self.root.after(650, self.tail)

_CONTROL_MUTEX_HANDLE = None


def acquire_control_center_instance():
    """Prevent multiple Control Center windows in the same Windows logon session."""
    global _CONTROL_MUTEX_HANDLE
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel32.CreateMutexW
    create_mutex.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    create_mutex.restype = wintypes.HANDLE
    handle = create_mutex(None, True, "Local\\KxkoControlCenter")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:
        kernel32.CloseHandle(handle)
        return False
    _CONTROL_MUTEX_HANDLE = handle
    return True


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Windows only")
    if not acquire_control_center_instance():
        messagebox.showinfo("Kxko Control Center", "The Control Center is already running.")
        raise SystemExit(0)
    window = tk.Tk()
    App(window)
    window.mainloop()
