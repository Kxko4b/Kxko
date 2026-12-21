"""Kxko core: dependency-free foundation layer.

This package holds the reusable, side-effect-free building blocks of Kxko:
configuration and limits, clock helpers, execution budgets, redaction and
SQLite storage primitives.  Nothing in ``kxko_core`` imports the ``kxko`` host
module; the host binds its mutable runtime globals (``DB``, ``CONFIG`` ...)
by calling these functions with explicit arguments.  That keeps the
foundation testable in isolation and lets the legacy monolith shrink without
changing behaviour for existing callers.
"""

from .budget import BudgetExceeded, ExecutionBudget, MAX_ACTIONS_PER_CYCLE
from .clock import current_time_context, now
from .redaction import REDACTION_PATTERNS, redact_sensitive
from .settings import (
    DEFAULT_BROWSER_SETTINGS,
    DEFAULT_CONFIG,
    DEFAULT_EXECUTION_LIMITS,
    DEFAULT_MEMORY_SETTINGS,
    browser_settings,
    execution_limits,
    load_config,
    memory_settings,
)

__all__ = [
    "BudgetExceeded",
    "ExecutionBudget",
    "MAX_ACTIONS_PER_CYCLE",
    "current_time_context",
    "now",
    "REDACTION_PATTERNS",
    "redact_sensitive",
    "DEFAULT_BROWSER_SETTINGS",
    "DEFAULT_CONFIG",
    "DEFAULT_EXECUTION_LIMITS",
    "DEFAULT_MEMORY_SETTINGS",
    "browser_settings",
    "execution_limits",
    "load_config",
    "memory_settings",
]
