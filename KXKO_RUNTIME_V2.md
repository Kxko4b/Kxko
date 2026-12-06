# Kxko V2 — API-led agent runtime

## Target behaviour

Kxko should behave like a tool-using assistant, not a scheduler that repeatedly wakes up to perform one tiny action.

A user gives Kxko a task once. The configured hosted model becomes the task's agent and owns the reasoning, planning, tool selection and decision-making for that task. Kxko supplies the model with the task context, available typed tools and safety rules. The model returns either a final answer or one or more tool calls. Kxko validates and executes permitted tool calls, sends their results back into the same model conversation, and keeps going until the model finishes, the task is blocked, the owner must approve something, or the task is cancelled.

**There must be no outer one-action-per-cycle loop and no fixed four-cycle workflow.** A train-building task must not be reduced to one part per scheduler cycle. It should use a high-level/batch operation or a complete generated build operation wherever the tools support it, then report the resulting state back to the model.

A multi-tool task still requires API round trips: the model cannot know the result of a tool before Kxko executes it. Those round trips are one continuous tool-use session, not separate autonomous planning cycles. The model remains in control of the task throughout.

## Core execution contract

1. **One task, one agent conversation.** Start one task session with the user's full instruction, relevant context, tool catalog and policy. Keep the same model conversation/message history as tool results arrive.
2. **Decision and action are joined.** The model chooses what to do and emits the corresponding tool call in the same response. Do not call a local AI to decide what a hosted model should do, then call another AI to generate the action.
3. **Tool calls, not one-action cycles.** Allow the model to request multiple independent tool calls in a response where supported. Execute independent safe calls concurrently; order dependent calls correctly. Prefer coarse-grained operations and batch tools for work such as building a complete model.
4. **Continue until done.** Return tool results to the same conversation and let the model continue until it produces a final completion response, a genuine blocker/approval request, or the owner cancels. Do not stop after an arbitrary small number of actions.
5. **Safety stays in the host.** Every tool call is schema-validated, permission-checked and risk-checked immediately before execution. The model proposes actions; the local executor enforces what is actually allowed. Keep owner approval gates for sensitive or irreversible operations.
6. **Verify the outcome.** Use tool output and deterministic state inspection to confirm the requested result. If verification shows a gap, return that observation to the same model session so it can continue fixing the task.
7. **Checkpoint and resume.** Persist task identity, model/session reference, conversation/tool-call state, completed operations and redacted results. If the process restarts, resume the same task session where possible rather than silently restarting from the first instruction.
8. **Bound failure, not normal work.** No routine fixed action-count limit. Keep configurable emergency limits for elapsed time, runaway/repeated tool calls, resource pressure, cancellation and repeated lack of progress. Reaching a guard pauses the task with a clear reason; it must not pretend the task is complete.

## Tool access philosophy — broad capability, minimal friction

Kxko should have the broadest practical tool surface available to the Windows user account. Do not design it around a tiny hand-picked allowlist of applications or commands, and do not hardcode arbitrary "app not allowed" / "action not allowed" responses for ordinary work.

The tool registry should expose composable capabilities across the operating system and connected services, including:

- Discover, launch, focus, inspect and control installed desktop applications.
- Open and control multiple browsers and browser profiles; navigate pages, interact with sites, download and upload files, and use browser automation.
- Read, create, edit, move, organize and search files and folders within accessible locations.
- Run terminal commands and scripts through PowerShell, CMD and Python; inspect processes and services; start, stop and manage user-level processes. The initial `run_shell` tool captures exit code, stdout/stderr, working directory and timeout status so the model can diagnose and continue.
- Install, update and remove ordinary software through available package managers and installers, subject to OS permissions and applicable license/consent requirements.
- Use Git, GitHub, editors, development tools, build systems, testing tools, APIs and connected developer services.
- Operate supported creative tools, including Roblox Studio, through their existing bridges and APIs.
- Combine capabilities into higher-level workflows instead of forcing the model to issue tiny low-level actions one at a time.

The local tool executor should be capability-based and extensible: discover available applications and commands at runtime, publish typed tool schemas to the task model, and return useful errors when an integration or OS capability is genuinely unavailable. Prefer a practical alternative path over a generic refusal.

### Permission model: enable by default, protect consequential boundaries

The goal is not to make Kxko timid. Ordinary, reversible work within the user's existing account should normally proceed without repeated confirmation. Do not ask for approval just to open an app, browse, create or edit an ordinary project file, run a routine build/test, or install standard software where the user account already has permission and the action is otherwise appropriate.

Keep focused safeguards for actions with materially higher consequences, such as deleting or overwriting important data, changing account/security settings, exposing private data externally, making purchases or accepting paid terms, creating accounts, or using administrator privileges. Ask only for the specific missing authorization; do not turn a single sensitive operation into a blanket restriction on the rest of the task. Never pretend that OS-level access, admin rights, a missing integration, network access, or a license entitlement exists when it does not.

When a tool fails, report the actual cause (for example: app not installed, OS permission denied, admin elevation required, API unavailable, timeout, or missing connector). Do not use vague blanket messages such as "action not allowed" as a substitute for diagnosing the failure. Where possible, offer and attempt a safe, supported alternative.

This broad-access design does not mean bypassing operating-system protections, defeating security controls, misusing credentials, or silently performing high-impact actions. Kxko should use the access legitimately available to the user and make consequential boundaries explicit.

## Windows privilege model

Kxko V2 should have broad practical access to the applications, files, browsers, developer tools and operating-system functions available to the signed-in user. The product name "Kxko V2" refers to this new agent system in this repository; it is not a dependency on or import of the separate repository named `V2`.

Do not run the entire AI agent permanently with an unrestricted administrator token as the default. Keep the main interactive agent at the normal user level so browser content, downloaded files, plugins and model-generated tool arguments do not automatically inherit system-wide administrator power.

Provide an optional, narrowly scoped elevated execution broker for operations that genuinely require administrator rights. It should:
- Be able to perform legitimate system-level tasks when the user has authorized them and Windows grants the required rights.
- Support installing/updating ordinary software, managing eligible services and processes, and changing system-wide settings when permitted.
- Validate each requested operation, record what it did, and return structured results to the same hosted-model task session.
- Avoid repeatedly prompting for ordinary low-risk actions covered by the user's configured policy.
- Require focused approval for destructive or security-sensitive changes, such as deleting important data, changing account/security controls, or making irreversible system changes.
- Explain real technical blockers (UAC credentials, device policy, missing admin membership, protected OS resource, unavailable API) and offer a legitimate alternative where possible.

Administrator rights increase what Kxko can change, but do not grant literally unlimited access. Windows still has separate boundaries such as UAC consent, protected processes/resources, other users' credentials, application sandboxes, device-management policy and unavailable integrations. Never disable platform protections or claim those boundaries no longer exist merely to make an action appear successful.

## Model responsibilities and local responsibilities

### Hosted model — primary agent

- Understand the user's request and decide the plan.
- Choose and sequence tools.
- Generate tool arguments or a complete implementation/build operation.
- Interpret observations and errors, recover, and continue.
- Decide when the requested outcome is complete, subject to host-side verification and safety gates.

The task model should be selected once using deterministic capability/configuration rules, not by spending a separate model call on a planning decision. Complex engineering or multi-step creation should use a capable reasoning/tool-use model. A fast Haiku route may be used for tasks it can reliably handle, but it is still the task agent—not a separate "decision model" that hands work to another model. The exact model ID is configuration, not hardcoded entitlement.

### Local runtime — lightweight execution infrastructure

The local runtime should not independently plan tasks, rewrite the hosted model's decisions, or generate competing actions. It should handle deterministic work only:

- Tool schemas, input validation and permission/risk gates.
- Tool execution, concurrency for independent operations, timeouts and cancellation.
- Resource monitoring and process/model lifecycle.
- State inspection, result verification where deterministic, progress display and journaling.
- Small non-authoritative helpers only where they cannot change the task's intent or execute an action.

Local AI must not silently override, re-plan or execute a different task. Prefer no local LLM call at all in the critical task-execution path.

## NVIDIA incident recovery

NVIDIA is Kxko V2's dedicated problem-solving specialist, not an ordinary planner. Invoke the configured NVIDIA escalation route whenever a tool execution fails, the hosted model transport fails, all configured model providers are exhausted, or the agent encounters a runtime exception. Send the actual error, sanitized traceback, attempted operation and relevant task context. NVIDIA must return evidence-based root cause, diagnosis, concrete repair steps and verification criteria. The primary task session receives that diagnosis, applies the repair through its available tools, and verifies the result. If the repair fails, the new failure is escalated again. A diagnosis is never counted as a successful fix until the real operation passes verification.

## Verified NVIDIA recovery handoff

The independent recovery supervisor may release a paused repeated-tool-failure task in these narrowly verified cases:

- NVIDIA returns a high-confidence diagnosis, explicitly says no source-code change is required, requires no owner approval, and supplies a concrete repair plan plus verification criteria. The primary agent receives that exact diagnosis in a fresh conversation and must still inspect, repair and verify the live application state.
- A source-code change is genuinely required and the separate repair engine has validated the patch, run the focused tests, and pushed it to `main` without force-pushing.
- A narrowly restricted alternative handoff is allowed for a high-confidence `host_preflight` denial of `run_shell` only when NVIDIA explicitly states that no source-code change is required and provides a verification plan. This does **not** approve shell execution or external file access. The fresh primary session must not expose or invoke shell capabilities; it may continue only through already-authorised tools. Any external file listing, reading or modification still requires the normal exact-action owner approval.

Other diagnoses that are uncertain, require owner approval for the proposed repair, omit a verification plan, or require an unverified source change do not release the task. The supervisor journals the reason so the host can report the actual hold state rather than printing a generic waiting message. A new recovery-policy version is included in incident fingerprints so an old terminal decision cannot permanently suppress a fresh diagnosis after a policy update.

## Model profile terminology

A profile is a routing/configuration label, not a special Claude personality or an extra reasoning stage. For example, `anthropic_fast` can point at a configured Claude Haiku model ID. In the previous design, `anthropic_fast` and `anthropic_reasoning` could be separate providers for different categories of calls. **The target design does not use a fast model to decide what another model should do.** It chooses the task's actual agent model and that model both decides and emits tool calls. Any model change during a task must be explicit and preserve the conversation/tool state.

## Current branch status — not yet the target runtime

This branch is still a migration in progress. The following pieces exist:

- Capability-based provider routing and optional Anthropic model configuration.
- Resource-aware local-model policy.
- SQLite task journal with redacted checkpoints.
- A bounded orchestrator and integration into the legacy goal loop.
- Deterministic evaluation for read-only inspection results.
- A standalone continuous tool-use session engine with same-conversation continuation, safe parallel tool calls, checkpoint hooks, host verification and approval/cancellation pauses.
- A native OpenRouter/Supabase transport and staged `kxko-agent-v2` Edge Function for Chat Completions tool calling.
- A typed `run_shell` action for PowerShell, CMD and Python commands with structured output and a timeout.
- A conservative shell policy: safe project checks can run autonomously; unknown commands, package installs, destructive/system-control commands, command chaining and external paths require exact one-time owner approval.
- A character-budgeted conversation compactor that retains earlier discoveries, cumulative turn/tool/failure counters across resume, and a hard requirement for real tool evidence and a completed durable goal/project task before a task can finish.
- Restart-safe tool execution: each call is checkpointed before the side effect, uncertain calls are never blindly replayed, and NVIDIA diagnoses interrupted operations before the primary agent inspects the actual state.
- Exact Kxko-brief approval binding to a native tool-call ID, including recovery when the Windows process restarts before an approval result is checkpointed. Tasks stay paused until the owner approves or rejects the exact operation.
- Automatic NVIDIA escalation hooks for real action/provider/runtime failures in both the legacy host and the continuous V2 session.

**Continuous execution implementation (PR #27):** the continuous tool-use engine is now wired to become the default owner-task path whenever `KXKO_AGENT_SECRET` is present; `KXKO_V2_AGENT_ENABLED=0` is retained as an explicit rollback switch. One owner instruction is passed to one model-led conversation, which can issue tool calls repeatedly and continue from durable checkpoints until host-side verification succeeds, the owner cancels, resources require a pause, or a genuine approval/provider blocker occurs. The default agent session has no per-task tool-call, model-turn or wall-clock ceiling. The host process retains a seven-day emergency runtime ceiling. Read-only calls can run concurrently under resource policy; mutating calls remain ordered. The deployed `kxko-agent-v2` Edge Function already discovers live free tool-capable models and tries up to three candidates for the selected profile; paid models remain disabled by default. Optional `KXKO_AGENT_MODEL_FALLBACKS` adds a host-side fallback list for gateway-level quota/availability responses. PR #27 is still draft and unmerged. The local Windows process has not been restarted or authenticated end-to-end tested with this change, so the live agent remains unchanged until the PR is reviewed, merged and installed.

## Remaining migration and validation

1. Complete the authenticated end-to-end Windows smoke test with the deployed v5 gateway, including real application/browser tools, PowerShell, task checkpoint/resume, crash recovery and cancellation.
2. Validate the existing Roblox Studio session/place and visual QA loop; never create a replacement place/session.
3. Exercise Kxko-brief approval and rejection against live permissions, including the new approved-shell continuation and restart recovery while an approval is pending.
4. Implement a scoped Windows elevation broker for genuine administrator-only tasks; current shell execution runs as the normal user and intentionally does not bypass UAC.
5. Continue extracting the remaining legacy monolith into dedicated modules after parity and rollback behaviour are proven.
6. Keep the legacy runtime as rollback until live tests pass; only then enable the V2 flag and merge/cut over.

## Resource philosophy

Use the hosted model for the reasoning that actually moves the task forward. Avoid duplicated model calls, repeated context construction, unnecessary local inference and sequential tool calls when work is independent. Use local CPU/RAM for tool execution and I/O; run independent operations concurrently when safe, but do not chase 100% CPU/RAM. Resource caps are protective guardrails, not a reason to interrupt normal progress.
