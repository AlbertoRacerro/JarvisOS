# 452 — Named state layout for the dynamic Process engine

Status: merged
Depends on: 450

## Goal

The dynamic Process engine addresses its state by named fields through one layout object. Its current culture, thermal, carbon, integral and boundary states keep their existing behavior. This is the layout slice of a later extension in which the biological field list can grow without adding another set of numeric offsets throughout the engine.

## Why

The engine currently uses a seven-slot block per unit, four global slots, and optional carbon slots after those blocks. The seventh unit slot means temperature in one mode and a harvest integral in another. Numeric offsets occur in the right-hand side, mixing, events, controllers, series and balances. A named layout is needed before adding a culture field; changing equations and indexing at once would make regressions hard to diagnose.

## Code facts checked at `c83529a6`

- `backend/app/modules/process_stack/dynamic_engine.py::_slot` multiplies the unit index by `STATE_STRIDE`, currently seven.
- `backend/app/modules/process_stack/dynamic_engine.py::_dic_slot` and `backend/app/modules/process_stack/dynamic_engine.py::_alk_slot` address optional carbon states after the global slots.
- `backend/app/modules/process_stack/dynamic_engine.py::run` creates the initial vector and writes the biological right-hand side with fixed offsets.
- `backend/app/modules/process_stack/dynamic_engine.py::_network_concentrations` mixes fixed X, N and O2 values plus quota-bound nitrogen, optional temperature and carbon values.
- `backend/app/modules/process_stack/dynamic_engine.py::_apply_actions` updates tank concentrations and inventories for draw, separate, refill, dose and inoculate actions.
- `backend/app/modules/process_stack/dynamic_engine.py::_result_series` maps state positions to named output channels.
- `backend/app/modules/process_stack/dynamic_engine.py::_valid_state` checks the current state domains.
- `backend/app/modules/process_stack/dynamic_models.py::Scenario` owns the current scenario mode and initial-state inputs.
- `backend/app/modules/process_stack/pbr_unit.py::growth_stoichiometric_rates` supplies the shared X, N and O2 generation coefficients.

## Scope

In scope:

- Define one immutable layout built from the participating unit count and scenario modes. It names each current unit concentration, per-unit integral, optional thermal/carbon state, and global boundary/harvest integral, and returns their vector positions and total length.
- Replace numeric state positions and fixed slices in `dynamic_engine.py` with the layout in initialization, network transport, right-hand side, events/actions, observers/controllers, state checks, result series and balance calculations. The layout may preserve the legacy ordering to minimize numerical drift.
- Derive the culture concentration names from one ordered field declaration, initially X, N and O2. A test-only inert declaration may be added to the layout and must receive a distinct position without editing the layout implementation.

Out of scope (binding non-goals):

- No new production culture field, equation, model-card parameter, scenario schema key, channel name, or UI control.
- No change to rates, stoichiometry, flows, event semantics, solver tolerances or result formulas.
- No full tracer propagation through network mixing or events in this slice; that and the steady/dynamic constant-operation parity proof belong to the following right-hand-side slice.

## Files likely touched

- `backend/app/modules/process_stack/dynamic_engine.py`
- a small state-layout module under `backend/app/modules/process_stack/` or `backend/app/modules/bio_models/`
- its owner `module.toml` if a new module directory is created
- focused offline tests under `backend/tests/`

## Design constraints

- One layout instance is used consistently for a run; never recompute positions from mutable runtime data.
- Every state has one name and position, and no two names share a position within a mode. Existing serialized scenario and result shapes remain compatible.
- Preserve the current placement and numerical order where practical. Any intentional difference in computed outputs needs a causal explanation and a test, not a widened tolerance.
- Do not add a generic state framework or storage migration.

## Acceptance criteria

1. Layout tests cover one and four units across thermal prescribed/state and carbon off/state modes, including the test-only inert field, unique indices, expected vector length and the current legacy field positions.
2. No state indexing in `dynamic_engine.py` depends on `STATE_STRIDE`, `_slot`, `_dic_slot`, `_alk_slot`, hard-coded culture-state slices or a literal offset for a physical field. Numeric offsets used for non-state tuples are allowed.
3. Existing focused dynamic tests for network mixing, controller observations, action events, thermal and carbon modes pass with their existing assertions. The public output channel keys and manifest shape do not change.
4. A one-unit and four-unit offline dynamic proof compares the same scenario before and after the refactor: state and aggregate series agree within the existing solver tolerance, and reported balance residuals do not worsen.

## Required tests

- Focused layout tests and dynamic regression tests using offline fixtures; no provider, paid service or live data root.
- The existing dynamic, carbon-state, thermal-state and campaign-action focused suites.

## Definition of done

Focused tests and lint pass, exact-head CI is green, one severe diff review finds no material defect, and the registry points to the implementation PR.
