"""Bounded output-history helpers for the Kxko Control Center."""

MAX_VISIBLE_CYCLES = 30
INITIAL_TAIL_BYTES = 4 * 1024 * 1024
INITIAL_FALLBACK_BYTES = 300_000
CYCLE_MARKER = "KXKO CYCLE BRIEF"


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
