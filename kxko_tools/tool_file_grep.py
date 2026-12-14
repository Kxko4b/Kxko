import re
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", ".idea", "node_modules"}

def _repo_root():
    here = Path(__file__).resolve()
    if here.parent.name == "kxko_tools":
        return here.parent.parent
    return Path.cwd()

def main(arguments):
    pattern = arguments.get("pattern") or ""
    if not pattern:
        return {"success": False, "error": "pattern is required"}
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return {"success": False, "error": f"bad regex: {exc}"}
    max_results = arguments.get("max_results") or 50
    try:
        max_results = max(1, min(int(max_results), 500))
    except Exception:
        max_results = 50
    root = _repo_root()
    paths = arguments.get("paths") or ["tests", "kxko_runtime"]
    files = []
    for rel in paths:
        target = (root / rel)
        if target.is_file():
            files.append(target)
        elif target.is_dir():
            for p in sorted(target.rglob("*")):
                if p.is_file() and not any(part in SKIP_DIRS for part in p.parts) and p.suffix in {".py", ".lua", ".md", ".toml", ".kts", ".json"}:
                    files.append(p)
        else:
            return {"success": False, "error": f"path not found: {rel}"}
    matches = []
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for i, line in enumerate(lines, 1):
            if regex.search(line):
                matches.append({"file": str(f.relative_to(root)), "line": i, "text": line.strip()[:200]})
                if len(matches) >= max_results:
                    return {"success": True, "pattern": pattern, "matches": matches, "truncated": True}
    return {"success": True, "pattern": pattern, "matches": matches, "truncated": False}
