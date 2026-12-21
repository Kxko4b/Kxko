"""Small pure utilities (arithmetic replies, browser URL policy)."""

from __future__ import annotations

import socket
import ipaddress
import re
import math



def direct_calculation_reply(message):
    """Answer simple one-operation arithmetic questions without depending on an AI provider."""
    if not isinstance(message, str):
        return None
    # Only answer a message that consists entirely of one simple arithmetic
    # expression. An unanchored search used to match fragments inside algebra,
    # worksheets and ordinary sentences (for example, the "2 - 5" in x^2 - 5x),
    # then return that fragment's result instead of answering the actual question.
    match = re.fullmatch(
        r"\s*(?:(?:what\s+is|calculate|compute)\s+)?"
        r"(-?\d+(?:\.\d+)?)\s*([+\-×x*/÷])\s*"
        r"(-?\d+(?:\.\d+)?)\s*(?:=\s*\?)?\s*\??\s*",
        message.strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    left, operator, right = match.groups()
    a, b = float(left), float(right)
    if operator == "+":
        result = a + b
    elif operator == "-":
        result = a - b
    elif operator in ("×", "x", "*"):
        result = a * b
    else:
        if b == 0:
            return "That calculation is undefined because division by zero is not allowed."
        result = a / b
    if not math.isfinite(result):
        return None
    rendered = str(int(result)) if result.is_integer() else f"{result:.10g}"
    return rendered


def browser_url_requires_owner_permission(url):
    """Return True for loopback/private/special-use destinations in a browser URL."""
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(str(url))
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        if parsed.username or parsed.password:
            return False
        _ = parsed.port
        host = parsed.hostname.rstrip(".").casefold()
    except ValueError:
        return False

    if (
        host == "localhost"
        or host.endswith((".localhost", ".local", ".lan", ".internal", ".home", ".test"))
        or "." not in host
    ):
        return True

    try:
        address = ipaddress.ip_address(host)
        return not address.is_global
    except ValueError:
        pass

    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return any(
        not ipaddress.ip_address(answer[4][0]).is_global
        for answer in answers
    )
