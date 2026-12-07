# 453 — Declared culture fields carried through the dynamic Process engine

Status: in_review
Depends on: 452

## Goal

Adding a culture field to the dynamic Process engine needs a declaration, not an edit of `dynamic_engine.py`. A
test-only inert field declared outside the engine enters through boundary feeds, initial state, refill and
inoculate actions, mixes flow-weighted through the network, appears in the result series and closes its own
balance. Every dynamic run reports and asserts its aggregate balance, not only runs with action events.

## Why

Spec 452 named every state position, but the engine still treats the culture as exactly X, N and O2: network
mixing builds positional tuples, actions call `mix_in` with three fixed arguments, the aggregate balance has three
fixed rows, and validity and series loops pair names with fixed tuples. A later biological field (for example
inorganic carbon taken out of its separate optional block, or a further nutrient) would need edits in all of them.
The balance is computed on every run but raised only when action events ran, so a closure error in an
action-free run is reported but never stops the run.

## Code facts checked at `9e79ca48`

- `backend/app/modules/process_stack/dynamic_state_layout.py::CULTURE_FIELDS` is `("X", "N", "O2")`;
  `StateLayout` already accepts a `culture_fields` tuple and gives each declared field a unit position.
- `backend/app/modules/process_stack/dynamic_engine.py::_network_concentrations` builds per-unit tuples
  `[X, N, O2, quota_N, (T), (dic, alkalinity)]` and mixes algebraic units into an array of that fixed length.
- `backend/app/modules/process_stack/dynamic_engine.py::_apply_actions` calls an inner `mix_in` with fixed X, N,
  O2 arguments; `refill` reads `medium["N"]`, `medium["O2"]`; `inoculate` reads `culture["X"|"N"|"O2"]`;
  `deltas` and `_inventory_of` are four-element arrays (volume, X, total N, O2).
- `backend/app/modules/process_stack/dynamic_engine.py::run` computes `residual` over three rows (biomass, total
  nitrogen, oxygen) and raises `BALANCE_NOT_CLOSED` only when `action_run` is true; the manifest records
  `"asserted": action_run`.
- `backend/app/modules/process_stack/dynamic_engine.py::_valid_state` and `_result_series` loop over
  `CULTURE_FIELDS` but pair them with fixed tuples.
- Boundary feeds take a `spec.culture` composition (`CULTURE_FEED_REQUIRED`); the boundary-culture positions come
  from `StateLayout.boundary_culture`, which uses the module constant, not the instance's declared fields.

## Scope

In scope:

- One field declaration in `dynamic_state_layout.py`: an ordered tuple of field records, each with name, unit
  and a flag for whether it is coupled to the biology (X, N, O2) or passive. The current three remain the default
  and keep their names, positions and order. `StateLayout` takes its culture fields from the declaration it is
  given; `boundary_culture` and every other helper use the instance's fields.
- The engine reads the declaration once per run and iterates it in: initial state, boundary feed composition
  (a passive field absent from a feed or initial state is zero), network mixing (flow-weighted, as now), refill
  medium and inoculate culture (absent passive field is zero), draw/separate/harvest inventories, validity checks,
  result series channel names, and the aggregate balance (one row per field; X, total nitrogen with quota, O2
  keep their current generation terms; a passive field has zero generation).
- The biological right-hand side keeps its explicit X, N, O2 terms; a passive field has zero source in every unit.
- Assert the aggregate balance on every run with the existing tolerance rule; `manifest["balances"]["asserted"]`
  becomes true for every successful run.
- A test that registers an inert `tracer` field through the declaration (monkeypatch or a layout argument passed
  by the test, never an edit of `dynamic_engine.py`) and runs: a single tank fed with tracer, a four-unit network
  with a splitter, and a campaign with draw, refill and inoculate. The tracer appears in series and balances,
  reaches the analytic CSTR washin value within solver tolerance, mixes flow-weighted, and its balance closes.

Out of scope (binding non-goals):

- No production field beyond X, N, O2; no new scenario schema key, channel name for existing fields, model-card
  parameter or UI control. Existing scenario inputs for X, N, O2 keep their names.
- No change to rates, stoichiometry, solver tolerances, event semantics or the optional thermal and carbon blocks
  (they stay where 452 put them).
- Unifying the steady-side field lists (`mixed.py`, `tear_solver.py`, `culture.py`, `studio/unit_checks.py`) and the
  steady/dynamic constant-operation parity proof are the next slice.

## Files likely touched

- `backend/app/modules/process_stack/dynamic_state_layout.py`
- `backend/app/modules/process_stack/dynamic_engine.py`
- focused offline tests under `backend/tests/`

## Design constraints

- Preserve the 452 vector order for the default fields; existing outputs do not move.
- Extra entries in arrays (`deltas`, inventories, mixed concentrations) are sized from the declaration, never from
  a literal.
- If asserting the balance on every run makes an existing test or fixture fail, find and fix the cause or report
  it; do not widen the tolerance and do not exempt the run.
- No generic plug-in framework, registry service or storage migration.

## Acceptance criteria

1. With the default declaration, the existing dynamic, carbon-state, thermal-state, campaign-action, case-compare
   and layout focused suites pass with their existing assertions; output channel keys and manifest shape are
   unchanged except `balances.asserted` and the balance rows, which now hold for every run.
2. The inert tracer test passes with zero edits in `dynamic_engine.py` made by the test: series channel present,
   single-tank washin within solver tolerance of the analytic value, four-unit flow-weighted mixing, campaign
   actions carry it, and its aggregate residual is within the existing tolerance.
3. An action-free run whose balance is forced open (test-only perturbation, as the existing
   `_EVENT_BALANCE_TEST_PERTURBATION` does for actions) fails with `BALANCE_NOT_CLOSED`.
4. No literal field count or fixed X/N/O2 tuple remains in mixing, actions, validity, series or balance code;
   explicit X/N/O2 references remain only where their physics differs (rates, nitrogen quota, oxygen transfer).

## Required tests

- New focused offline tests for the declaration, tracer washin, mixing, campaign actions and the always-on
  balance assertion; no provider, paid service or live data root.
- Existing focused suites listed in acceptance 1.

## Definition of done

Focused tests and lint pass, exact-head CI is green, one severe diff review finds no material defect, and the
registry points to the implementation PR.
