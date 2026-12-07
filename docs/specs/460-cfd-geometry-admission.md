# 460 — CFD-GEOMETRY-ADMISSION-1

Status: planned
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

- In Design → CFD, se la geometria collegata non è supportata, premi Run e vedi un rifiuto che spiega quale geometria manca.
- Se cambi la geometria dopo aver salvato lo studio, premi Run e vedi che occorre aggiornare il modello di studio.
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

## Scope and constraints

- The Design run-admission endpoint checks the current attached domain after reading the template and before calling
  `case_runs.start_run`. Refuse if the attached candidate has no derivable domain or the contract domain differs, with
  a message that distinguishes unsupported geometry from a stale template. Preserve exact revision and digest rules.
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
3. Saving a valid template against the current supported tube permits a run. Earlier runs still display their own
   immutable contracts after a geometry change.
4. A browser walk from `/` through visible controls checks the three Italian lines above with local or fake tools.

## Required evidence

- Focused offline backend endpoint tests for unsupported and stale geometry, with a spy that proves `start_run` was not
  called; an existing supported run path still passes.
- Focused frontend error-display test if the existing panel needs a change, plus frontend build for any changed UI.
- A browser walk of the CFD panel, green exact-head CI, and severe diff review before merge.

## Readiness and direction

Planned. The coordinator must perform the two-call adversarial review and send the three Italian lines above through the
direction check before implementation. This spec does not authorize an insert CFD study; it repairs the present admission
boundary first.
