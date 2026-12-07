# 455 — CFD-STUDY-SETTINGS-1

Status: planned
Depends on: none

## Goal

The Design CFD study screen can inspect and edit every supported setting in a saved smooth-tube study, including solver
controls and inlet alternatives. After a run, it shows the exact saved contract used by that run, its known source,
errors and solver log, and can use edited settings for a new run.

## Why

The typed study contract supports values that the form cannot round-trip. An advanced saved template currently produces
an error instead of editable controls. This breaks the external-tool rule in `AGENTS.md` and prevents the engineer from
checking or repeating a run with one changed setting.

## Removes or replaces

- Replace `studyTemplateForm.ts::formFromStudyContract`'s refusal of valid non-default inputs with a complete round trip.
- Replace the fixed outlet-pressure text and velocity-only inlet field with controls for the supported contract choices.
- Do not add a second CFD execution path or another solver wrapper.

## What you will see

- In Design → CFD → Results → CFD study templates, apri un modello salvato e trovi modificabili velocità o portata, ingresso,
  pressione in uscita, mesh e limiti del solutore, con i valori effettivamente salvati.
- Dopo un run, apri il risultato e vedi le impostazioni esatte usate in quel run, la loro provenienza quando è nota,
  gli errori e il registro del solutore.
- Cambi un valore, salvi il modello e rilanci: il nuovo run usa il nuovo modello; il vecchio mantiene i propri valori.

## Code facts checked at `66b5aa9b`

- `backend/app/modules/bluecad/cfd_pipe/contract.py::PipeStudyContract` validates the inlet, outlet, regime, wall treatment,
  mesh level and solver controls.
- `backend/app/modules/bluecad/cfd_pipe/contract.py::Inlet` accepts exactly one of mean velocity and flow rate, plus
  turbulence intensity and mixing length.
- `backend/app/modules/bluecad/cfd_pipe/contract.py::SolverControls` owns the native iteration, residual and wall-time
  limits.
- `frontend/src/pages/studyTemplateForm.ts::formFromStudyContract` rejects valid contracts with non-default solver,
  inlet or outlet settings.
- `frontend/src/pages/studyTemplateForm.ts::buildStudyContract` writes a velocity inlet, zero outlet pressure and default
  solver settings.
- `frontend/src/pages/StudyTemplatesPanel.tsx::StudyTemplatesPanel` shows saved templates and the editor beside the runs.
- `frontend/src/pages/CfdRunsPanel.tsx::CfdRunsPanel` displays errors and solver events but not the run's saved contract.
- `backend/app/modules/workspaces/design_components.py::record_study_template` stores the contract and whole-template
  `updated_by`; `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_run` stores each run's exact `contract.json`.

## Scope

In scope:
- Extend the existing editor and TypeScript contract type to round-trip all supported `PipeStudyContract` native
  settings. Preserve the derived fluid domain as read-only geometry, and validate both inlet modes using the effective
  mean velocity before saving.
- Keep backend validation authoritative. Surface field and run errors without replacing them with guessed values.
- Expose the exact contract saved with a run through a bounded, read-only component route, and show it alongside the
  existing run log. A later template edit must not change the historical run display.
- Show a truthful whole-template/run source from recorded provenance: user, chat, local model or default when provable;
  historical or ambiguous sources display `unknown`. Do not infer per-field provenance from equality to defaults.
- Show each native setting's units and bounds, including solver wall time and the inlet turbulence parameters.
- Permit the full contract mesh range (-2 through 4); the current form's 0 through 4 limit excludes two valid coarse
  levels. Label the negative levels as coarse meshes rather than implying they are production-quality evidence.

Out of scope (binding non-goals):
- New CFD geometries, solver algorithms, physics or numerical defaults.
- Per-field authorship history; the current storage records one actor for the template as a whole.
- Changing the historical run contract or automatically rerunning when a template is edited.

## Design constraints

- The run detail reads the immutable `contract.json` saved at start, not the current template.
- Existing component revision checks, tool binary validation, run admission and digest rules stay in force.
- A source label must be based on recorded provenance. A missing source remains explicitly unknown.
- The existing run console remains the owner of errors and logs; the settings view uses that same selected run.

## Acceptance criteria

1. A saved valid contract with either inlet mode and non-default solver, inlet and outlet values opens in the editor and
   saves again with the same values and digest when unchanged.
2. The form rejects invalid bounds and regime combinations before submit, while the backend still rejects invalid
   direct requests. No supported native input is silently reset on edit.
3. Run A and run B started from different revisions show their own exact contracts and honest source labels after the
   template changes; logs and errors remain visible.
4. A browser walk from a clean profile reaches the screen using visible controls and checks the three Italian lines
   above, including editing a setting and starting a second run with a fake or local toolchain.

## Required tests

- Extend `frontend/tests/216-study-template-form.mjs` with both inlet modes and non-default native values.
- Extend `backend/tests/test_216_component_study_templates.py` for unchanged round trip and source response.
- Extend `backend/tests/test_216_case_runs.py` for immutable per-run contract reads and provenance.
- Frontend build and the CFD browser walk under `e2e/`.

## Definition of done

Test gate green on the exact head, severe diff review, browser evidence attached, spec status updated. Build begins only
after the maintainer's direction check and adversarial spec review.
