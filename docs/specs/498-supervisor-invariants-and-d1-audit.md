# 498 — Supervisor invariants & November D1 defect audit (`SUPERVISOR-INVARIANTS-D1-1`)

Status: in_review
Depends on: none
Per il maintainer: aggiunge test invarianti sul percorso reale del supervisore e verifica o corregge i vecchi difetti segnalati a novembre.

## Goal

After this slice, two early quality/reliability commitments from `L20261220143659-51f9` item 3 (`req-def6cd74`) and `L20261220144920-a95f` item D1 are closed with deterministic proof:
1. **Supervisor state-machine invariants as tests (51f9 #3):** a dedicated invariant/property test suite over `scripts/relay_continuity_supervisor.py` that verifies always-true rules (no transient strike counted without a real launch; every wait state is bounded by a finite deadline/limit; no silent loss of `pending` or `last_launch_error` across `Store.save`/`Store.load`; no hold without reason/timestamp; and real launch-path coverage exercising `Supervisor._launch` through `RelayAdapter` with real executables on disk, never mocking the launch path).
2. **Audit and fix of the 5 November defects on v2 (a95f D1):** each of the five historical defects is either proven absent by a dedicated regression test or fixed with a regression test:
   - **D1.1 Review rows that never become merged:** verify `backend/app/modules/coding/pipeline_state.py` reconciliation on single-PR and multi-PR `docs/specs/STATUS.md` rows (ensuring multi-PR rows like `[#615], [#621]` match any listed PR number, not only one).
   - **D1.2 Crash-loop when the spool is not writable:** verify/fix `scripts/host_ops.py::serve` and `Executor.recover()` so an unwritable spool/state directory exits cleanly with a bounded non-zero diagnostic or backs off cleanly instead of crashing in an unhandled traceback loop.
   - **D1.3 Non-existent PR read as "unreadable":** fix `scripts/relay_continuity_probes.py::default_pr_ci_status` and `evaluate_pr_ci` so when `gh pr view` reports a missing PR (`no pull requests found` / `Could not resolve to a PullRequest`), it returns `{"not_found": True}` (distinct from transient `{"unreadable": True}`) and wakes/terminates the wait cleanly instead of retrying indefinitely.
   - **D1.4 "Oversized" error on `repository/ref`:** fix `backend/app/modules/coding/repository_truth.py::RepositoryTruthService._resolve_sha` to request `Accept: application/vnd.github.sha` (returning the 40-byte SHA directly instead of the full commit diff JSON that trips `MAX_AGGREGATE_BYTES` on large commits), keeping fallback JSON parsing if a test stub returns JSON.
   - **D1.5 Independent review that never closes:** verify/fix `backend/app/modules/coding/pipeline_state.py::_review_stage` so merged PRs without legacy PR-comment markers do not stay stuck in an open/pending review state, and verify via tests that v2 supervisor/relay_jobs independent review waits always terminate cleanly on job completion or deadline.

## Why

Directives `L20261220143659-51f9` item 3 and `L20261220144920-a95f` item D1 place both items early (with steps 2–3 of `L20261220080156-42df`) because mocked launch tests hid the Spec 486 failure and two of the five November defects (`default_pr_ci_status` treating missing PRs as `unreadable`, and `_resolve_sha` fetching full commit diffs that exceed `MAX_AGGREGATE_BYTES` on `repository/ref`) are still live in the codebase.

## Removes or replaces

Hardens existing supervisor probes (`scripts/relay_continuity_probes.py`), host-ops spool startup (`scripts/host_ops.py`), and Coding repository/pipeline truth (`backend/app/modules/coding/repository_truth.py`, `backend/app/modules/coding/pipeline_state.py`). Adds focused invariant and D1 regression tests. No new route, UI screen, database table, or dependency is added.

## What you will see

Nessuna modifica visiva all'interfaccia: il supervisore v2 è protetto da test invarianti eseguiti sul percorso di avvio reale, le letture `repository/ref` su commit grandi non falliscono più per risposta troppo grande, un PR inesistente non viene più scambiato per un errore temporaneo di lettura e lo spool non scrivibile non manda in crash-loop il demone.

## Code facts checked at `33bf5325`

- `scripts/relay_continuity_probes.py::default_pr_ci_status` (lines 200–205) returns `{"unreadable": True}` on any non-zero `gh pr view` exit code without distinguishing missing PRs (`Could not resolve to a PullRequest` / `no pull requests found`).
- `backend/app/modules/coding/repository_truth.py::RepositoryTruthService._resolve_sha` (lines 398–414) requests `/repos/{repository}/commits/{safe_ref}` with default JSON `Accept` header, subjecting `repository_ref_truth` to `MAX_AGGREGATE_BYTES` (1 MiB) on commits with large diffs.
- `scripts/host_ops.py::serve` (lines 4236–4275) calls `open_dir(paths.state, create=True)` and `executor.recover()` before the main loop `try/except`, so an unwritable spool/state directory raises an unhandled `PermissionError`/`OSError`.
- `backend/app/modules/coding/pipeline_state.py::_review_stage` (lines 275–322) and `evaluate_pipeline_state` (lines 470–540) evaluate `independent_review` and `reconciliation` from `STATUS.md` rows and PR comments/check runs.
- `scripts/relay_continuity_supervisor.py::Supervisor._launch` (lines 2082–2345) and `scripts/relay_continuity_adapters.py::RelayAdapter` execute real subprocesses via `RelayAdapter.start` / `finish`.

## Capability map entries touched

- `backend/app/modules/coding` (`repository_truth.py`, `pipeline_state.py` — existing wired backend capabilities, no new routes).

## Scope

In scope:
1. **Supervisor state-machine invariant tests (`backend/tests/test_supervisor_invariants.py`):**
   - Property/invariant checks across representative state-machine sequences:
     - No transient strike (`transient_<agent>`) is incremented when launch fails in preflight (`CatalogRefused` or `OSError`) before a process starts.
     - Every wait state (`quota`, `network`, `jobs`, `ci`, `auth`) carries a bounded deadline/limit and reaches a terminal wake or hold rather than looping without bound.
     - `Store.save` / `Store.load` preserves `pending`, `hold`, and `last_launch_error` without silent loss, and `validate_state` rejects malformed invariants.
   - Real launch-path tests (no mocking of `RelayAdapter.start` or `subprocess.Popen`):
     - `Supervisor._launch` invoked with `RelayAdapter(repo, binary=<real temp script>)` for both immediate exit-1 failure (stderr diagnostics captured and redacted) and real session-dir creation, proving the real subprocess launch path works end to end.
2. **D1 audit & fixes with one regression test per item:**
   - **D1.1 (`pipeline_state.py`):** verify/support multi-PR `STATUS.md` rows so merged multi-PR specs reconcile cleanly; add regression test.
   - **D1.2 (`scripts/host_ops.py`):** handle unwritable spool/state paths in `serve()` / `recover()` gracefully (clean diagnostic log + bounded exit/refusal without unhandled traceback crash-loop); add regression test.
   - **D1.3 (`scripts/relay_continuity_probes.py`):** distinguish missing PR (`not_found: True`) from transient `unreadable: True` in `default_pr_ci_status` and handle `not_found` in `evaluate_pr_ci`; add regression test.
   - **D1.4 (`backend/app/modules/coding/repository_truth.py`):** add `accept` header support to `_github_request` / `_read` and use `Accept: application/vnd.github.sha` in `_resolve_sha` (accepting either 40-char plain-text SHA or JSON `{"sha": ...}` for test compatibility) so `repository/ref` never hits `oversized` on large commits; add regression test.
   - **D1.5 (`backend/app/modules/coding/pipeline_state.py` + `relay_continuity_supervisor.py`):** verify/fix `_review_stage` on merged PRs and verify independent-review job wait termination; add regression test.

Out of scope (binding non-goals):
- Frontend UI changes (none needed).
- Database schema migrations or new API routes.
- Changing Windows launchers or live systemd unit files.

## Files likely touched

- `scripts/relay_continuity_probes.py`
- `scripts/host_ops.py`
- `backend/app/modules/coding/repository_truth.py`
- `backend/app/modules/coding/pipeline_state.py`
- `backend/tests/test_supervisor_invariants.py` (new)
- `backend/tests/test_coding_repository_truth.py`, `backend/tests/test_coding_pipeline_state.py`, `backend/tests/test_host_ops.py`, `backend/tests/test_relay_continuity.py`

## Design constraints

- **Risk: High** (touches `scripts/relay_continuity_probes.py`, `scripts/host_ops.py`, and `backend/app/modules/coding/repository_truth.py`). Requires coordinator full diff review, independent second-session High-risk review, and 15/15 CI green on exact head.
- **No mocks on launch-path invariant tests:** the launch-path test must execute a real executable script via `RelayAdapter`, never stub `RelayAdapter.start`.
- **Offline tests only:** all pytest checks run strictly offline with synthetic local executables/stubs.

## Acceptance criteria

1. `backend/tests/test_supervisor_invariants.py` passes offline and exercises: (a) no strike without launch, (b) bounded waits, (c) state persistence invariants, and (d) real `Supervisor._launch` + `RelayAdapter` subprocess execution (immediate failure + session creation).
2. Each of the 5 D1 items has an explicit regression test proving it is either absent or fixed on v2:
   - D1.1 multi-PR / merged row reconciliation in `pipeline_state.py`
   - D1.2 unwritable spool handling in `host_ops.py` without unhandled crash-loop
   - D1.3 missing PR returning `not_found` (not `unreadable`) in `default_pr_ci_status` / `evaluate_pr_ci`
   - D1.4 `_resolve_sha` using `Accept: application/vnd.github.sha` and succeeding without `oversized`
   - D1.5 independent review stage / wait termination on merged PRs and completed review jobs
3. Existing tests (`test_relay_continuity.py`, `test_host_ops.py`, `test_coding_repository_truth.py`, `test_coding_pipeline_state.py`), `ruff`, `mypy` ratchet, and CI gate scripts pass cleanly.

## Definition of done

All acceptance criteria and required tests pass, CI is green on the exact head, coordinator and independent second-session High-risk reviews return GO, and `docs/specs/STATUS.md` is updated (`in_review` -> `merged`).
