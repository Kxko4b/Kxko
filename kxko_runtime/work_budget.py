"""Owner-requested working time for Kxko tasks.

Owners often ask for sustained effort rather than a single deliverable, for
example "work on the train station for 3 hours" or "keep improving the game
until 18:00". Previously the continuous agent treated the model's first final
answer as task completion, so those time instructions were silently ignored.

This module parses the explicit duration/end-time from the owner instruction and
represents it as a durable ``WorkBudget``. The agent uses the budget to refuse a
premature completion until the requested working time has actually elapsed.
The budget is stored in the task checkpoint so a process restart or a later
scheduler cycle keeps the original deadline instead of restarting the clock.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
import time
from typing import Any, Mapping

_MIN_SECONDS = 60
_MAX_SECONDS = 24 * 60 * 60

_NUMBER_WORDS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "half": 0.5,
}

_NUMBER = (
    r"\d+(?:[.,]\d+)?|" + "|".join(
        sorted(_NUMBER_WORDS, key=len, reverse=True)
    )
)

# "for 3 hours", "for the next 90 minutes", "for another 2 hours".
_FOR_DURATION = re.compile(
    r"\bfor\s+(?:the\s+)?(?:next\s+|another\s+|about\s+|around\s+)?"
    r"(?P<num>" + _NUMBER + r")\s*"
    r"(?P<unit>hours?|hrs?|h|minutes?|mins?)\b",
    re.IGNORECASE,
)

# "spend 2 hours", "devote three hours", "keep working 90 minutes".
_VERB_DURATION = re.compile(
    r"\b(?:spend|spending|devote|devoting|dedicate|dedicating|give|allocate)"
    r"\s+(?:up\s+to\s+|about\s+|around\s+|the\s+next\s+)?"
    r"(?P<num>" + _NUMBER + r")\s*"
    r"(?P<unit>hours?|hrs?|h|minutes?|mins?)\b",
    re.IGNORECASE,
)

# "3 hours of work" / "90 minutes of focused work".
_OF_WORK = re.compile(
    r"\b(?P<num>" + _NUMBER + r")\s*"
    r"(?P<unit>hours?|hrs?|h|minutes?|mins?)\s+of\s+"
    r"(?:focused\s+|concentrated\s+|solid\s+|continued\s+|real\s+)?"
    r"(?:work|working|effort|development|coding|modeling|scripting)\b",
    re.IGNORECASE,
)

_UNTIL = re.compile(
    r"\b(?:until|till|til|through|by)\s+"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<meridiem>am|pm)?\b",
    re.IGNORECASE,
)

_WORK_KEYWORDS = (
    "work", "works", "working", "spend", "spending", "devote", "devoting",
    "dedicate", "dedicating", "focus", "focused", "build", "building",
    "grind", "iterat", "continue", "keep going", "keep at", "implement",
    "coding", "code", "develop", "modeling", "modelling", "scripting",
    "polish", "improve", "refine", "task", "project", "feature",
)

# Phrases that indicate a duration is about something other than working.
_NON_WORK_MARKERS = (
    "wait", "sleep", "remind", "timer", "alarm", "video is", "film is",
    "flight", "drive takes", "bake", "cook", "render takes",
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;\n])\s+|\n+")

_UNIT_SECONDS = {
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
    "min": 60,
    "mins": 60,
    "minute": 60,
    "minutes": 60,
}


def _number_value(raw: str) -> float | None:
    text = str(raw or "").strip().casefold()
    if not text:
        return None
    if text in _NUMBER_WORDS:
        return float(_NUMBER_WORDS[text])
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _sentences(text: str) -> list[str]:
    return [part for part in _SENTENCE_SPLIT.split(text or "") if part.strip()]


def _sentence_is_about_work(sentence: str) -> bool:
    lowered = sentence.casefold()
    if any(marker in lowered for marker in _NON_WORK_MARKERS):
        return False
    return any(keyword in lowered for keyword in _WORK_KEYWORDS)


def _duration_candidates(text: str) -> list[tuple[int, float, str]]:
    """Return (position, seconds, source) for each work-duration phrase."""
    found: list[tuple[int, float, str]] = []
    for sentence in _sentences(text):
        if not _sentence_is_about_work(sentence):
            continue
        for pattern in (_FOR_DURATION, _VERB_DURATION, _OF_WORK):
            for match in pattern.finditer(sentence):
                amount = _number_value(match.group("num"))
                unit = _UNIT_SECONDS.get(match.group("unit").casefold())
                if amount is None or unit is None or amount <= 0:
                    continue
                seconds = amount * unit
                if seconds < _MIN_SECONDS:
                    continue
                found.append((match.start(), min(seconds, _MAX_SECONDS), match.group(0).strip()))
    return found


def _end_time_candidates(text: str, now: datetime) -> list[tuple[int, float, str]]:
    """Return (position, epoch, source) for 'until <time>' style clauses."""
    found: list[tuple[int, float, str]] = []
    for sentence in _sentences(text):
        if not _sentence_is_about_work(sentence):
            continue
        for match in _UNTIL.finditer(sentence):
            hour = int(match.group("hour"))
            minute = int(match.group("minute") or 0)
            meridiem = (match.group("meridiem") or "").casefold()
            if meridiem and not 1 <= hour <= 12:
                continue
            if meridiem == "pm" and hour != 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                continue
            try:
                target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            except ValueError:
                continue
            if target <= now:
                target = target + timedelta(days=1)
            seconds = (target - now).total_seconds()
            if seconds < _MIN_SECONDS:
                continue
            found.append((match.start(), min(seconds, _MAX_SECONDS), match.group(0).strip()))
    return found


@dataclass(frozen=True)
class WorkBudget:
    """An owner-requested minimum working window for one task."""

    instruction: str
    started_at: float
    ends_at: float
    requested_seconds: float
    source: str

    def elapsed_seconds(self, now: float | None = None) -> float:
        current = time.time() if now is None else float(now)
        return max(0.0, current - float(self.started_at))

    def remaining_seconds(self, now: float | None = None) -> float:
        current = time.time() if now is None else float(now)
        return max(0.0, float(self.ends_at) - current)

    def satisfied(self, now: float | None = None) -> bool:
        return self.remaining_seconds(now) <= 0

    def describe(self, now: float | None = None) -> dict[str, Any]:
        remaining = self.remaining_seconds(now)
        return {
            "requested_minutes": round(float(self.requested_seconds) / 60.0, 1),
            "elapsed_minutes": round(self.elapsed_seconds(now) / 60.0, 1),
            "remaining_minutes": round(remaining / 60.0, 1),
            "ends_at_local": datetime.fromtimestamp(float(self.ends_at)).isoformat(timespec="minutes"),
            "satisfied": remaining <= 0,
            "source": self.source,
        }

    def to_state(self) -> dict[str, Any]:
        return {
            "instruction": self.instruction,
            "started_at": float(self.started_at),
            "ends_at": float(self.ends_at),
            "requested_seconds": float(self.requested_seconds),
            "source": self.source,
        }

    @classmethod
    def from_state(cls, state: Mapping[str, Any]) -> "WorkBudget | None":
        if not isinstance(state, Mapping):
            return None
        try:
            started_at = float(state.get("started_at"))
            ends_at = float(state.get("ends_at"))
            requested = float(state.get("requested_seconds") or 0)
        except (TypeError, ValueError):
            return None
        if ends_at <= started_at or requested <= 0:
            return None
        instruction = str(state.get("instruction") or "").strip()
        if not instruction:
            return None
        return cls(
            instruction=instruction,
            started_at=started_at,
            ends_at=ends_at,
            requested_seconds=requested,
            source=str(state.get("source") or instruction)[:500],
        )


def parse_work_budget(
    text: str,
    *,
    now: float | None = None,
    started_at: float | None = None,
) -> WorkBudget | None:
    """Parse an explicit owner working duration or end time.

    Returns ``None`` when the message does not ask for sustained work. The
    parser deliberately requires a work-related word in the same sentence so a
    passing mention such as "the video is 3 hours" is never treated as an
    instruction to work for three hours.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    current = time.time() if now is None else float(now)
    local_now = datetime.fromtimestamp(current)

    durations = _duration_candidates(text)
    ends = _end_time_candidates(text, local_now)
    candidates = durations + ends
    if not candidates:
        return None

    # Prefer the earliest explicit phrase so "work for 3 hours, until 18:00"
    # is anchored to the first instruction the owner wrote.
    candidates.sort(key=lambda item: item[0])
    first_position = candidates[0][0]
    # Combine phrases from the same instruction sentence.
    window = [
        item for item in candidates
        if abs(item[0] - first_position) <= 400
    ]
    duration_seconds = max(
        (item[1] for item in durations if item in window), default=0.0
    )
    end_seconds = max(
        (item[1] for item in ends if item in window), default=0.0
    )
    requested = max(duration_seconds, end_seconds)
    if requested <= 0:
        return None
    start = current if started_at is None else float(started_at)
    # The work window starts when the instruction first arrives. Combining an
    # absolute end time with a relative duration takes the later boundary so a
    # "for 3 hours, until 18:00" instruction is never cut short.
    ends_at = max(start + duration_seconds, current + end_seconds)
    return WorkBudget(
        instruction=" ".join(str(text).split())[:2000],
        started_at=start,
        ends_at=ends_at,
        requested_seconds=requested,
        source=window[0][2][:500],
    )


def resume_or_create_work_budget(
    text: str,
    saved: Mapping[str, Any] | None = None,
    *,
    now: float | None = None,
) -> WorkBudget | None:
    """Keep a durable budget across resume, or start a new explicit one.

    A saved budget always wins unless the current instruction contains a
    different explicit working time, which the owner clearly intends as a new
    commitment.
    """
    existing = WorkBudget.from_state(saved or {})
    current = time.time() if now is None else float(now)
    parsed = parse_work_budget(text, now=current)
    if existing is None:
        return parsed
    if parsed is None:
        return existing
    if parsed.source.casefold() == existing.source.casefold():
        return existing
    return parsed


__all__ = [
    "WorkBudget",
    "parse_work_budget",
    "resume_or_create_work_budget",
]
