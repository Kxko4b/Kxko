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
version 6; it uses the existing server-side `KXKO_AGENT_SECRET` and
`OPENROUTER_API_KEY` configuration. Capability profiles rank live free
tool-capable models differently for fast, engineering and research tasks. If
a configured profile model is paid while paid usage is disabled, the gateway
falls back to a strictly-free tool-capable model with at least 32k context.
The Windows feature flag remains off until the authenticated live host and
approval flow have been validated.

## Restart and approval recovery

Every native tool call is journaled before its side effect begins and after its
result is recorded. If Kxko restarts, calls that had not started are reported as
not started; calls that were in flight are marked uncertain and are never
blindly replayed. NVIDIA is asked to diagnose uncertain side effects, and the
primary agent must inspect the real application/file/project state before
deciding whether to retry.

A one-time owner approval is bound to the exact native tool-call ID before the
permission request is sent to Kxko-brief. If the Windows process restarts while
approval is pending, the original task remains paused; it cannot switch to an
alternative tool or continue making progress until the owner approves or
rejects that exact operation. The result is inserted into the same saved model
conversation, including recovery when the process restarted before the result
was checkpointed.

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
version 6. CI covers native tool-turn continuation, long-context compaction,
restart reconciliation, exact approval resumption, shell policy, resource
pressure, the free-model selection policy and Windows EXE packaging. The
deployed endpoint also passed an unauthenticated request test (HTTP 401).
The live Windows agent still runs the legacy planner because the feature flag
is off; no production cutover has occurred. An authenticated Windows,
Roblox Studio and Kxko-brief approval end-to-end smoke test remains outstanding.
