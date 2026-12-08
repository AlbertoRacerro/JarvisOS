# 460 — CFD-GEOMETRY-ADMISSION-1

Status: ready
Depends on: 455

## Goal

A CFD study starts only when its saved contract describes the Design component's currently attached geometry. An unsupported
body or a geometry changed since the template was saved produces a clear refusal before any solver case is queued. This
closes a path that can report a smooth-tube result while the CAD view shows different geometry.

## Removes or replaces

- Replaces the unguarded template load in `start_component_cfd_run` with a current-geometry admission check.
- Adds no new geometry, solver, study setting, or execution path. The current smooth-tube domain remains the only supported
  domain until a separately validated insert study exists.

## What you will see

- In Design → CFD, se la geometria collegata non è supportata, premi Run e vedi perché non è supportata.
- Se cambi la geometria dopo aver salvato lo studio, premi Run e vedi che occorre aggiornare il modello in CFD study templates.
- Dopo aver salvato uno studio compatibile con la geometria corrente, premi Run e il caso parte con quella geometria.

## Code facts checked at `06a2a796`

- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` derives a domain only from exactly one `tube_run`
  part and refuses any other part or connection.
- `backend/app/modules/workspaces/design_components.py::_current_fluid_domain` reads the component's attached candidate
  GeometrySpec and returns an explicit reason when its domain cannot be derived.
- `backend/app/modules/workspaces/design_components.py::record_study_template` requires a contract domain equal to the
  current attached domain when saving.
- `backend/app/modules/workspaces/design_components.py::start_component_cfd_run` reads a saved contract but does not
  compare its domain with the current attached geometry before calling `case_runs.start_run`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_run` writes the supplied contract and queues the case; it
  has no Design geometry lookup.
- `backend/app/modules/workspaces/design_components.py::attach_component_geometry` and
  `::put_component_feature_history` leave saved study templates in place when changing the attached candidate.
- `backend/app/modules/workspaces/design_versions.py::_fork_content` copies attached geometry into a new
  version but not study templates; this is not the stale-template route.
- `frontend/src/pages/CfdRunsPanel.tsx::CfdRunsPanel` already shows run-request errors in an alert; `frontend/src/api/studio.ts::request`
  carries the backend's string `detail` into that error.

## Scope and constraints

- The Design run-admission endpoint reads the template and current attached domain in the same database connection
  before calling `case_runs.start_run`. Refuse unsupported or absent geometry with HTTP 409 and the existing domain
  reason. Refuse a different domain with HTTP 409 and a message to re-save the study in CFD study templates. Compare the
  whole `FluidDomain`, including its whole-spec digest, as the save path does. Even a change outside the bore requires a
  conservative re-save. Preserve exact revision and digest rules.
- The check describes geometry at admission. A simultaneous attachment immediately after the read can change the CAD
  view; the run's immutable `geometry_digest` and contract show what was actually queued. This slice does not add a
  cross-store transaction between SQLite and the case directory.
- Do not infer the domain from a visible preview, a previous template, or a run's old `contract.json`.
- Preserve existing smooth-tube runs and their historical reads. A CAD change does not rewrite or erase earlier runs.
- A refusal must queue no run or solver work. It should be visible in the existing CFD run panel, where API errors appear.
- The supported geometry contract remains explicit; multipart or insert geometry must wait for its own validated domain
  and meshing path. No body is silently ignored.

## Acceptance criteria

1. A saved smooth-tube template followed by attaching an unsupported multipart candidate cannot start a CFD run; the
   response explains the unsupported geometry and the run count remains unchanged.
2. A saved smooth-tube template followed by attaching a different supported smooth tube cannot start a CFD run until the
   template is saved against the new domain; no case is queued during refusal.
3. Saving a valid template against the current supported tube permits a run. Regression: earlier runs still display
   their own immutable contracts after a geometry change.
4. A browser walk from `/` through visible controls checks the three Italian lines above with local or fake tools.

## Required evidence

- Focused offline tests in `backend/tests/test_216_case_runs.py` for unsupported and stale geometry, with a spy that
  proves `start_run` was not called and no run directory was created; an existing supported run path still passes.
- No frontend change is expected. Verify that `studio.ts::request` preserves a string refusal detail and
  `CfdRunsPanel.tsx::CfdRunsPanel` displays it in its existing alert.
- A browser walk from a clean profile at `/` through visible controls, using a temporary data-root copy with a
  multipart candidate and a changed smooth-tube candidate, checks the refusals and a compatible run with the local or
  fake toolchain. Green exact-head CI and severe diff review follow before merge.

## Readiness and direction

Ready after the two-call adversarial review. Dependency 455 merged in PR #518. Implementation waits for the
direction-check answer. This spec does not authorize an insert CFD study; it repairs the present admission boundary first.

## Adversarial review response

Call 1 found no blocking issue and six P2 points. The writer accepts all six: the read shares one DB connection and the
remaining concurrent-attach window is explicit; statuses, whole-domain comparison and conservative digest are named;
earlier-run proof is labelled a regression; the existing UI error path is checked; the Italian text now matches the
refusal; and version cloning and the only `case_runs.start_run` caller are checked in code. The browser walk retains a
compatible run because the direction check requires all three visible outcomes; it uses a temporary data-root copy.
Call 2: GO. The reviewer found no P0 or P1 remaining in the revised admission boundary.
