import pathlib


def _workspace_root():
    here = globals().get("__file__")
    if here:
        return pathlib.Path(here).resolve().parent.parent
    return pathlib.Path.cwd()


def _resolve(raw):
    p = pathlib.Path(str(raw))
    if p.is_absolute():
        return p
    if p.exists():
        return p.resolve()
    cand = _workspace_root() / p
    if cand.exists():
        return cand.resolve()
    return p.resolve()


def main(arguments):
    paths = arguments.get("paths") or []
    results = []
    for raw in paths:
        target = _resolve(raw)
        entry = {"path": str(raw), "resolved": str(target)}
        if not target.is_file():
            entry.update(ok=False, error="not_found")
            results.append(entry)
            continue
        try:
            source = target.read_text(encoding="utf-8")
        except Exception as exc:
            entry.update(ok=False, error="read_error: %s" % exc)
            results.append(entry)
            continue
        try:
            compile(source, str(target), "exec")
            entry.update(ok=True, error=None)
        except SyntaxError as exc:
            entry.update(ok=False, error="line %s: %s" % (exc.lineno, exc.msg))
        results.append(entry)
    return {"ok": bool(results) and all(r["ok"] for r in results), "files": results}
