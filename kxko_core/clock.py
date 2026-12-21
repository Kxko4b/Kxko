"""Timezone-aware clock helpers used by prompts, memory and journals."""

from __future__ import annotations

from datetime import datetime


def now() -> str:
    """Return the current local time as an ISO-8601 string with offset."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def current_time_context() -> dict:
    """Give the planner an authoritative local clock and calendar context."""
    current = datetime.now().astimezone()
    hour = current.hour
    if 5 <= hour < 12:
        day_part = "morning"
    elif 12 <= hour < 17:
        day_part = "afternoon"
    elif 17 <= hour < 22:
        day_part = "evening"
    else:
        day_part = "night"
    return {
        "local_datetime": current.isoformat(timespec="seconds"),
        "local_date": current.strftime("%A, %d %B %Y"),
        "local_time_24h": current.strftime("%H:%M:%S"),
        "timezone_name": current.tzname() or "system local time",
        "utc_offset": current.strftime("%z"),
        "unix_timestamp": int(current.timestamp()),
        "day_part": day_part,
    }
