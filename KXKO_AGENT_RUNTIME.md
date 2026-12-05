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

NVIDIA is the dedicated incident-recovery specialist. Tool failures, model
transport failures, provider exhaustion and runtime exceptions are escalated
with their real error evidence. NVIDIA supplies the diagnosis and repair path;
the primary task agent then applies the fix using tools and verifies the actual
result. A diagnosis is never counted as a fix by itself. A failed repair is
escalated again.

The session engine is intentionally transport- and executor-agnostic so the
Windows host can bind it to the staged API gateway and to its existing tools
without bypassing the host's permission checks or application-specific
preflight rules. No production service is switched to this engine merely by
adding this module.

## Available execution capability

The existing action registry is exposed as native function tools. In addition
to application, browser, filesystem, Blender and Roblox integrations, the
Windows host now has a `run_shell` action for PowerShell, CMD and Python.
It returns exit code, stdout, stderr, working directory, duration and timeout
state so the model can respond to real process results. Commands run under the
current Windows account; administrator-only operations require a future
scoped elevation broker.

## Staging status

The native tool-use engine, transport client and Edge Function are in the
feature branch only. The legacy Windows entrypoint still invokes the old
single-action/cycle planner. No live cutover or Supabase deployment has been
performed.
