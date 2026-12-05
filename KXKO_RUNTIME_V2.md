# Kxko Runtime v2 — architecture migration

This branch introduces a replacement runtime core without deleting the existing working integrations. The migration is deliberately staged: the old kxko.py remains the compatibility shell until each subsystem has parity tests and a verified cutover.

## Design rules

1. **Capability-first routing.** Route decisions, engineering, research and evaluation separately. Prefer a configured hosted reasoning model for owner decisions and difficult engineering; use local models as explicit fallbacks. Do not send normal planning through the NVIDIA safety/escalation model.
2. **One task, many steps.** ExecutionOrchestrator executes multiple bounded steps in one run and checkpoints after every step. It pauses on stop requests, blocked actions and unverified completion.
3. **Persistent task state.** TaskJournal stores the goal, plan, current step, attempts and checkpoint independently of model identity or process restarts.
4. **Resource-aware concurrency.** ResourcePolicy adapts concurrency to CPU and memory pressure. It avoids both unnecessary idling and unsafe saturation; 100% CPU/RAM is not a goal.
5. **Evidence before completion.** A task cannot become completed unless the final step explicitly reports verification.

## Current integration in this branch

- AIProvider.generate_json now delegates provider ordering to kxko_runtime.router.
- If ANTHROPIC_API_KEY exists, owner decisions use anthropic_fast_model (or KXKO_ANTHROPIC_FAST_MODEL), while engineering/research use anthropic_reasoning_model (or KXKO_ANTHROPIC_REASONING_MODEL). Both fall back to anthropic_model. Set the fast model to the exact Haiku model ID enabled for the account; no model ID or API entitlement is assumed.
- If Anthropic is not configured or fails, the secured Supabase gateway is tried, followed by task-appropriate local models.
- Evaluation stays local and does not consume hosted quota.
- The journal is connected to the existing action loop: it persists task identity, step count, redacted result checkpoints and resume context. Active goals/projects use a short continuation interval instead of the default idle poll. The bounded multi-step orchestrator is tested but is not yet the executor for every legacy tool. Do not describe the migration as fully deployed until that cutover and live validation are complete.

## Migration sequence

1. Add and test the new runtime primitives (this commit).
2. Adapt existing action tools behind a stable executor interface.
3. Move owner inbox, goals and project work onto TaskJournal with migration/backfill.
4. Replace the single-action polling cycle with the bounded multi-step orchestrator.
5. Move verification and recovery into explicit policies; retain existing safety/permission checks.
6. Run parity tests and staged live sessions; only then make v2 the default entry point.
7. Retire duplicated legacy paths after successful operation and backup validation.

## Resource philosophy

Use resources when there is useful work to do, not just to produce utilization graphs. Keep one heavy local model resident at a time, prefer hosted fast models for low-latency reasoning when configured, parallelise independent I/O-bound work, and serialise large-model inference when memory is tight. Every task has a bounded step/time budget and durable checkpoints.
