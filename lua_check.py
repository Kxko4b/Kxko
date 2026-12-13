"""Deterministic Lua/Luau source validation for Kxko-generated scripts.

This catches the common failure mode where a model writes a long Roblox script
but truncates it, leaves a string open, or drops a closing ``end``. It is
deliberately conservative: it validates structure that is identical in Lua 5.1,
Lua 5.3 and Luau, so it never rejects valid Luau-specific syntax such as type
annotations, ``continue`` or string interpolation.

The result is a small, bounded dictionary so it can be returned verbatim in a
tool error or shown to the model for one targeted repair attempt.
"""
from __future__ import annotations

import re

_BLOCK_KEYWORDS = ("function", "if", "do")
_DELIMITERS = (("(", ")"), ("[", "]"), ("{", "}"))


class _Scan:
    __slots__ = ("code", "problems")

    def __init__(self):
        self.code: list[str] = []
        self.problems: list[str] = []


def _strip_and_check(source: str) -> _Scan:
    """Return source with comments/strings removed, plus lexer-level problems."""
    scan = _Scan()
    index, length = 0, len(source)
    while index < length:
        char = source[index]
        # Long comments: --[[ ... ]] and --[==[ ... ]==]
        if source.startswith("--", index):
            long_open = re.match(r"--\[(=*)\[", source[index:])
            if long_open:
                marker = "]" + long_open.group(1) + "]"
                close = source.find(marker, index + long_open.end())
                if close == -1:
                    scan.problems.append("Unterminated long comment (--[==[ without closing ]==]).")
                    return scan
                index = close + len(marker)
                scan.code.append(" ")
                continue
            newline = source.find("\n", index)
            index = length if newline == -1 else newline
            continue
        # Long strings: [[ ... ]] and [==[ ... ]==]
        long_string = re.match(r"\[(=*)\[", source[index:])
        if long_string:
            marker = "]" + long_string.group(1) + "]"
            close = source.find(marker, index + long_string.end())
            if close == -1:
                scan.problems.append("Unterminated long string ([==[ without closing ]==]).")
                return scan
            index = close + len(marker)
            scan.code.append('""')
            continue
        # Short strings: '...' and "..."
        if char in "\"'":
            quote = char
            index += 1
            closed = False
            while index < length:
                current = source[index]
                if current == "\\":
                    index += 2
                    continue
                if current == quote:
                    index += 1
                    closed = True
                    break
                if current == "\n":
                    break
                index += 1
            if not closed:
                scan.problems.append("Unterminated string literal (missing closing quote).")
                return scan
            scan.code.append('""')
            continue
        scan.code.append(char)
        index += 1
    return scan


def check_lua_source(source: object, *, label: str = "Lua source") -> dict:
    """Validate one Lua/Luau source string.

    Returns ``{"ok": bool, "problems": [...], "counts": {...}}``. Never raises
    for malformed input; a non-string is reported as a problem instead.
    """
    if not isinstance(source, str):
        return {"ok": False, "problems": [f"{label} must be text."], "counts": {}}
    if not source.strip():
        return {"ok": False, "problems": [f"{label} is empty."], "counts": {}}

    scan = _strip_and_check(source)
    problems = list(scan.problems)
    code = "".join(scan.code)

    def keyword(word: str) -> int:
        return len(re.findall(r"\b" + word + r"\b", code))

    functions = keyword("function")
    ifs = keyword("if")
    dos = keyword("do")
    ends = keyword("end")
    blocks = functions + ifs + dos
    if ends != blocks:
        problems.append(
            f"Block keyword mismatch: {functions} function + {ifs} if + {dos} do = "
            f"{blocks} blocks but {ends} 'end'. A script is truncated or a block is unclosed."
        )

    repeats = keyword("repeat")
    untils = keyword("until")
    if repeats != untils:
        problems.append(
            f"repeat/until mismatch: {repeats} 'repeat' but {untils} 'until'."
        )

    counts = {}
    for opener, closer in _DELIMITERS:
        opened, closed = code.count(opener), code.count(closer)
        counts[opener + closer] = [opened, closed]
        if opened != closed:
            problems.append(
                f"Delimiter mismatch: {opened} '{opener}' vs {closed} '{closer}'."
            )

    if re.search(r"\bfunction\s+[A-Za-z_][\w.]*\s*\([^)]*$", code):
        problems.append("A function parameter list is not closed (missing ')').")

    return {
        "ok": not problems,
        "problems": problems[:10],
        "counts": {
            "functions": functions,
            "ifs": ifs,
            "dos": dos,
            "ends": ends,
            "repeats": repeats,
        },
        "characters": len(source),
    }


def lua_check_error(source: object, *, label: str = "Lua source") -> str | None:
    """Return a short actionable error string, or ``None`` when the source is valid."""
    result = check_lua_source(source, label=label)
    if result["ok"]:
        return None
    detail = "; ".join(result["problems"][:5])
    return (
        f"{label} failed Lua syntax validation and was not saved: {detail} "
        "Rewrite the complete script in one piece, making sure every function/if/do "
        "block has a matching 'end' and every string/comment is closed."
    )
