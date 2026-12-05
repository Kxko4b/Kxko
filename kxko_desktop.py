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

class App:
    def __init__(self, root):
        self.root = root
        self.root.title("Kxko · Control Center")
        self.root.geometry("1180x790")
        self.root.minsize(940, 680)
        self.root.configure(bg=BG)
        if os.name == "nt":
            try:
                import ctypes
                corner = ctypes.c_int(2)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(root.winfo_id(), 33, ctypes.byref(corner), ctypes.sizeof(corner))
            except Exception:
                pass
        self.offset = 0
        self.history = []
        self.history_index = 0
        self._configure_styles()
        self._build()
        self.refresh()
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
        ttk.Label(ps, text=f"Working directory: {ROOT}   ·   Runs locally as your Windows user",
                  style="Panel.TLabel", foreground=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(9, 0))

    def _side_item(self, parent, icon, label, active=False):
        color = "#142b4d" if active else "#0b1424"
        fg = ORANGE_HOVER if active else "#aeb8c5"
        row = tk.Frame(parent, bg=color, padx=10, pady=10)
        row.pack(fill="x", pady=2)
        tk.Label(row, text=icon, bg=color, fg=ORANGE, font=("Segoe UI Semibold", 12)).pack(side="left")
        tk.Label(row, text=label, bg=color, fg=fg, font=("Segoe UI Semibold", 9)).pack(side="left", padx=10)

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

    def _append_output(self, text):
        start = self.out.index("end-1c")
        self.out.insert("end", text)
        end = self.out.index("end-1c")
        sample = text.lower()
        tag = "error" if ("error" in sample or "failed" in sample or "traceback" in sample) else (
            "success" if ("success" in sample or "ready" in sample or "started" in sample) else None
        )
        if tag:
            self.out.tag_add(tag, start, end)
        self.out.see("end")

    def clear_output(self):
        self.out.delete("1.0", "end")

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

if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("Windows only")
    window = tk.Tk()
    App(window)
    window.mainloop()
