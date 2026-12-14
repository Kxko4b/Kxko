import os

def main(arguments):
    rel = arguments.get("path", "")
    anchor = arguments.get("anchor", "")
    text = arguments.get("text", "")
    if not rel or not anchor or not text:
        return {"success": False, "error": "path, anchor and text are all required"}
    # Repo root is the parent of the directory containing this tool file's
    # package (kxko_tools lives directly under the repo root).
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    target = os.path.normpath(os.path.join(root, rel))
    if os.path.commonpath([root, target]) != root:
        return {"success": False, "error": "path escapes the repository root"}
    if not os.path.isfile(target):
        return {"success": False, "error": "file not found: " + rel, "root": root}
    with open(target, "rb") as fh:
        raw = fh.read()
    newline = "\r\n" if b"\r\n" in raw else "\n"
    content = raw.decode("utf-8")
    normalized = content.replace("\r\n", "\n")
    if text.strip() and text.strip() in normalized:
        return {"success": True, "status": "already_present", "path": rel}
    count = normalized.count(anchor)
    if count != 1:
        return {"success": False, "error": "anchor occurs %d times (expected exactly 1)" % count, "path": rel}
    updated = normalized.replace(anchor, text + anchor, 1)
    out = updated.replace("\n", newline) if newline == "\r\n" else updated
    with open(target, "wb") as fh:
        fh.write(out.encode("utf-8"))
    return {"success": True, "status": "inserted", "path": rel, "root": root, "newline": repr(newline)}
