# Kxko V3 - fast task runner (design)

Goal: send Kxko one message, get a finished result in about 10 minutes.
Example: "Make a Roblox plugin that generates small towns with streets, houses
and props, and make it look good."

## Why Kxko gets stuck today (diagnosis)

Evidence: the cycle logs of 2026-12-05 and `KXKO_RUNTIME_V2.md`.

1. **The live agent still runs the legacy cycle loop.** The V2 continuous
   tool-use engine exists but is opt-in (`KXKO_V2_AGENT_ENABLED`, documented as
   off). Every owner task therefore goes through "wake up, decide, do one tiny
   action, evaluate, sleep".
2. **A decision step costs 140 s and produces nothing.** In the logs the hosted
   gateway is in cooldown, then `ollama_coder` and `ollama_decision` both time
   out, then a deterministic fallback re-reads another script. The Roblox goal
   never advances, because "read another script" is always a valid fallback.
3. **The default model is `openrouter/free`.** Free routes return 502s and
   are weak at long code generation. Paid / high-RPD models are disabled by
   default, so strong API models are not used where they matter.
4. **Small local models sit in the critical path** (decision and action
   generation) on a machine at 70-90 % RAM. They time out and block.
5. **Small steps for creative work.** Placing parts one by one cannot produce a
   good-looking town. The deliverable must be code that generates the town.

## Design principles

1. One task = one run with a wall-clock budget (default 10 min). No outer
   scheduler loop for owner tasks.
2. Hosted models do all task work. Local AI is never on the task path.
3. Big generations, few round trips: plan once, generate whole modules in
   parallel, assemble, test, fix once or twice.
4. Fail fast and loudly. If no provider works, tell the owner immediately with
   the reason. Never fall back to "read something" loops.
5. Progress must be measurable. Every phase ends with an artifact (plan, file,
   screenshot, test result). A phase with no artifact counts as no progress.
6. Capabilities come from config, not code. The owner edits `kxko_config.toml`.

## Run phases (target: <= 10 min)

| Phase | Budget | Model tier | Output |
|-------|--------|-----------|--------|
| 1. Plan | ~1 min | `planner` | Spec: modules, interfaces, parameters, acceptance checks |
| 2. Generate | ~4 min | `builder` x N in parallel | One complete source file per module |
| 3. Assemble | ~1 min | none (deterministic) | Files / Studio scripts written, lint-checked |
| 4. Verify | ~2 min | `verifier` | Run in Studio, screenshot(s), console errors, check list |
| 5. Fix | ~2 min | `builder` | Targeted patch for failed checks; max 2 rounds |
| 6. Report | seconds | `planner` | Result, how to use it, known gaps |

When the budget expires, Kxko stops and reports the partial result honestly.

### Example: town generator plugin

Plan splits it into independent modules that can be generated at the same time:
`Config` (seeded parameters), `Terrain/Plot` (flat area + lot grid),
`Roads` (grid or organic network, intersections, sidewalks), `Lots` (zoning,
setbacks), `Houses` (parametric houses: footprint, floors, roof, windows, door,
colour palettes), `Props` (trees, lamps, fences, benches), `UI` (plugin toolbar
button, widget with seed / size / density / style, Generate and Undo), and
`Plugin` entry that wires them together with `ChangeHistoryService` for undo.
Generation is deterministic per seed. Verification builds one town, captures
screenshots from two cameras and checks: no overlapping houses, every house
touches a road, no console errors, Undo restores the place.

## Model tiers

Configured in `kxko_config.toml` (`[models.*]`). The runner picks by tier, not
by name; a tier has an ordered provider list and per-provider timeouts. A
provider failure moves to the next entry immediately (no cooldown waiting on
the task path). Paid / high-RPD API models belong in `planner` and `builder`.

## Idle mode

When no owner task is queued, Kxko may use the local model for housekeeping:
summaries, memory cleanup, refreshing notes. Idle work yields instantly when a
task arrives (local model is unloaded, API tiers take over). Idle mode never
calls hosted APIs unless the config explicitly allows it.

## Safety and access

Unchanged from V2: access follows `[access]` in the config; consequential
actions (deleting important data, purchases, account/security changes,
administrator rights) need exact owner approval. Roblox work uses the existing
Studio session and Place; never create a replacement place.

## Migration plan

1. Land config + this design (this PR). No behaviour change.
2. Add `kxko_runtime/task_runner.py` implementing the phases on top of the
   existing continuous tool-use engine and gateway; add tests.
3. Make owner tasks use the runner when `[runner] enabled = true`.
4. Remove local models from the task path; keep them for idle mode only.
5. Live test on a real Roblox task (the town plugin) with legacy loop as rollback.
