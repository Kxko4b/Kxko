# Kxko Rebuild Roadmap

**Branch:** `rebuild/agent-core-20261210`
**Backup:** `C:\Users\halea\KxkoBackups\kxko-full-20261210-180350` (verified, untouched)
**Goal:** Transform Kxko into a genuinely capable autonomous coding agent.

---

## Status: Completed

| Area | Change | Status | Evidence |
|------|--------|--------|----------|
| Cycle workspace | Fixed `_resolve_target` relative repo reads, cycle-control path rejection, workspace/repo classification, `finalize()` | Done + tested | `tests/test_cycle_workspace.py` 12/12 OK |
| Source tools | Added `read_file_range`, `search_files`, `patch_file` actions with validation, verified backups, atomic writes | Done + tested | `tests/test_source_tools.py` 6/6 OK |
| File policy | `kxko_runtime/file_policy.py` - editable repo sources, denied `.git`/`.env`/db/VCS/repos/V2/cycles | Done | |
| Instance lock | `kxko_runtime/instance_lock.py` - Windows mutex / POSIX flock single-instance | Done + tested | `tests/test_instance_lock.py` 1/1 OK |
| Recovery supervisor | `diagnosis_is_safe_to_resume` accepts loop-caused diagnosis-only handoffs; `diagnosed_no_code_change_required` accepted | Done + tested | `test_nvidia_safe_recovery.py` 8/8 OK, `test_recovery_supervisor.py` 19/19 OK |
| Action registry | `kxko_runtime/actions/registry.py` - `ACTION_FIELDS`/`ACTION_REQUIRED_FIELDS` extracted from monolith | Done + tested | `test_permissions.ActionValidationTests` 4/4 OK |
| Execution lease | `kxko_runtime/execution_lease.py` - per-task lease blocks repeated identical failures within a cycle | Done + integrated | |
| Task dedup | `kxko_runtime/task_dedup.py` - persistent fingerprint blocks repeated failures across cycles | Done + integrated | |
| Lease/dedup integration | Integrated into `autonomous_cycle` execution path; failures recorded to lease+dedup | Done + integrated | |
| Git tools | `git_status`, `git_diff`, `git_log`, `git_branch`, `git_add`, `git_commit` actions with repo-aware paths | Done + manually verified | `git_status` shows changes, `git_log` shows history, `git_branch` lists branches |
| Stale checkpoint recovery | Paused loop tasks idle >1h without NVIDIA handoff get one autonomous fresh-conversation attempt | Done + integrated | |

**Pre-existing failures (not regressions):** `test_execution_limits.py` (2 tests - test mock wrapper issues), `test_permissions.py` (2 app-behavior tests), various import-error test modules missing dependencies. Baseline: 26 failures/36 errors. Current: no new regressions introduced.

---

## Roadmap: Remaining Stages

### Stage 5: CI & test completeness (NEXT)
- [ ] Update CI workflow to include `test_agent_runtime.py`, `test_roblox_studio_bridge.py`, `test_source_tools.py`, `test_instance_lock.py`, `test_execution_limits.py`
- [ ] Fix or mark outdated/stale tests (rail builder, v2 host integration)
- [ ] Add coverage report gate

### Stage 6: Preserve & improve existing integrations
- [ ] Roblox bridge: verify existing protocol operations still work; Rail Builder canonicalization
- [ ] Phone Control Deck: activity journal, approval flow
- [ ] Supabase: read efficiency, no destructive ops
- [ ] Manual verification of each integration

### Stage 7: Further monolith refactor (as needed)
- [ ] Extract more of `kxko.py` into focused modules (file_actions, policy, etc.)
- [ ] Keep all existing tests passing

---

## Definition of Done (per stage)

- Code implemented and committed on `rebuild/agent-core-20261210`
- New regression tests added under `tests/`
- All affected tests pass (`py -3 -m unittest discover -s tests`)
- No credentials/secrets committed
- `main` never force-pushed; unfinished work never merged to `main`

---

## Immediate Next Move

Stage 5: examine `.github/workflows/` CI config and update it to run the full relevant test suite including the new tests.
