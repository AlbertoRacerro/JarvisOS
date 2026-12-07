# 447 — Metamorphic and balance tests for the reduced process models

Status: ready
Depends on: none

## Goal

A test batch that checks the coherence of the existing steady loop-reactor calculation without changing it:
unit substitution, scaling, limit cases, hydraulic power, determinism, and agreement between the
friction entry points. Each check that fails today stays in the suite as `xfail(strict=True)` naming the
follow-up it waits for, so the suite records what is true now and turns red when a fix lands without
removing the marker.

## Why

Design decisions are only as trustworthy as the reduced models behind the variant comparisons. Today no test
asks whether the same physics gives the same answer through different entry points or under a change of unit
or scale. This slice finds out, before any refactor of units or friction code, and gives those refactors a
safety net. Test-only: no number in the product changes.

## Code facts checked at `8d031e3a`

- `backend/app/modules/process_stack/pbr_adapter.py::PbrUnitT1Evaluator` is the headless steady unit; its
  inputs and declared units are `_UNIT_INPUTS` (pump efficiency declared in `percent`, photoperiod in `s`,
  temperatures in `K`), outputs `_OUTPUTS` include `pressure_drop` (Pa) and `pumping_power` (W). It needs a
  card pin (`card_id`, `card_revision`, `card_digest`).
- `backend/app/modules/process_stack/pbr_unit.py::hydraulics` computes ΔP through
  `PipePressureDropEvaluator` and pumping power as `ΔP·u·A·n / (pump_efficiency/100)`.
- `backend/app/modules/process_stack/correlations.py::darcy_pipe_pressure_drop` is the Darcy-Weisbach function
  (Clamond/Colebrook turbulent, 64/Re laminar, refuses transitional regime);
  `backend/app/modules/process_stack/correlations.py::PipePressureDropEvaluator` wraps it.
- `backend/app/modules/engineering/process_basics.py::section_hydraulics` calls `darcy_pipe_pressure_drop`.
- `backend/app/modules/photobioreactor/pbr_evaluator.py::_hydraulics` computes loop hydraulics through its own
  sub-requests to the same evaluators.
- `backend/app/modules/process_stack/dynamic_engine.py::_flow_hydraulics` calls `pbr_unit.hydraulics`.
- `backend/app/modules/bluecad/cfd_pipe/references.py::darcy_blasius` and
  `backend/app/modules/bluecad/cfd_pipe/references.py::darcy_colebrook_smooth` are independent reference
  friction factors used for CFD comparison.
- `backend/app/modules/photobioreactor/pbr_evaluator.py::PbrDayNightEvaluator` is the day/night evaluator
  (`photobioreactor.day_night`).
- Existing fixtures and helpers to reuse for a valid unit request and pinned card live in
  `backend/tests/test_pbr_unit_170.py` and `backend/tests/test_pbr_unit_170_science.py`.

## Scope

In scope: one new test file, `backend/tests/test_physics_metamorphic_447.py`, with the checks below. One
reference case for all checks unless a check says otherwise: an existing turbulent fixture from the 170 tests
(reuse its inputs and card; if none is turbulent, raise only `liquid_velocity` until Re ≥ 4000 and say so in a
comment). Scale factor k = 2.

Out of scope (binding non-goals):
- Any production code change, including fixing what a check finds.
- Changing `backend/requirements.txt` or pinning versions.
- Weakening a check to make it pass. A failing check becomes `pytest.mark.xfail(strict=True, reason="447: <what
  differs>; fix pending")` with the measured spread printed in the reason or a captured message.
- The dynamic engine's biology and multi-day scenarios (balance closure is spec 409's territory); this slice
  touches the dynamic engine only through its hydraulics function.

## Files likely touched

- `backend/tests/test_physics_metamorphic_447.py` (new)
- `docs/specs/STATUS.md` (row)

## Design constraints

- Offline, deterministic, fast: the whole file under 60 s on CI; mark nothing slow-skipped.
- Expected values come from physics stated in the test (scaling laws, `P_el = ΔP·Q/η`), never from a run of
  the code under test copied into the file.
- Tolerances: unit substitution and determinism 1e-12 relative; entry-point agreement 1e-9 relative with the
  same correlation; Blasius scaling ±1 %; reference-correlation comparison (Blasius vs Colebrook-smooth vs
  Clamond with zero roughness) is reported as a spread, asserted only within 3 % in the Blasius range.
- No new dependency; `pint` use only if it is already imported by the code under test.

## Acceptance criteria

1. **MET-01 units.** For every input of `PbrUnitT1Evaluator` whose declared unit has another unit of the same
   dimension (m↔mm, K↔degC where accepted, s↔h, kg/m3↔g/L, percent↔1 for pump efficiency, kg/s↔g/s), the
   request expressed in the second unit either gives SI outputs equal within 1e-12 relative, or is refused
   with a typed `EvaluationRefusal`/failed status. A silently different number fails the test.
2. **MET-02 tube count.** Multiplying `tube_count` by k at the same per-tube velocity scales
   `circulation_flow_m3_h` and `pumping_power` by k and leaves `pressure_drop` and `biomass_mean` unchanged
   (1e-9 relative; mass flow scaled by k too so dilution is unchanged).
3. **MET-03 length.** Multiplying `tube_length` by k scales friction `pressure_drop` by k (1e-9).
4. **MET-04 dark.** With `peak_par` = 0 the unit reports no positive productivity (or a typed refusal);
   never positive growth.
5. **MET-05 no biomass.** With `biomass_in` = 0 and the card's zero-biomass initial state, `biomass_mean` is 0.
6. **MET-08 washout.** With dilution above the card's maximum specific growth rate the unit reports the
   washout branch (biomass ≈ inlet biomass), not an error. Reuse the 170 washout fixture if it already
   covers this through the evaluator; otherwise add it at evaluator level.
7. **MET-11 friction entry points.** Same density, viscosity, velocity, diameter, length, zero roughness through
   `darcy_pipe_pressure_drop`, `PipePressureDropEvaluator`, `section_hydraulics`, `pbr_unit.hydraulics`
   (multiplier 1, one tube), `pbr_evaluator._hydraulics` and `dynamic_engine._flow_hydraulics`: ΔP agrees
   within 1e-9 relative. Water properties may differ between paths (CoolProp at mean temperature vs given):
   feed identical properties where the path accepts them; where a path computes its own properties, compare
   after normalising by `ρ` and `μ` and state that in the test. The test prints the spread.
8. **MET-12 Blasius scaling.** +10 % velocity in the Blasius range raises ΔP by 1.1^1.75 and hydraulic power
   by 1.1^2.75 within 1 %, for the `darcy_pipe_pressure_drop` path.
9. **BAL-11 pump power.** For the steady unit and `pbr_unit.hydraulics`, `pumping_power ≥ pressure_drop ·
   Q_circulation`, and equals `pressure_drop · Q / η` with η the efficiency as a fraction (1e-9).
10. **MET-15 determinism.** Two identical `PbrUnitT1Evaluator` requests give equal outputs (exact float
    equality on every output).
11. The PR description lists every check as pass or `xfail` with its measured spread. Failures are findings
    for follow-up specs, not defects of this slice.

## Required tests

The file above; nothing else. `ruff check` clean; `pytest -q backend/tests/test_physics_metamorphic_447.py`
green (passes plus strict xfails).

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, STATUS row moved to `merged` by the reconciliation.
