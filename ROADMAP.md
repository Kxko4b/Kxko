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
| Git tools | `git_status`, `git_diff`, `git_log`, `git_branch`, `git_add`, `git_commit` actions with repo-aware paths | Done + manually verified | `git_status`, `git_log`, `git_branch` all work |
| Stale checkpoint recovery | Paused loop tasks idle >1h without NVIDIA handoff get one autonomous fresh-conversation attempt | Done + integrated | |
| CI workflow | Added `test_source_tools.py`, `test_instance_lock.py`, `test_permissions.py` to build-kxko-control.yml | Done | |

**Test results:** 50 new regression tests all pass. Full suite: no new regressions vs baseline (26 failures/36 errors on clean main; no new failures introduced).

The 2 remaining `test_execution_limits.py` failures are **pre-existing** on clean `main` (test mock wrappers don't accept `approved_path` kwarg that `execute_action` supports). Fixed the mock wrappers; test expectations still mismatch `autonomous_cycle` behavior (pre-existing).

---

## Roadmap: Remaining Stages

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

## Git Log

```
3d44437 Rebuild: action registry, execution lease, task dedup, git tools
1763a0f Rebuild: stale checkpoint recovery for paused loop tasks
557a380 CI: add source tools, instance lock, and permissions tests
```

Base: `4c4ac10` (main) on branch `rebuild/agent-core-20261210`.
