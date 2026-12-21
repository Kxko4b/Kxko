# Continuous Kxko V2 agent runtime

The task model emits tool calls directly. The runtime validates the tool name and
arguments against the registered schema, executes the operation, appends the
result to the same conversation, and asks the same model to continue. It stops
when the model returns a final answer, a permission is pending, the owner
cancels, or an emergency guard fires.

The runtime supports an optional incident-escalation callback, but the
Windows continuous-agent binding does not automatically invoke NVIDIA for
ordinary task failures. NVIDIA use is reserved for explicit owner-authorized
development, testing, fixing or debugging requests through the configured
recovery route. A diagnosis is never treated as proof that a repair succeeded.

The runtime does not make its own task plan and does not call a local model to
choose each action. Local code performs deterministic dispatch, validation,
resource checks, journaling and result delivery. Interrupted operations remain
uncertain until the primary task agent inspects the actual application or file
state; they are never blindly replayed.

The session engine is intentionally transport- and executor-agnostic. The
Windows host integration runs by default when `KXKO_AGENT_SECRET` is present;
setting `KXKO_V2_AGENT_ENABLED=false` is the emergency rollback switch. It
binds the session engine to the existing action registry and its host
preflight/approval checks.

The primary Supabase Edge Function `kxko-agent-v2` currently uses the
server-side `OPENROUTER_API_KEY` and selects strictly free OpenRouter models
that advertise native tool calling and at least 32k context. This is only the
primary tool-call route; it is not the complete provider catalogue.

When the native OpenRouter route is exhausted or unreachable, the Windows
transport now falls back to the separate `kxko-ai-assist` Edge Function using
the `agent_tool_decision` task. That function uses the configured
`AI_CREDENTIAL_PROVIDERS` route and its existing provider adapters (currently
including Cohere, Cloudflare, Groq, Requesty, Gemini and OpenRouter, subject to
configured credentials, model availability and quota). It returns one
structured next-action decision; the Windows host converts that into a single
tool call and still applies the exact same host validation, preflight and
approval checks. NVIDIA is explicitly excluded from this ordinary fallback.
After switching to this fallback, the transport stays on it for the current
conversation and probes the native OpenRouter route every fifth turn.

Capability profiles rank live free OpenRouter tool-capable models differently
for fast, engineering and research tasks. Task routing uses the persistent
goal and current owner instruction together, not only scheduler boilerplate.
Legacy saved NVIDIA task-model pins are migrated away from the task route.
NVIDIA remains isolated behind the dedicated `problem_escalation` endpoint.

## Restart and approval recovery

Every native tool call is journaled before its side effect begins and after its
result is recorded. If Kxko restarts, calls that had not started are reported as
not started; calls that were in flight are marked uncertain and are never
blindly replayed. The primary agent must inspect the real
application/file/project state before deciding whether to retry. NVIDIA is
not invoked automatically for an ordinary interrupted action.

A one-time owner approval is bound to the exact native tool-call ID before the
permission request is sent to Kxko-brief. If the Windows process restarts while
approval is pending, the original task remains paused; it cannot switch to an
alternative tool or continue making progress until the owner approves or
rejects that exact operation. The result is inserted into the same saved model
conversation, including recovery when the process restarted before the result
was checkpointed.

## Pre-generated prompt and provider caching

The V2 agent builds its system prompt once per session and keeps the system
message byte-identical for every action. Durable task memory is appended as a
short tail system message instead of being spliced into the system prompt, so
the large prefix (system prompt plus the full tool catalogue) stays stable.
`kxko_runtime/agent_gateway/` (transport + compaction) derives a stable `prompt_cache_key` from that
prefix and passes it to the `kxko-agent-v2` gateway, which marks the system
prompt and tools as cacheable for providers that support prompt caching. The
result is that Kxko pays for the pre-generated instructions once and reuses the
cached prefix across the many tool decisions in a task, rather than rebuilding
and re-billing the whole prompt for every single action.

## Available execution capability

The existing action registry is exposed as native function tools. In addition
to application, browser, filesystem, Blender and Roblox integrations, the
Windows host has a `run_shell` action for PowerShell, CMD and Python.
It returns exit code, stdout, stderr, working directory, duration and timeout
state so the model can respond to real process results. Commands run under the
current Windows account; administrator-only operations require a future
scoped elevation broker.

## Modelling quality

Modelling tasks are routed to the strongest available engineering profile, and
the V2 prompt contains a mandatory modelling workflow: fix the real scale,
write the full part list and hierarchy, block out primary masses, refine form
with wedges/curves/modifiers, add materials and trim, then render and compare
the result against the reference from more than one angle before claiming
completion. Blender edits now always render a preview (a framing camera is
added when the file has none), batch edits report per-operation failures instead
of discarding the whole batch, scene creation accepts `bevel_segments`, and the
Blender inspector reports modifiers and collections. Roblox scenery batches can
carry far more geometry per request, and the prompt requires layered detail,
varied part shapes and live Explorer/Output/playtest verification.

## Owner work durations

An owner instruction that asks for sustained effort ("work on the station for
3 hours", "spend 90 minutes on the UI", "keep improving it until 18:00") is
parsed by `kxko_runtime/work_budget.py` into a durable working window. The window
is stored in the task checkpoint, so a restart or a later scheduler cycle keeps
the original deadline instead of restarting the clock.

While that window is open, the agent refuses a final answer. It is told the
exact remaining time and must take another concrete tool step, verify the
deliverable, or fix the most valuable observed weakness. Completion is accepted
once the window has elapsed. If the model repeatedly returns a no-tool final
answer, the session pauses with `owner_work_duration_unmet_no_progress` instead
of silently claiming success. A task without an explicit duration is unchanged.

## Verified self-modification

`self_edit_source` lets Kxko maintain its own repository: patch an exact block,
write a complete file, list backups, or revert. Any path and file type is
accepted; backup, compile and focused-test checks are a safety net, not a
permission gate. Each change is backed up under
`workspace/self_edits/`, Python files are compiled, and an optional focused
`tests.*` unit test runs; any failure rolls the file back automatically. The
running process keeps using the old code until it restarts, so an edit is
verified with a fresh test process rather than assumed to be live.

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

## Current status

The native tool-use engine is deployed as `kxko-agent-v2` and the Windows host
uses it by default when `KXKO_AGENT_SECRET` is configured. The multi-provider
structured-action fallback is implemented through `kxko-ai-assist`; its
provider attempts remain server-side and are returned as redacted telemetry.
Regression tests cover primary-gateway fallback, exact registered-tool
selection, final responses and the persistent fallback/recheck behaviour.
The latest changes still require execution of the Windows test suite and a
live Place1 smoke test.

The independent NVIDIA Recovery Supervisor is a separate follow-on component,
not yet an active Windows process. At present, NVIDIA is available through the
dedicated escalation endpoint, which still requires explicit authorization.
The planned supervisor will have its own process, incident state, read-only
diagnostics and a staged repair/verification workflow; it must not share the
main agent's conversation or become another task-generation model.
