"""Continuous hosted-model tool-use runtime.

The model owns planning and action selection. This package only transports
turns, executes registered tools, records observations, and returns those
observations to the same conversation. It deliberately has no autonomous
planning loop.

Layout:
- ``types``      value types (ToolSpec, AgentResult)
- ``specs``      action-registry projection (tool schemas, ActionToolAdapter)
- ``policy``     task intent, risk classification, preflight and guidance
- ``memory``     durable task memory, failure lessons and compaction
- ``execution``  tool execution, recovery and live owner-message delivery
- ``session``    ContinuousToolAgent orchestration loop
"""

from __future__ import annotations

import time  # noqa: F401  (kept as a module attribute for test patch compatibility)

from .types import AgentResult, ToolSpec
from .specs import (
    ActionToolAdapter,
    filter_action_tools_for_task_scope,
    tool_specs_from_action_fields,
)
from .session import ContinuousToolAgent

__all__ = [
    "ActionToolAdapter",
    "AgentResult",
    "ContinuousToolAgent",
    "ToolSpec",
    "filter_action_tools_for_task_scope",
    "tool_specs_from_action_fields",
]
