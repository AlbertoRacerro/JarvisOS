# 455 — CFD-STUDY-SETTINGS-1

Status: ready
Depends on: none

## Goal

The Design CFD study screen can inspect and edit every supported setting in a saved smooth-tube study, including solver
controls and inlet alternatives. After a run, it shows the exact saved contract used by that run, its known source,
errors and solver log, and can use edited settings for a new run. The editor's fields come from the backend contract
schema, so a later study contract (for example a tube with internal inserts) gets its native settings in the form
without a new hand-written editor.

## Why

The typed study contract supports values that the form cannot round-trip. An advanced saved template currently produces
an error instead of editable controls. This breaks the external-tool rule in `AGENTS.md` and prevents the engineer from
checking or repeating a run with one changed setting.

## Removes or replaces

- Replaces the hand-written field list and the TypeScript copy of the contract's bounds in
  `frontend/src/pages/studyTemplateForm.ts` (`formFromStudyContract`, `buildStudyContract`) with controls rendered from
  the backend JSON schema of `PipeStudyContract`. Only the cross-field rules the schema cannot express stay hand-written
  in the form: regime to turbulence model and wall treatment, and the mean velocity derived from a flow rate.
- Removes `formFromStudyContract`'s refusal of valid non-default contracts and the fixed outlet-pressure text.
- Adds no second CFD execution path, solver wrapper or run-contract route.

## What you will see

- In Design → CFD → Results → CFD study templates, apri un modello salvato e trovi modificabili velocità o portata, ingresso,
  pressione in uscita, mesh e limiti del solutore, con unità e limiti, e con i valori effettivamente salvati.
- Dopo un run, apri il risultato e vedi le impostazioni esatte usate in quel run, con l'impronta del modello da cui è
  partito, gli errori e il registro del solutore.
- Cambi un valore, salvi il modello e rilanci: il nuovo run usa il nuovo modello; il vecchio mantiene i propri valori.

## Code facts checked at `7487f21d`

- `backend/app/modules/bluecad/cfd_pipe/contract.py::PipeStudyContract` (strict, frozen) holds `domain`, `fluid`, `inlet`,
  `outlet_pressure_pa`, `regime`, `turbulence_model`, `wall_treatment`, `mesh_level` (-2..4) and `solver`; its validator
  checks regime/model/wall compatibility, Reynolds range and development length.
- `backend/app/modules/bluecad/cfd_pipe/contract.py::Inlet` takes exactly one of `mean_velocity_m_s` (≤ 50) and `flow_rate_m3_s` (no upper bound), plus
  `turbulence_intensity` and `mixing_length_over_d`; `backend/app/modules/bluecad/cfd_pipe/contract.py::SolverControls` holds `max_iterations`,
  `residual_target`, `wall_time_limit_s`; `backend/app/modules/bluecad/cfd_pipe/contract.py::Fluid` holds `name`, density and viscosity.
- `frontend/src/api/designProject.ts::PipeStudyContract` is hand-written and lacks `solver`, `flow_rate_m3_s` and the
  inlet turbulence fields; it is not in `frontend/src/api/generated`.
- `frontend/src/pages/studyTemplateForm.ts::formFromStudyContract` returns null for valid contracts with non-default
  solver, inlet, outlet or fluid-name values; `::buildStudyContract` writes a velocity inlet, zero outlet pressure and
  default solver settings and mirrors the backend Reynolds and entrance-length checks.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run` (served by
  `backend/app/modules/workspaces/design_components.py::get_component_cfd_run`) returns the run record and quality; `::read_run_contract` reads the
  run's immutable `contract.json` and raises `cfd_run_contract_missing` (404) when absent. `run.json` records
  `template_digest` and a bounded template source category for new runs.
- `backend/app/modules/workspaces/design_components.py::record_study_template` stores one `updated_by` per template; the
  UI path writes `local-user`, agent proposals write their origin.

## Scope

In scope:
- Serve the JSON schema of `PipeStudyContract` (pydantic `model_json_schema()`, with a `unit` in each numeric field's
  schema metadata) from the existing CFD study-template router. Adding unit metadata must not change any contract digest.
- Render the editor's leaf controls (number, integer, enum, and the velocity/flow-rate one-of) from that schema, with
  units and bounds shown. `domain` stays read-only (it is derived from geometry). `fluid.name` is preserved on round trip.
- The backend stays the validator: a save that the backend refuses shows its field errors in the form; the form does not
  copy the backend's physics checks beyond the cross-field rules listed above.
- `read_run` adds the run's exact `contract` (from `read_run_contract`) and its `template_digest`/contract digest; a run
  without a readable contract shows "contract unavailable" instead of failing the run view. The run console shows them
  next to the existing errors and log. A later template edit never changes what an old run shows.
- The template list shows a bounded source category derived from the recorded `updated_by`. New runs snapshot that category at admission and show it with the settings; older runs show unknown. Agent identifiers and per-field authorship are not exposed.

Out of scope (binding non-goals):
- Per-field authorship and exact agent or model identity.
- New CFD geometries, solvers, physics or numerical defaults.
- Failing a study on a CAD body it cannot handle (directive 8676 §3): the next spec in the insert-CFD chain.
- Changing a historical run contract or rerunning automatically when a template changes.

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/contract.py` (unit metadata only), `cfd_pipe/case_runs.py::read_run`
- `backend/app/modules/workspaces/design_components.py` (schema on the study-template router)
- `frontend/src/api/designProject.ts`, `frontend/src/pages/studyTemplateForm.ts`, `StudyTemplatesPanel.tsx`, `CfdRunsPanel.tsx`
- tests named below

## Design constraints

- Existing component revision checks, tool validation, run admission and digest rules stay in force; a contract saved
  unchanged keeps its digest.
- No supported native input is silently reset: every leaf key of `PipeStudyContract().model_dump()` (domain excepted) has a
  control or is shown read-only.
- Mesh levels -2 and -1 are labelled coarse, not production evidence.

## Acceptance criteria

1. A saved valid contract with either inlet mode and non-default solver, inlet, outlet and fluid values opens in the
   editor and saves again with the same values and digest when unchanged.
2. A test fails if a leaf field of the contract has no control (coverage computed from the served schema).
3. Invalid values are refused with visible field errors (from schema bounds in the form, and from the backend for
   cross-field physics); direct invalid requests are still refused by the backend.
4. Run A and run B started from different template revisions each show their own exact contract and digest after the
   template changes; logs and errors stay visible; a run without `contract.json` shows "contract unavailable".
5. A browser walk from a clean profile reaches the screen with visible controls and checks the three Italian lines above,
   including editing a setting and starting a second run with a fake or local toolchain.

## Required tests

- `frontend/tests/216-study-template-form.mjs`: both inlet modes, non-default values, schema coverage.
- `backend/tests/test_216_component_study_templates.py`: schema route, unit metadata, unchanged round-trip digest.
- `backend/tests/test_216_case_runs.py`: `read_run` contract and digest, missing-contract case, mesh level -2 accepted.
- Frontend build and the CFD browser walk under `e2e/`.

## Review

Adversarial review call 1 (reviewer prompt, 2026-12-08): NO-GO on two majors, both accepted. A new run-contract route
is replaced by extending `read_run`. The hand-written form is replaced by schema-driven controls, so the insert-CFD
contract of directive 8676 will not need a new editor. Per-run source labels are dropped because no actor is recorded
per run. Minor points accepted: the fluid name round trip, the missing-contract state, the coverage test, and the
silent-body rule as a named non-goal. Direction: directive 8676 §3 (2026-12-07) names editable solver and inlet
settings in the study form as the first step of the chain, which answers the Slack notice (question
L20261207180723-3945).

## Definition of done

Test gate green on the exact head, severe diff review, browser evidence attached, spec status updated.
