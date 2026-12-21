# Kxko Architecture v3

This document describes the package layout introduced on
`architecture/kxko-core-v3`. It is a staged refactor: `kxko.py` remains the
running host and composition root, while pure logic, runtime primitives and
policy live in focused packages that are independently testable.

## Goals

1. **One direction of dependencies.** Lower layers never import the host.
2. **Small, named modules.** Each package has a single responsibility and a
   short `__init__.py` that documents its layout and public API.
3. **Zero behaviour change by default.** Existing `kxko.<name>` entry points,
   monkeypatch seams and on-disk state keep working.
4. **Cheaper hot paths.** Avoid repeated serialisation, fsyncs per event and
   prompt rebuilds where it is safe to do so.

## Package layout

```
kxko_core/                 dependency-free foundation (stdlib only)
  settings.py              defaults, config loading/validation, BudgetExceeded
  clock.py                 now(), current_time_context()
  budget.py                ExecutionBudget, MAX_ACTIONS_PER_CYCLE
  redaction.py             REDACTION_PATTERNS, redact_sensitive()
  storage.py               connect(), connection(), schema bootstrap + pruning

kxko_domains/              pure domain logic extracted from kxko.py
  owner_messages.py        owner intent + phone payload normalisation
  actions.py               action-result envelopes, coercion, colour arguments
  roblox.py                Roblox / Rail Builder policy, scenery, evaluation
  context.py               bounded model context, redaction, task payload
  workspace.py             workspace paths, summaries, work instructions
  recovery.py              provider retry, NVIDIA recovery, owner status
  desktop.py               desktop app discovery, foreground window inspection
  blender.py               Blender inspection-derived geometry helpers
  utils.py                 arithmetic replies, browser URL permission policy

kxko_runtime/              execution runtime
  agent/                   continuous tool-use agent (was agent.py)
    types.py               ToolSpec, AgentResult
    specs.py               tool schema projection, ActionToolAdapter
    policy.py              intent, risk, preflight and tool guidance
    memory.py              task memory, failure lessons, compaction
    execution.py           tool execution, recovery, owner messages
    session.py             ContinuousToolAgent loop
  agent_gateway/           hosted model transport (was agent_gateway.py)
    transport.py           SupabaseToolTransport.__init__ / __call__
    compaction.py          context-overflow detection and compaction
    local_fallback.py      local Ollama decision fallback
    fallback.py            multi-provider AI Assist fallback
  ...                      orchestrator, journal, capabilities, policies, etc.

kxko.py                    composition root, CLI and compatibility re-exports
```

### Dependency direction

```
kxko.py  ──►  kxko_runtime/*  ──►  kxko_domains/*  ──►  kxko_core/*
   │                 │                   │                    ▲
   └─────────────────┴───────────────────┴────────────────────┘ (stdlib / kxko_core only)
```

- `kxko_core` and `kxko_domains` import nothing from `kxko.py`.
- `kxko_runtime` modules may import `kxko_core`, `kxko_domains` and sibling
  runtime modules, but not the host.
- `kxko.py` is the only place that imports every layer and wires them to
  runtime state (`DB`, `CONFIG`, `WORKSPACE`, `AI`, `PHONE`, ...).

## Compatibility seams

The host is still the public surface for tests and launchers, so v3 keeps
these rules:

- **Re-exports.** Every function moved to `kxko_domains/*` is imported back
  into `kxko.py` with the same name. `kxko.build_roblox_scenery_groups` etc.
  remain valid.
- **Late-bound wrappers.** `execution_limits`, `load_config`,
  `memory_settings`, `browser_settings`, `now`, `current_time_context`,
  `redact_sensitive`, `database_connection` and `_prune_events` are thin
  wrappers in `kxko.py` that read the host's mutable `CONFIG` / `DB` /
  `MAX_MEMORY_CONTENT_CHARS`. `unittest.mock.patch.object(kxko, ...)` on
  those names still affects host code.
- **`sys.modules` entry points.** `kxko_runtime.agent` and
  `kxko_runtime.agent_gateway` are packages; their `__init__.py` re-exports
  the same public names as the old flat modules, and
  `kxko_runtime.agent_gateway` keeps `urllib.error` / `urllib.request` as
  package attributes so existing `patch(...)` targets resolve.
- **Mixins, not inheritance chains.** `ContinuousToolAgent` and
  `SupabaseToolTransport` compose mixins (`Policy`, `Memory`, `Execution`;
  `Compaction`, `LocalFallback`, `Fallback`). Mixins that call sibling
  staticmethods through the concrete class name bind that reference at the
  bottom of `session.py` / `transport.py`, so `agent._private_method(...)`
  behaviour and `@staticmethod`/`@classmethod` semantics are unchanged.
- **Host path depth.** Code that resolves repo/workspace paths from
  `__file__` was adjusted for the extra package directory
  (`parents[2]` in `kxko_runtime/agent/session.py`).

## Efficiency changes in v3

- **SQLite WAL + `synchronous=NORMAL`** in `kxko_core.storage.bootstrap_database`.
  Readers (desktop app, phone bridge, monitors) no longer block on agent
  writes and the agent avoids an fsync per memory event. `busy_timeout=5000`
  is applied to every connection.
- **Memoised prompt-cache key** in `SupabaseToolTransport`.
  `_derive_prompt_cache_key` hashes the system prompt and tool catalogue once
  per session instead of re-serialising the whole tool catalogue every turn.
- Extracted modules are smaller, which shortens import and tooling passes and
  makes it cheaper to test policy without loading the host.

## Repository layout

Historical one-off scripts (`patch_*.py`, `apply_*.py`, `upgrade_*.py`,
debug probes) live in `archive/scripts/`. Backup copies (`*.backup*`,
`*.bak`, `*.before-*`) and the legacy empty `kxko.db` live in
`archive/backups/`. Neither directory is imported at runtime.

## Migration status

| Area | Status |
|------|--------|
| `kxko_core` foundation package + host wrappers | Done |
| `kxko_runtime/agent` package split | Done |
| `kxko_runtime/agent_gateway` package split | Done |
| `kxko_domains` extraction of pure host logic | Done (~2,400 lines moved) |
| SQLite WAL / connection tuning | Done |
| Prompt-cache key memoisation | Done |
| Repository archive of one-off scripts/backups | Done |
| Split `run_kxko_v2_session`, `autonomous_cycle`, `execute_action` | Next |
| Split `kxko_runtime/cycle_workspace.py` | Next |
| Move remaining integrations behind `kxko_core` settings | Later |

## Testing

Run tests with the project interpreter, because the system `python` on Windows
may be the Microsoft Store stub:

```powershell
.\.venv-voice\Scripts\python.exe -m unittest tests.test_kxko_core
```

`tests/test_kxko_core.py` covers the foundation packages, the new package
exports, WAL/schema bootstrap, redaction, budget enforcement and prompt-cache
memoisation. Existing regression suites for the agent, gateway and moved
domain helpers remain the authority for behavioural compatibility.

CI workflows reference the package globs (`kxko_runtime/agent/**`,
`kxko_runtime/agent_gateway/**`, `kxko_core/**`, `kxko_domains/**`) and
compile-check packages recursively.
