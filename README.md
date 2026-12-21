# Kxko

Kxko is a local autonomous agent with persistent memory, desktop/phone communication and integrations for coding, research, Blender and Roblox Studio.

## Runtime architecture

- KXKO_RUNTIME_V2.md: the new architecture and staged migration plan.
- ARCHITECTURE_V3.md: the v3 package layout (`kxko_core`, `kxko_domains`, `kxko_runtime` packages).
- kxko_core/: dependency-free settings, clock, budget, redaction and SQLite storage helpers.
- kxko_domains/: pure domain logic extracted from `kxko.py` (re-exported by the host).
- kxko_runtime/: capability-first model routing, resource policy, durable task journal and bounded multi-step execution primitives; `agent/` and `agent_gateway/` are packages.
- kxko.py: current compatibility entry point while runtime v2 is migrated and validated.
- CONFIGURATION.md: configuration, execution limits, memory/privacy and phone bridge setup.
- tests/: regression and runtime tests.

## Main integrations

- browser_tools.py, desktop_tools.py, desktop_vision.py, vision_tools.py: browser and desktop interaction.
- blender_tools.py, blender_scene_runner.py: Blender integration.
- roblox_studio_bridge.py, roblox_visual_loop.py: live Roblox Studio integration and visual QA.
- phone_bridge.py, sync_service.py: communication with the Android app and web card.

## Privacy and safety

Secrets stay in environment variables or the secret manager, never in Git. Browser content is untrusted input. Destructive actions remain permission-gated. Task completion requires evidence, not merely a model assertion.

## GitHub updates

Run the managed sync service rather than launching multiple agent copies. It applies safe fast-forward updates and restarts the managed agent after source changes.

A new commit on `main` is picked up by the running sync manager on its next polling cycle. If a safe fast-forward pull succeeds, the manager restarts the managed agent so it loads the updated checkout. A stopped sync manager cannot be woken by a repository commit.

## Continuous owner-task execution

When `KXKO_AGENT_SECRET` is configured, owner instructions use the continuous native-tool agent by default. Set `KXKO_V2_AGENT_ENABLED=0` only as an emergency rollback to the legacy cycle planner.

The continuous agent keeps one model conversation open across tool calls, checkpoints it for restart recovery, and continues until the model reports completion and the host verifies the task. There is no default per-task tool-call, model-turn, or wall-clock ceiling. The process has a seven-day emergency runtime ceiling; the owner stop control, resource-pressure pause, provider availability, context-window constraints, and exact owner-approval gates still apply. Read-only tools may run concurrently when the resource policy allows it; mutating tools are not automatically parallelized.

If the owner asks for a specific amount of working time ("work on this for 3 hours"), that window is stored with the task and completion is refused until it elapses; see `kxko_runtime/work_budget.py`.

Kxko can also maintain its own source through `self_edit_source` (backup, compile, focused test, automatic rollback) in addition to the persisted custom tools created by `create_tool`.

### Per-task cycle workspace

Each continuous task has a durable working folder at `workspace/cycles/<task-id>/`. The same folder is reopened when the task resumes or a different model/provider takes over. It contains a manifest, a rolling task-state summary, tool observations, staged file copies, and backups. The model is instructed to inspect these records before repeating research or file reads; successful file reads are served from the staged copy when the original has not changed.

File edits and newly created repository files are made in the cycle folder first. Only after the host-side completion check succeeds are changed files copied back to their original repository locations. Unchanged files are not rewritten. If the source changed independently while the task was running, Kxko preserves the staged work and pauses rather than overwriting the newer source. The `workspace/` tree remains local and is excluded from Git.

For quota-aware model fallback, set `KXKO_AGENT_MODEL_FALLBACKS` to a comma-separated list of gateway-supported model IDs, ordered by preference after the primary `KXKO_AGENT_MODEL`. When the gateway returns HTTP 402, 429, or 503 for a model, the same conversation and tool schemas are retried against the next configured model. Authentication failures and malformed responses are not hidden by model fallback. The gateway must have access to the configured model/provider routes; this setting cannot override provider RPD limits or create additional quota.
