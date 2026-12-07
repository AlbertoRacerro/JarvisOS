# 449 — Pump efficiency is a fraction inside the steady loop-reactor model

Status: in_review
Depends on: 447, 448

## Goal

Inside the steady loop-reactor unit, pump efficiency is a fraction in (0, 1], like every other model in the
repository. Percent stays what the engineer types and what stored drafts hold; the conversion happens once, where
draft parameters enter the model.

## Why

The steady unit divides by `pump_efficiency / 100.0` in two places, while the dynamic day/night evaluator, the
cross-flow card and `process_basics.section_hydraulics` take a fraction. Any code that hands model parameters from
one to another must remember which convention it is in. Moving the conversion to the boundary removes the trap
without touching stored drafts: the draft slot keeps percent, so no data migration is needed.

## Code facts checked at `2cbc34cf`

- `backend/app/modules/process_stack/draft_models.py` declares `pump_efficiency` with kind `percent`; the
  `percent` kind's stored (`si`) unit is `percent`, so stored drafts hold e.g. `60.0`.
- `backend/app/modules/process_stack/pbr_unit.py::_parameters` reads each `params[key]["si"]`, validates
  `0 < pump_efficiency <= 100` and returns the raw values. Every model path takes its parameters from it:
  `evaluate_pbr`, `dynamic_engine` (lines ~906, ~930, and `hydraulics(params)` at ~574), `pbr_validation`,
  `workspaces/version_similarity`.
- `pbr_unit.hydraulics` and `pbr_unit._cfd_hydraulics` compute power as
  `... / (params["pump_efficiency"] / 100.0)`.
- `pbr_unit._cache_key` hashes `params`; the cache is the per-run `context.cache` dict, not persisted.
- `pbr_adapter.PbrUnitT1Evaluator` declares input `pump_efficiency` as `percent` and builds a draft-shaped unit
  (`{"si": value}`) that goes through `_parameters`; `magnitude()` already converts a request given in `1` to
  percent.
- Tests that call `hydraulics(...)` directly with a percent value: `test_similarity_regime.py`,
  `test_216_process_hydraulics_pin.py`, `test_physics_metamorphic_447.py`, `test_culture_loop_184_acceptance.py`
  (the last passes `pbr["params"]` straight in). `test_170_plumbing_validation.py` passes `_parameters(unit)`.
- `pbr_unit.py` also converts hours and seconds with literal `3600.0` (photoperiod to hours for the growth
  model, generation rates per hour to per second).

## Scope

In scope:
- `_parameters` keeps validating the draft value in (0, 100] percent (same error code and field name), then
  returns `pump_efficiency` as a fraction, converted through `process_kernel/units.normalize_magnitude`
  (`percent` → `1`), not a literal division.
- `hydraulics` and `_cfd_hydraulics` divide by the fraction.
- Add `SECONDS_PER_HOUR` to `process_kernel/units.py` and use it for the `3600.0` literals in `pbr_unit.py`.
- Update the tests above that hand percent directly to `hydraulics` so they pass a fraction (or go through
  `_parameters`); expected numbers do not change.
- A grep test: no literal `/ 100.0`, `* 3600`, `/ 3600` or `273.15` in `pbr_unit.py`.

Out of scope (binding non-goals):
- Stored drafts, `draft_models.py` kinds and the UI: percent stays the draft and display unit. No migration.
- The `PbrUnitT1Evaluator` input contract (stays `percent`; it is the draft boundary).
- Any numerical result: pumping power, pressure drop and every golden value stay identical.
- `standard_sizes.py` (its own `percent` contract), the day/night evaluator's hour time base (rewritten by the
  dynamic-engine card), new unit-registry dimensions and a °C ↔ K helper: later slices of the same card.

## Files likely touched

- `backend/app/modules/process_stack/pbr_unit.py`
- `backend/app/modules/process_kernel/units.py`
- the tests listed above, and one new focused test file `backend/tests/test_pump_efficiency_fraction_449.py`

## Design constraints

- One conversion point (`_parameters`); no other code in the unit, engine, validation or similarity path knows
  percent exists.
- No change to what the user sees, stores or receives.

## Acceptance criteria

1. A stored draft unit with `pump_efficiency` `{"si": 60.0}` gives the same `pumping_power` as before the change
   (fixture-draft test with the value computed by hand from ΔP·Q/0.60).
2. `_parameters` returns `pump_efficiency == 0.6` for that draft; `0` and `120` percent still raise
   `PBR_PARAMETER_INVALID` with field `pump_efficiency`.
3. `PbrUnitT1Evaluator` gives the same `pumping_power` for `0.35` in unit `1` and `35` in `percent`.
4. The grep test passes.
5. `test_physics_metamorphic_447.py`, `test_pbr_unit_170*.py`, `test_pbr_circulation_184.py`,
   `test_culture_loop_184_acceptance.py`, `test_216_process_hydraulics_pin.py`, `test_similarity_regime.py`,
   `test_170_plumbing_validation.py`, and the dynamic-engine tests pass with unchanged expected values.
