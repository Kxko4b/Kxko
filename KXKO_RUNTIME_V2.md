# Kxko Runtime v2 — API-led agent runtime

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

## Model profile terminology

A profile is a routing/configuration label, not a special Claude personality or an extra reasoning stage. For example, `anthropic_fast` can point at a configured Claude Haiku model ID. In the previous design, `anthropic_fast` and `anthropic_reasoning` could be separate providers for different categories of calls. **The target design does not use a fast model to decide what another model should do.** It chooses the task's actual agent model and that model both decides and emits tool calls. Any model change during a task must be explicit and preserve the conversation/tool state.

## Current branch status — not yet the target runtime

This branch is still a migration in progress. The following pieces exist:

- Capability-based provider routing and optional Anthropic model configuration.
- Resource-aware local-model policy.
- SQLite task journal with redacted checkpoints.
- A bounded orchestrator and integration into the legacy goal loop.
- Deterministic evaluation for read-only inspection results.

**Important gap:** the current implementation still relies on repeated autonomous goal cycles and the legacy action/decision path. The current bounded orchestrator is transitional and does not yet satisfy the API-led continuous tool-use contract above. It must be replaced, not treated as the final design.

## Required migration

1. Introduce a single hosted-model tool-use session interface that accepts the task and tool catalog, returns tool calls/final responses, and carries conversation state forward.
2. Convert existing integrations into typed tools with schemas, capabilities, risk levels, permission gates, timeouts and structured results.
3. Add batch/high-level tools for tasks that currently require many tiny low-level operations (for example, complete model-building operations in Roblox Studio or Blender).
4. Make the local executor run tool calls, enforce policy, return results and keep checkpoints. It must not invoke a separate local decision model for each step.
5. Migrate task/goal/project state to the persistent task ledger and support safe resume/cancel.
6. Add tests for multi-tool responses, concurrent independent calls, dependent tool ordering, same-session continuation, approval pauses, cancellation, resume, loop detection, and verified completion.
7. Validate against real tasks in a staged environment before changing the live entrypoint or merging.

## Resource philosophy

Use the hosted model for the reasoning that actually moves the task forward. Avoid duplicated model calls, repeated context construction, unnecessary local inference and sequential tool calls when work is independent. Use local CPU/RAM for tool execution and I/O; run independent operations concurrently when safe, but do not chase 100% CPU/RAM. Resource caps are protective guardrails, not a reason to interrupt normal progress.
