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

The session engine is intentionally transport- and executor-agnostic. The
Windows host integration is wired behind `KXKO_V2_AGENT_ENABLED=true` and
binds the session engine to the existing action registry and its preflight
checks. The deployed Supabase Edge Function `kxko-agent-v2` is active at
version 2; the deployed URL uses the existing server-side `KXKO_AGENT_SECRET`
and `OPENROUTER_API_KEY` configuration. The Windows feature flag remains off
until the live host and approval flow have been validated.

## Available execution capability

The existing action registry is exposed as native function tools. In addition
to application, browser, filesystem, Blender and Roblox integrations, the
Windows host now has a `run_shell` action for PowerShell, CMD and Python.
It returns exit code, stdout, stderr, working directory, duration and timeout
state so the model can respond to real process results. Commands run under the
current Windows account; administrator-only operations require a future
scoped elevation broker.

## Staging status

The native tool-use engine and host integration are in the feature branch.
The new Edge Function has been deployed to Supabase as `kxko-agent-v2`
version 2. The live Windows agent still runs the legacy planner because the
feature flag is off; no production cutover has occurred. The hosted gateway
passed Deno type-check and CI, but a live Windows/Roblox/permission end-to-end
smoke test remains outstanding.
