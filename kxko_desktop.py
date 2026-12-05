import json, os, subprocess, sys, threading, time, tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox

STATE=Path(os.environ.get("LOCALAPPDATA",str(Path.home())))/"KxkoSync"
CMD=STATE/"desktop_command.json"; STATUS=STATE/"desktop_status.json"; LOG=STATE/"kxko_console.log"
def locate():
    options=[Path(os.environ["KXKO_HOME"])] if os.environ.get("KXKO_HOME") else []
    options += [Path(sys.executable).resolve().parent,Path.home()/"Kxko"] if getattr(sys,"frozen",False) else [Path(__file__).resolve().parent]
    return next((p for p in options if (p/"sync_service.py").exists()),Path.home()/"Kxko")
ROOT=locate()

class App:
 def __init__(self,r):
    self.r=r; r.title("Kxko Control"); r.geometry("1080x730"); r.minsize(850,580); r.configure(bg="#11151b")
    s=ttk.Style(); s.theme_use("clam"); s.configure("TFrame",background="#191f28"); s.configure("TLabel",background="#191f28",foreground="#e9edf3",font=("Segoe UI",10)); s.configure("TButton",background="#354252",foreground="white",padding=9,font=("Segoe UI Semibold",10)); s.configure("Accent.TButton",background="#bd6938",foreground="white",padding=9)
    outer=ttk.Frame(r,padding=20); outer.pack(fill="both",expand=True)
    head=ttk.Frame(outer); head.pack(fill="x"); ttk.Label(head,text="Kxko",font=("Segoe UI Semibold",24)).pack(side="left"); ttk.Label(head,text="CONTROL CENTER",foreground="#9aa7b8").pack(side="left",padx=15,pady=12); self.status=ttk.Label(head,text="CONNECTING"); self.status.pack(side="right")
    cards=ttk.Frame(outer); cards.pack(fill="x",pady=16); self.v={}
    for title,key in [("AGENT","agent"),("MODE","mode"),("CPU POLICY","cpu"),("PID","pid")]:
      c=ttk.Frame(cards,padding=14); c.pack(side="left",fill="x",expand=True,padx=4); ttk.Label(c,text=title,foreground="#94a1b3").pack(anchor="w"); self.v[key]=ttk.Label(c,text="—",font=("Segoe UI Semibold",16)); self.v[key].pack(anchor="w",pady=5)
    bar=ttk.Frame(outer); bar.pack(fill="x",pady=(0,12))
    for label,act,style in [("▶ Start","start","Accent.TButton"),("↻ Restart","restart","TButton"),("■ Turn off","stop","TButton"),("Efficient · 25% CPU","efficient","TButton"),("Full mode","full","TButton")]:
      ttk.Button(bar,text=label,style=style,command=lambda a=act:self.send(a)).pack(side="left",padx=4)
    self.ins=ttk.Label(outer,text="Waiting for manager status…"); self.ins.pack(fill="x",pady=(0,12))
    ttk.Label(outer,text="LIVE KXKO OUTPUT",foreground="#b9c5d5").pack(anchor="w")
    self.out=tk.Text(outer,bg="#090d12",fg="#cbd5e1",insertbackground="white",font=("Cascadia Mono",9),relief="flat",height=19); self.out.pack(fill="both",expand=True,pady=7)
    shell=ttk.Frame(outer); shell.pack(fill="x",pady=(5,0)); ttk.Label(shell,text="PS >",foreground="#df925d").pack(side="left",padx=(0,8))
    self.entry=tk.Entry(shell,bg="#090d12",fg="#f3f5f8",insertbackground="white",font=("Cascadia Mono",10),relief="flat"); self.entry.pack(side="left",fill="x",expand=True,ipady=8); self.entry.bind("<Return>",lambda e:self.run_shell())
    ttk.Button(shell,text="Run PowerShell",style="Accent.TButton",command=self.run_shell).pack(side="left",padx=8)
    ttk.Label(outer,text="PowerShell runs locally with your Windows account permissions. Efficient mode limits the managed Kxko Python process, not separate Ollama/Studio processes.",foreground="#8491a2",font=("Segoe UI",8)).pack(anchor="w",pady=5)
    self.offset=0; self.refresh(); self.tail()
 def send(self,a):
    if a=="stop" and not messagebox.askyesno("Turn off Kxko","Stop the Kxko agent? GitHub sync remains running."): return
    STATE.mkdir(parents=True,exist_ok=True); data={"action":"mode","mode":a} if a in ("efficient","full") else {"action":a}
    tmp=CMD.with_suffix(".tmp"); tmp.write_text(json.dumps(data),encoding="utf-8"); os.replace(tmp,CMD)
    self.status.config(text="COMMAND SENT")
 def add(self,w,t): w.insert("end",t); w.see("end")
 def run_shell(self):
    cmd=self.entry.get().strip()
    if not cmd:return
    self.entry.delete(0,"end"); self.add(self.out,"\nPS> "+cmd+"\n")
    def work():
      try:
        p=subprocess.run(["powershell.exe","-NoLogo","-NoProfile","-NonInteractive","-Command",cmd],cwd=str(ROOT),capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=300)
        self.r.after(0,self.add,self.out,(p.stdout+p.stderr or f"(exit {p.returncode})\n")[-20000:])
      except Exception as e:self.r.after(0,self.add,self.out,f"ERROR: {e}\n")
    threading.Thread(target=work,daemon=True).start()
 def refresh(self):
    try:
      d=json.loads(STATUS.read_text(encoding="utf-8")); 
      for k,key in [("agent","agent"),("mode","mode"),("cpu_cap","cpu"),("pid","pid")]:self.v[key].config(text=str(d.get(k,"—") or "—").upper() if key!="pid" else str(d.get(k) or "—"))
      self.status.config(text="MANAGER ONLINE"); self.ins.config(text=f"Project: {d.get('project',ROOT)}   ·   Last sync: {d.get('sync','—')}   ·   Last control: {d.get('last_action','—')}   ·   Memory cap: {d.get('memory_cap','not capped')}")
    except Exception:self.status.config(text="WAITING FOR MANAGER")
    self.r.after(1500,self.refresh)
 def tail(self):
    try:
      if LOG.exists():
        size=LOG.stat().st_size
        if size<self.offset:self.offset=0
        if size>self.offset:
          with LOG.open("rb") as f:f.seek(self.offset); chunk=f.read(16000).decode("utf-8","replace"); self.offset=f.tell()
          self.add(self.out,chunk)
    except OSError:pass
    self.r.after(700,self.tail)
if __name__=="__main__":
 if os.name!="nt":raise SystemExit("Windows only")
 root=tk.Tk(); App(root); root.mainloop()
