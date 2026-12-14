import re
import subprocess
import sys
from pathlib import Path

MODULE_RE = re.compile(r"^tests\.test_[a-z0-9_]+$")

def _repo_root():
    here = Path(__file__).resolve()
    # kxko_tools/tool_run_unittests.py -> repo root is parent of kxko_tools
    if here.parent.name == "kxko_tools":
        return here.parent.parent
    return Path.cwd()

def main(arguments):
    modules = arguments.get("modules") or []
    if not isinstance(modules, list) or not modules:
        return {"success": False, "error": "modules must be a non-empty list"}
    for m in modules:
        if not isinstance(m, str) or not MODULE_RE.match(m):
            return {"success": False, "error": f"rejected module name: {m!r} (expected tests.test_<name>)"}
    timeout = arguments.get("timeout_seconds") or 120
    try:
        timeout = int(timeout)
    except Exception:
        timeout = 120
    timeout = max(10, min(timeout, 300))
    root = _repo_root()
    cmd = [sys.executable, "-m", "unittest", *modules, "-v"]
    try:
        proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = (exc.stderr or b"").decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return {"success": False, "timeout": True, "modules": modules, "returncode": None, "output_tail": (out + err)[-4000:]}
    combined = (proc.stdout or "") + (proc.stderr or "")
    lines = combined.strip().splitlines()
    summary = [ln for ln in lines if ln.startswith(("Ran ", "OK", "FAILED"))]
    return {
        "success": proc.returncode == 0,
        "modules": modules,
        "returncode": proc.returncode,
        "summary": summary,
        "output_tail": "\n".join(lines[-60:]),
    }
