# 394 — CFD-RUN-QUALITY-LABEL-1

Status: ready
Depends on: none

## Goal

Every CFD case run returned by the server carries a deterministic reliability label derived on read from the run's
own record and contract: the label, the checks behind it (mesh check, residual convergence, measurement, mesh
independence) and short plain reasons. The Design CFD run list shows this label instead of a plain "Finished", so
a finished run that never met its residual target can no longer look like a good result.

## Why

Directive L20261127191802-5834, item 22 (run quality checks for numerical solvers: a run gets a reliability label,
and unreliable runs never silently feed decisions). The reuse check found the pieces already built for spec 216:
a `checkMesh` gate that refuses bad meshes before solving, a residual-convergence test, a three-mesh GCI study and a
reduced-model publication that refuses unconverged runs. What is missing is the per-run label: today a run that hit
`max_iterations` without meeting `residual_target` is recorded `state="finished"` with a `measured` measurement and
shown with the same green "Finished" badge as a converged run. Process solves already label non-converged results
(`results_view.py`) and FEM evidence already has verdicts (`evidence_verdict.py`), so this slice is CFD only.

### Reuse check (invariant 1)

- `backend/app/modules/engineering/evaluator_contracts.py::Verdict` is the shared label vocabulary
  (`usable`, `usable_with_warnings`, `unchecked`, `not_usable`), already used for FEM, mesh and literature
  verdicts. This spec reuses it; no new vocabulary.
- `backend/app/modules/bluecad/cfd_pipe/mesh_check.py::evaluate_mesh` refuses a run before solving, so a run that
  reached the solver passed the mesh gate; `mesh_status` in `run.json` records that.
- `backend/app/modules/bluecad/cfd_pipe/residuals.py::converged` computes `residual_converged`, stored in `run.json`
  by `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_perform`.
- `backend/app/modules/bluecad/cfd_pipe/mesh_study.py::three_mesh_study` exists but only runs inside reduced-model
  publication; a per-run mesh-independence result is not stored, so this slice reports it as not evaluated.

## Code facts checked at `ffd111e2`

- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_perform` writes `state`, `case_status`, `mesh_status`,
  `mesh_reason`, `solver_status`, `solver_reason`, `residual_converged`, `iterations` and `measurement` into
  `run.json`; a finished run gets `measure_run`'s result whether or not `residual_converged` is true.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run` and `backend/app/modules/bluecad/cfd_pipe/case_runs.py::list_runs`
  return the settled record plus `live`; both are served by
  `backend/app/modules/workspaces/design_components.py::list_component_cfd_runs` and
  `backend/app/modules/workspaces/design_components.py::get_component_cfd_run`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run_contract` returns the run's own `PipeStudyContract`.
- `backend/app/modules/bluecad/cfd_pipe/contract.py::SolverControls` holds `max_iterations` and `residual_target`.
- `backend/app/modules/bluecad/cfd_pipe/study_from_runs.py::study_points` refuses unfinished or unmeasured runs, and
  its mesh-study path refuses runs without `residual_converged`.
- `frontend/src/pages/cfdResultsCompare.ts::runBadge` returns `{ state: "ready", detail: "Finished" }` for every
  finished run.

## Scope

In scope:
- New pure module `backend/app/modules/bluecad/cfd_pipe/run_quality.py` with
  `run_quality(record: dict, contract: PipeStudyContract | None) -> dict` returning
  `{"label": Verdict, "reasons": [str, ...], "checks": [{"id", "status", "detail"}, ...]}`. Checks, in order:
  - `run_state`: `pass` when `state == "finished"`; `fail` for `failed`, `stopped`, `interrupted` or any other
    settled non-finished state; `not_evaluated` while the run is active (`queued`, `running`, `stopping`).
  - `mesh_check`: `pass` when `mesh_status == "accepted"`; `fail` when it is `"refused"` (with
    `mesh_reason`); `not_evaluated` when absent.
  - `residual_convergence`: `pass` when `residual_converged` is true; `fail` when it is false on a finished run, with
    the detail "residual target <target> not met after <iterations> of <max_iterations> iterations" (target and
    maximum from the contract; when the contract is unreadable, say so instead of inventing numbers);
    `not_evaluated` when the field is absent (records that predate it).
  - `measurement`: `pass` when `measurement.status == "measured"`; `fail` otherwise, with its reason.
  - `mesh_independence`: always `not_evaluated` in this slice, detail "no mesh-independence study recorded for
    this run; a published reduced model runs one".
- Label rule: any `fail` → `not_usable`; else an active run or a `not_evaluated` required check (`run_state`,
  `mesh_check`, `residual_convergence`, `measurement`) → `unchecked`; else `mesh_independence` not evaluated →
  `usable_with_warnings`; else `usable`. `reasons` lists the failing details first, then the not-evaluated ones,
  each at most 200 characters.
- `read_run` and `list_runs` add `"quality": run_quality(record, contract)` to every returned record, reading the
  contract with `read_run_contract` and passing `None` when it cannot be read. Never written to `run.json`.
- Frontend: `CfdRun` in `frontend/src/api/designProject.ts` gains the optional `quality` field; `runBadge` maps
  `not_usable` on a finished run to `{ state: "failed", detail: "Finished · <first reason>" }`,
  `usable_with_warnings` to `{ state: "ready", detail: "Finished · converged · mesh independence not studied" }`,
  `usable` to `{ state: "ready", detail: "Finished · converged" }`, and keeps today's behaviour when `quality` is
  absent. The compared-run block in `frontend/src/pages/CfdResultsCompare.tsx` shows one line
  "Not converged: values are a last iterate" above the measured values of a `not_usable` finished run.

Out of scope (binding non-goals):
- Any change to solver execution, mesh refusal, convergence criteria, measurement or reduced-model publication.
- Running or storing a per-run mesh-independence study; FEM and process labels (already exist).
- A Hermes knowledge view for CFD runs (PARK: add after this label exists, so the view can carry it).
- Schema changes, new dependencies, new routes.

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/run_quality.py` (new)
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py`
- `backend/tests/test_cfd_run_quality.py` (new)
- `frontend/src/api/designProject.ts`, `frontend/src/pages/cfdResultsCompare.ts`, `frontend/src/pages/CfdResultsCompare.tsx`
- `frontend/tests/cfd-results-compare.mjs`

## Design constraints

- Derived on read, deterministic, no I/O beyond the existing `run.json` and `contract.json` reads; never raises for a
  malformed record (missing or wrong-typed fields become `not_evaluated` or `fail` with a plain reason).
- Reuse `Verdict` from `evaluator_contracts.py`; do not add a parallel label type.
- No paths in reasons or details. Existing fields of the run record are unchanged.

## Acceptance criteria

1. A finished, measured run with `residual_converged: false` is labelled `not_usable`, and its first reason names
   the residual target and the iteration counts from its contract.
2. A finished, measured, converged run is labelled `usable_with_warnings` with the mesh-independence reason.
3. Failed, stopped and interrupted runs are `not_usable`; queued and running runs are `unchecked`; a finished record
   without `residual_converged` is `unchecked`.
4. A run whose contract cannot be read still gets a label, with a reason saying the contract is unreadable.
5. `GET .../cfd-runs` and `GET .../cfd-runs/{run_id}` include `quality`; `run.json` on disk is unchanged by a read.
6. The run picker shows a failed badge for a finished non-converged run and a ready badge for a converged one; the
   compared block shows the "Not converged" line only for `not_usable` finished runs.

## Required tests

- `backend/tests/test_cfd_run_quality.py`: unit tests of `run_quality` for each criterion 1–4 with hand-built
  records and a contract fixture, plus one test through `list_runs`/`read_run` on a temporary data root that asserts
  criterion 5 (file bytes before and after the read are equal).
- `frontend/tests/cfd-results-compare.mjs`: `runBadge` cases for the three labels and the absent-`quality` case.
- UI walk: extend `e2e/cfd_pipe_walk.mjs` (or the walk that renders the run picker) to assert the badge text on the
  runs it already produces; attach its evidence directory to the PR. If the walk cannot produce a non-converged
  run without fabricating one, say so in the PR and cover that case by the static test only.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, STATUS row moved to `merged` with the PR link, the
Hermes CFD view recorded as a PARK item in `docs/FUTURE_IMPROVEMENTS.md`.
