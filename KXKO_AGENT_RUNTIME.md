# Continuous Kxko V2 agent runtime

The task model emits tool calls directly. The runtime validates the tool name and
arguments against the registered schema, executes the operation, appends the
result to the same conversation, and asks the same model to continue. It stops
when the model returns a final answer, a permission is pending, the owner
cancels, or an emergency guard fires.

NVIDIA is a dedicated recovery specialist. The runtime calls its escalation
callback when a tool or model transport fails, attaches the diagnosis to the
failure observation, and gives the primary task model the next turn. NVIDIA's
diagnosis is never treated as proof that a repair succeeded.

The runtime does not make its own task plan and does not call a local model to
choose each action. Local code performs deterministic dispatch, validation,
resource checks, journaling and result delivery.

The session engine is intentionally transport- and executor-agnostic so the
Windows host can bind it to the staged API gateway and to its existing tools
without bypassing the host's permission checks or application-specific
preflight rules. No production service is switched to this engine merely by
adding this module.
