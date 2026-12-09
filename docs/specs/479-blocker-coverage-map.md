# 479 — Blocker coverage in the project design map

Status: planned
Depends on: 474, 470, 473

## Goal

A view of the project design map (Spec 474), for any project and any test article (prototype, pilot, plant,
component), that shows the fundamental blockers of the project and how well the work done so far covers them, so the
engineer and the assistant can plan which simulation to run next instead of a bench test, and which fundamental
blockers one physical test must still settle. It replaces the planning need of cancelled Spec 476.

## Why

The maintainer wants to simulate as much as possible before building, so that one ambitious test article checks the
fundamental blockers and whether the KPI estimates hold, instead of many small benches. Reading test results stays in
the chat; the code supports planning.

## Scope to be specified

- **Blockers**: open questions or constraints that could stop the project; added by the engineer or the assistant.
- **Coverage**: per blocker, the simulations and calculations that cover it (CFD, dynamic Process, FEM, quick bounds),
  linked to their results, each with its reliability from the result-validity manifest (Spec 470) and its published
  validation case (Plan 477).
- **Residual doubt**: what stays uncertain and why (missing datum, model outside validity, validation not matched,
  physics not modelled). Missing data shows "missing", never "ok".
- **KPI estimates**: productivity first, then resistance or durability, then cost; current estimate, range and what it
  depends on.
- **Proposed measurements**: per uncertain blocker, the sensor, measurement point and duration, editable or removable;
  reuses the existing discriminating-measurement ranking where it applies.
- **Assistant read and propose** in the same view ("which blocker is least covered", "what to simulate next").

## Removes or replaces

Replaces Spec 476 (cancelled). Adds no parallel record of facts already owned by Specs 470, 472, 473 or 474.

## Next planning gate

Write the contract after Spec 474's map records exist in code: verify its owner and the result-validity and
constraint records it links to, then adversarial review before `ready`.
