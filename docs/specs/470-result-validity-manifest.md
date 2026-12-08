# 470 — Result validity manifest, CFD first slice

Status: ready
Depends on: none

## Goal

This CFD first slice makes each Design CFD result state the narrow study domain and physics established by its saved run contract, the effects that solver did not model, and any evidence it cannot verify. It adds that deterministic coverage statement to the existing per-run quality result. Numerical convergence remains a separate fact. A run whose saved contract cannot be checked is never presented as a fully usable physical result. Follow-on slices must extend the same disclosure rule across Process, biological models, correlations, and promoted knowledge results.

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

- CFD run result coverage derived from the exact saved contract and trustworthy run evidence, including modelled fluid domain/body, studied flow regime and physics, and explicit unmodelled or unassessed effects. Declare each category even when its value is `none` or `unknown`; `none` requires affirmative evidence, not an absent field. The saved contract and digest establish the declared single-bore study domain and its identity, not an independently proven inventory of bodies elsewhere in a larger component.
- Record missing required input or validity-range violations as invalid/refused or an explicitly labelled bound when a mathematically justified bound is available. The first slice need not create bound calculations. Never substitute a physical zero or “no effect” for an absent parameter.
- For an older run with unreadable or digest-inconsistent saved contract, show `coverage unknown` with the reason, preserve any measured values as historical evidence with that label, and withhold a fully usable physical verdict. A readable, internally consistent historical contract supports its own narrow study scope. Current component geometry and template state are compared separately for staleness and must never reconstruct an older run's scope.
- In Design → CFD → selected component → Results, show a persistent scope label on each result block, field view and interactive probe readout, plus the full manifest in run detail. The status/tooltip and value labels must distinguish numerical convergence from physical coverage; each sampled field value need not repeat the full text. Staleness relative to current design stays separate.

Out of scope (binding non-goals):

- Adding a new solver, CFD physics, geometry support, parameter defaults, persistence table or global result service.
- Claiming all engineering result families are covered by this first slice. Follow-on acceptance work must attach the same disclosure invariant to Process results, correlation cards, biological-model results and knowledge result promotion through their existing owners. This spec does not certify those surfaces.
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
- The admitted study solves one straight smooth tube bore; geometry outside that domain is unsupported and refused at template admission, not silently dropped. The saved contract and digest do not prove the absence of other geometry elsewhere. State the narrow contract explicitly; mark wider component coverage unknown where the run record cannot prove it. Keep current-design staleness separate from physical coverage. A known ignored effect must name the affected outputs and stay adjacent to those numbers in all result views.
- A failed, refused or unknown coverage check cannot turn `quality` into `usable` or `usable_with_warnings` solely because residuals converged. The UI must retain the numerical result and the coverage verdict separately.
- Use the exact saved run contract and its stored digest. Verify their internal consistency before asserting the declared study scope. The digest identifies the source GeometrySpec but does not preserve its full body inventory. If the run record lacks evidence needed for a claim, use `unknown`; do not fill it from current geometry, a template, AI output or a numeric default. Avoid schema migration unless implementation finds an unavoidable persisted fact and the spec is revised first.
- For external-tool settings, preserve the existing editable native settings and show the exact settings, source, errors and logs after a run, with change-and-rerun access.

## Acceptance criteria

1. Every CFD run read has a deterministic coverage manifest within its existing `quality` result. It identifies the declared narrow solved domain and modelled physics, explicitly lists unmodelled physics and applicability limits, and marks wider component coverage, missing required inputs and validity-range evidence as known or `unknown` with a reason. It never asserts that an admitted study silently ignored an extra body.
2. A successful smooth-tube run displays the narrow smooth-bore, steady incompressible flow scope. It cannot imply a whole component, other bodies, heat transfer or other unmodelled effects were solved. Extra GeometrySpec bodies are refused at template admission. A saved template that no longer matches current geometry is marked stale; the run still reports its saved contract scope. Inconsistent or missing required study inputs are refused before a result is represented as valid.
3. If an effect is declared unmodelled, every affected scalar or table block and each plotted field view, including its probe readout, carries a persistent scope/limitation label; there is no unqualified result block for that effect. Missing inputs never become an unlabelled zero effect.
4. A missing, unreadable or digest-inconsistent saved contract yields `coverage unknown`, a visible reason and no fully usable physical verdict, even when residual convergence passes. A readable, internally consistent contract yields a known narrow scope, not a claim about the whole component. Numerical convergence and physical coverage remain separate visible statements.
5. From a clean browser profile at `/`, visible Design stage controls lead to a component's Results node and both the run detail and compared run coverage display. The browser walk covers the three Italian lines above and records evidence.
6. No model-created manifest or current design state can change the deterministic run manifest or quality verdict.

## Required tests

- Offline backend tests of covered smooth-tube scope, explicit exclusions, refused unsupported geometry, missing/inconsistent inputs, range violation, unreadable/legacy contract, and converged residuals with unknown physical coverage. Assert the existing quality verdict and manifest together.
- Offline frontend tests that the Results node, compared run and run detail show coverage next to values, retain numerical convergence separately, and never render an affected value without its limitation label.
- Use the public Hagen–Poiseuille smooth-pipe case below as an independent analytical verification of the known narrow laminar-flow scope. Separately, a synthetic missing-input or unreadable-contract fixture verifies refusal/unknown wording. Do not call either a physical validation of unmodelled effects. Keep tests offline with no private project data.
- UI-changing implementation requires the `e2e/` browser walk and evidence directory before maintainer review, plus the relevant lint/build/gates from `AGENTS.md`.

## Public verification reference

The [OpenFOAM Wiki Hagen–Poiseuille tutorial](https://wiki.openfoam.com/Hagen_Poiseuille_by_Joel_Guerrero) publishes a straight circular-pipe laminar case and the analytical comparison. Use its declared single-phase, steady, incompressible, smooth-bore scope as the independent reference for the manifest and verify the pressure/velocity result against the unchanged analytic relation at a compatible operating point. This is solver verification, not experimental validation. Cite the case, its inputs, expected relation, and any adaptation in the test fixture before execution. A separately altered missing-input fixture is a negative contract test, not a published result.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; the exact-head CI and UI browser evidence required by `AGENTS.md` pass; a severe diff review is addressed; the coordinator updates the registry and reports remaining families. Coordinator review accepted this contract; implementation waits for the direction check.
