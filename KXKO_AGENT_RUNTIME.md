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
Windows host integration runs by default when `KXKO_AGENT_SECRET` is present;
setting `KXKO_V2_AGENT_ENABLED=false` is the emergency rollback switch. It
binds the session engine to the existing action registry and its host
preflight/approval checks. The deployed Supabase Edge Function
`kxko-agent-v2` uses the existing server-side `KXKO_AGENT_SECRET` and
`OPENROUTER_API_KEY` configuration. Capability profiles rank live free
tool-capable models differently for fast, engineering and research tasks.
Task routing uses the persistent goal and current owner instruction together,
not only scheduler boilerplate. Legacy saved NVIDIA task-model pins are
migrated to the current hosted tool-capable route; NVIDIA remains available
through its dedicated incident-recovery path.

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
Windows host has a `run_shell` action for PowerShell, CMD and Python.
It returns exit code, stdout, stderr, working directory, duration and timeout
state so the model can respond to real process results. Commands run under the
current Windows account; administrator-only operations require a future
scoped elevation broker.

## Extensible capability catalogue

The continuous agent has a host-owned `CapabilityRegistry`, rather than a
fixed 33-tool catalogue. Existing validated action tools are registered in
that catalogue, and trusted integrations can register additional namespaced
capabilities with their own JSON argument schemas and handlers.

The model receives two meta-tools:
- `discover_capabilities` searches the full registry by query and category,
  returning exact names, descriptions and parameter schemas.
- `invoke_capability` invokes a discovered capability by exact name. The
  registry validates arguments before the host handler runs.

The direct tool list remains available for common operations. The dynamic
catalogue currently also exposes desktop foreground-app inspection, focusing
an already-running app, Roblox Studio bridge health, and phone-connection
status. Desktop screenshot sharing is exposed as a direct private-artifact
action and retains its sensitive-window and stop-flag checks.

This is extensibility, not unrestricted reflection: capability names map only
to handlers explicitly registered by trusted host code. The model cannot
import arbitrary Python modules or call arbitrary functions. Registered
action capabilities continue through the existing action validation,
workspace boundaries, and owner-approval checks. The Edge Function's
160-entry direct-tool validation limit is not a 33-capability ceiling; the
on-demand registry is invoked through the two meta-tools.

## Staging status

The native tool-use engine and host integration are in the feature branch.
The new Edge Function has been deployed to Supabase as `kxko-agent-v2`
version 5. CI covers native tool-turn continuation, long-context compaction,
restart reconciliation, exact approval resumption, shell policy, resource
pressure, the free-model selection policy and Windows EXE packaging. The
deployed endpoint also passed an unauthenticated request test (HTTP 401).
The live Windows agent still runs the legacy planner because the feature flag
is off; no production cutover has occurred. An authenticated Windows,
Roblox Studio and Kxko-brief approval end-to-end smoke test remains outstanding.
