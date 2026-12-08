# 470 — Result validity manifest, CFD first slice

Status: draft
Depends on: none

## Goal

Engineering calculation and simulation results disclose the domain actually calculated, material exclusions, missing required inputs, and violated validity ranges alongside their values. The first slice makes the existing Design CFD run quality result carry a deterministic physical coverage manifest for each run. A numerical convergence result remains visible as a separate fact. A run whose physical coverage cannot be established is never presented as a fully usable result.

## Why

A converged solver can still answer a narrower question than the operator asked. The existing CFD run quality checks solver and mesh evidence, but does not state which geometry and physics its result represents. Starting at the already visible run result gives one inspectable contract without inventing a parallel result authority.

## Removes or replaces

Replace the CFD result presentation that can show `Finished · converged` or a bare measured value without adjacent physical scope. Extend the existing per-run `quality` result and its display; do not create a second verdict or persistence store. Existing numerical checks and exact run settings remain their owners.

## What you will see

In Design → CFD → component → Results, apro un run e vedo accanto ai valori che cosa comprende il calcolo.

Nello stesso risultato vedo geometrie o corpi esclusi, fisica non modellata, dati mancanti e limiti di validità violati, oppure una dichiarazione esplicita che la copertura non è verificabile.

Nel confronto dei run distinguo la convergenza numerica dalla copertura fisica; un valore con un effetto escluso è etichettato con il suo ambito.

## Code facts checked at `5affd595`

- `backend/app/modules/bluecad/cfd_pipe/run_quality.py::run_quality` derives `quality` on read from run state, mesh, residual, measurement and saved contract; mesh independence is currently `not_evaluated`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run` and `backend/app/modules/bluecad/cfd_pipe/case_runs.py::list_runs` expose that quality to single-run and list readers; `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run_contract` reads the run's saved contract.
- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` refuses geometry other than one smooth straight tube bore; `backend/app/modules/bluecad/cfd_pipe/contract.py::PipeStudyContract._consistent` enforces regime, turbulence, inlet and developed-section constraints.
- `frontend/src/pages/DesignProject.tsx::DesignProject` reaches a selected component's CFD Results; `frontend/src/components/design/DesignComponentTree.tsx::DesignComponentTree` provides its Results node.
- `frontend/src/pages/CfdResultsCompare.tsx::CfdResultBlocks` displays compared CFD results; `frontend/src/pages/cfdResultsCompare.ts::runBadge` currently summarizes the quality label as finished/converged.
- `backend/app/modules/process_stack/results_view.py::run_outcome` reports solver outcome, while `backend/app/modules/process_stack/results_view.py::missing` represents absent values and `backend/app/modules/process_stack/results_view.py::build` assembles the run view.
- `backend/app/modules/process_stack/_common.py::required_inputs` refuses missing or extra correlation inputs; `backend/app/modules/process_stack/correlations.py::_convection` refuses inputs outside a method's range.
- `backend/app/modules/project_knowledge/sim_results.py::_evaluate_value_checks` checks source, units, plausible output range, duplicates and contradictions during ingestion; these checks do not prove physical model coverage.
- `backend/app/modules/photobioreactor/pbr_evaluator.py::_validity` marks a successful biological model structurally `unqualified`; `backend/app/modules/photobioreactor/pbr_evaluator.py::_inputs` refuses missing inputs and unsourced coefficients.

## Scope

In scope:

- CFD run result coverage derived from the exact saved contract and trustworthy run evidence, including modelled fluid domain/body, studied flow regime and physics, and explicit excluded or unassessed effects. Declare each category even when its value is `none` or `unknown`; `none` requires affirmative evidence, not an absent field.
- Record missing required input or validity-range violations as invalid/refused or an explicitly labelled bound when a mathematically justified bound is available. The first slice need not create bound calculations. Never substitute a physical zero or “no effect” for an absent parameter.
- For an older run or unreadable contract, show `coverage unknown` with the reason, preserve any measured values as historical evidence with that label, and withhold a fully usable physical verdict. A current component or template must not be used to reconstruct an older run's scope.
- In Design → CFD → selected component → Results, show the manifest beside each compared run's values and in its run detail. The status/tooltip and value labels must distinguish numerical convergence from physical coverage. Staleness relative to current design stays separate.

Out of scope (binding non-goals):

- Adding a new solver, CFD physics, geometry support, parameter defaults, persistence table or global result service.
- Claiming all engineering result families are covered by this first slice. Follow-on slices must attach the same disclosure invariant to Process results, correlation cards, knowledge result promotion and biological-model results through their existing owners.
- Treating plausible output range, a green residual, or a mesh check as proof of physical coverage; inventing a bound without a derivation.

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/run_quality.py`
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py` (only if exact run evidence needs to be passed into the existing quality derivation)
- `frontend/src/api/designProject.ts`
- `frontend/src/pages/CfdResultsCompare.tsx`
- `frontend/src/pages/CfdRunsPanel.tsx`
- `frontend/src/pages/cfdResultsCompare.ts`
- `backend/tests/test_cfd_run_quality.py`
- Relevant existing frontend `.mjs` tests and `frontend/package.json` only if a new test file is needed
- One public validation case and its offline test fixture, at the existing case/test location chosen during implementation

## Design constraints

- `quality` remains the single deterministic per-run verdict. Coverage is a named part of it, with explicit covered, skipped, missing and out-of-range entries, evidence/source and `known`/`unknown` state. The server computes it from saved run inputs and deterministic checks; model text may propose wording but cannot overwrite it.
- Do not infer that geometry, bodies or effects are absent merely because the smooth-tube contract omits them. State the narrow contract explicitly; mark wider source-geometry coverage unknown where the run record cannot prove it. A known ignored effect must name the affected outputs and stay adjacent to those numbers in all result views.
- A failed, refused or unknown coverage check cannot turn `quality` into `usable` or `usable_with_warnings` solely because residuals converged. The UI must retain the numerical result and the coverage verdict separately.
- Use the exact run contract, digest and run-time geometry identity. If the run record lacks evidence needed for a claim, use `unknown`; do not fill it from current geometry, a template, AI output or a numeric default. Avoid schema migration unless implementation finds an unavoidable persisted fact and the spec is revised first.
- For external-tool settings, preserve the existing editable native settings and show the exact settings, source, errors and logs after a run, with change-and-rerun access.

## Acceptance criteria

1. Every CFD run read has a deterministic coverage manifest within its existing `quality` result. It identifies the solved domain and modelled physics, and explicitly accounts for ignored geometry/bodies, skipped physics, missing required inputs and validity-range violations as known entries or `unknown` with a reason.
2. A successful smooth-tube run displays the narrow smooth-bore, steady incompressible flow scope. It cannot imply a whole component, other bodies, heat transfer or other unmodelled effects were solved. Unsupported geometry or inconsistent/missing required study inputs are refused before a result is represented as valid.
3. If an effect is declared skipped, every affected scalar, table value and plotted field visible in the CFD Results comparison or run detail carries an adjacent scope/limitation label; there is no plain number for that effect. Missing inputs never become an unlabelled zero effect.
4. A missing/unreadable saved contract or insufficient run-time evidence yields `coverage unknown`, a visible reason and no fully usable physical verdict, even when residual convergence passes. Numerical convergence and physical coverage remain separate visible statements.
5. From a clean browser profile at `/`, visible Design stage controls lead to a component's Results node and both the run detail and compared run coverage display. The browser walk covers the three Italian lines above and records evidence.
6. No model-created manifest or current design state can change the deterministic run manifest or quality verdict.

## Required tests

- Offline backend tests of covered smooth-tube scope, explicit exclusions, refused unsupported geometry, missing/inconsistent inputs, range violation, unreadable/legacy contract, and converged residuals with unknown physical coverage. Assert the existing quality verdict and manifest together.
- Offline frontend tests that the Results node, compared run and run detail show coverage next to values, retain numerical convergence separately, and never render an affected value without its limitation label.
- One **public, generic validation case** with declared geometry, study inputs, expected covered/skipped physics and a deliberately absent required parameter or out-of-range condition. Assert the deterministic refusal/invalid or justified-bound label and the visible result wording. The case must run offline with fake fixtures and contain no private project data.
- UI-changing implementation requires the `e2e/` browser walk and evidence directory before maintainer review, plus the relevant lint/build/gates from `AGENTS.md`.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; the exact-head CI and UI browser evidence required by `AGENTS.md` pass; a severe diff review is addressed; the coordinator updates the registry and reports remaining families. This document stays `draft` until coordinator review.
