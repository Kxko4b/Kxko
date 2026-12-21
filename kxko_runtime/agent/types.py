"""Tool and result value types shared across the agent runtime."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
import copy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Iterable, Mapping

from ..cycle_workspace import CycleWorkspace
from ..activity import record_tool_activity
from ..work_budget import WorkBudget


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    parallel_safe: bool = False
    risk: str = "normal"

    def as_api_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class AgentResult:
    status: str
    content: str
    model: str | None
    turns: int
    tool_calls: int
    messages: list[dict[str, Any]]
    reason: str | None = None
