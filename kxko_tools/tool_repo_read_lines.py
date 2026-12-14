import os

def _repo_root():
    candidates = []
    try:
        candidates.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    except Exception:
        pass
    candidates.append(os.getcwd())
    candidates.append(r"C:\Users\halea\Kxko")
    for c in candidates:
        if c and os.path.isfile(os.path.join(c, "kxko_runtime", "capabilities.py")):
            return c
    return candidates[0] if candidates else os.getcwd()

def main(arguments):
    path = arguments.get("path", "")
    start = int(arguments.get("start_line") or 1)
    end = int(arguments.get("end_line") or (start + 80))
    root = _repo_root()
    full = os.path.join(root, path)
    if not os.path.isfile(full):
        return {"success": False, "error": "not found", "root": root, "path": path, "full": full}
    with open(full, "r", encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    total = len(lines)
    start = max(1, start)
    end = min(total, end)
    out = [{"line": i + 1, "text": lines[i]} for i in range(start - 1, end)]
    return {"success": True, "root": root, "path": path, "total_lines": total, "lines": out}
