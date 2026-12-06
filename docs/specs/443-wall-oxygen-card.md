# 443 — WALL-OXYGEN-CARD-1: bench card for gas-permeable wall oxygen transfer and lumped steady-state balance

Status: ready
Depends on: 315, 329

## Goal

The engineering bench offers a card "Rimozione di ossigeno attraverso parete permeabile" backed by a deterministic
evaluator `bioprocess.wall_oxygen_transfer`. For a closed reactor with a gas-permeable wall characterized by an overall
liquid-to-gas mass transfer coefficient `K_L`, permeable wall area `A_wall`, liquid working volume `V`, a reference
non-permeable control volumetric mass transfer coefficient `kLa_ctrl`, volumetric dissolved oxygen production rate
`R_O2`, air-equilibrium saturation concentration `C*`, and maximum allowable saturation fraction `f_max`, it computes the
specific interfacial area `a`, wall volumetric mass transfer coefficient `wall_kla` (`1/s` and `wall_kla_per_min` in
`1/min`), transfer-coefficient ratio `kla_ratio`, permeable and control steady-state dissolved oxygen concentrations
and saturation fractions (`steady_state_oxygen_concentration`, `steady_state_saturation_fraction`,
`control_steady_state_concentration`, `control_steady_state_saturation_fraction`), steady-state dissolved oxygen ratio
`steady_state_oxygen_ratio`, excess oxygen ratio `excess_oxygen_ratio`, maximum allowable oxygen production rate
`max_allowable_oxygen_production`, and required specific interfacial area `required_specific_area`. A permeable-wall
oxygen removal literature case can then be walked end to end through the existing case walk (`e2e/case_walk.mjs`).

## Why

Directives `L20261204085758-a3f4` and `L20261204090248-a369` (walk the remaining literature readiness cases; when a
case needs physics Jarvis does not have, pause the walk, spec and implement the missing capability with 2–5 benchmark
cases per `L20261204084828-204b` B7, then redo the walk). The existing bench card `bioprocess.tube_oxygen_buildup`
models a plug-flow tube with zero wall gas exchange (`kLa = 0`), while `backend/app/modules/photobioreactor/axial_oxygen.py`
already implements the steady-state wall-transfer asymptote `C_ss = C* + R_O2 / kLa_wall` internally (`_drive`). Exposing
a public `steady_state_concentration` helper in `axial_oxygen.py` and wrapping it in a screening bench card reuses
existing Jarvis physics and plugs into the bench card, readiness board, verdict, and browser walk pipeline without new
dependencies or schema changes.

## Code facts checked at `24652b98`

- `backend/app/modules/photobioreactor/axial_oxygen.py::_drive` computes the steady-state dissolved oxygen asymptote
  `c_sat + r_o2 / k_la_wall` for a wall-transfer balance `d[O2]/dt = R_O2 - kLa_wall * ([O2] - C*)`.
- `backend/app/modules/process_stack/oxygen_tube.py::TubeOxygenBuildupEvaluator` is the reference pattern for a
  bioprocess oxygen screening bench card using `evaluate_card`, `required_inputs`, `quantities`, `ValidityPoint`, and
  `EvaluationRefusal` from `backend/app/modules/process_stack/_common.py`.
- `backend/app/modules/process_stack/crossflow_uf.py::CrossflowUltrafiltrationEvaluator` is the latest screening bench
  card pattern added by Spec 442.
- `backend/app/modules/engineering/bench_cards.py::CARDS` lists `BenchCard` entries (Italian title, formula, validity,
  source, typed `CardNumericField` inputs).
- `backend/app/modules/engineering/operator_service.py::evaluator_registry` registers evaluators by id.
- `frontend/src/components/BenchRunsPanel.tsx::EVALUATOR_NAMES` maps evaluator IDs to Italian display names;
  `frontend/tests/299-bench-runs-view.test.mjs` asserts those display names.
- Existing tests that enumerate registered evaluators/cards: `backend/tests/test_283_bench_agent_tools.py`,
  `backend/tests/test_correlation_cards_315.py`, `backend/tests/test_engineering_bench.py`.
- Benchmark standard format (`bench-standard-v1`): `scripts/benchmarks/agent_eval/crossflow_uf_cases_v1.json` and
  `backend/tests/test_crossflow_uf_card_442.py`.

## Scope

In scope:
- Add public helper `steady_state_concentration(*, r_o2_mol_m3_s: float, k_la_wall_s: float, c_sat_mol_m3: float) -> float`
  in `backend/app/modules/photobioreactor/axial_oxygen.py` (validating all three inputs strictly positive and returning
  `_drive(r_o2_mol_m3_s, k_la_wall_s, c_sat_mol_m3)`).
- New module `backend/app/modules/process_stack/wall_oxygen.py` with `WallOxygenTransferEvaluator`
  (`evaluator_id = "bioprocess.wall_oxygen_transfer"`, `backend_kind = "specialist"`,
  `backend_name = "wall_oxygen"`, `fidelity = "screening"`, `required_checks = ("VALIDITY_RANGE", "FINITE_OUTPUTS")`).
- Required numeric inputs (all editable in the bench card form):
  - `wall_mass_transfer_coeff` (`m/s`, `> 0`, default `0.000025`): overall liquid-to-gas wall mass transfer coefficient `K_L`
  - `wall_area` (`m**2`, `> 0`, default `0.27`): active gas-permeable wall area `A_wall`
  - `reactor_volume` (`m**3`, `> 0`, default `0.0054`): liquid working volume `V`
  - `control_kla` (`1/s`, `> 0`, default `0.000055`): reference/control volumetric mass transfer coefficient `kLa_ctrl`
  - `oxygen_production_rate` (`mol/(m**3*s)`, `> 0`, default `0.0007125`): volumetric oxygen production rate `R_O2`
  - `saturation_concentration` (`mol/m**3`, `> 0`, default `0.258`): dissolved oxygen saturation concentration `C*`
  - `max_saturation_fraction` (`1`, `> 1`, default `2.0`): maximum allowable steady-state DO saturation fraction `f_max`
- Deterministic equations (reusing `axial_oxygen.steady_state_concentration`):
  - `specific_interfacial_area = A_wall / V` (`1/m`)
  - `wall_kla = K_L * specific_interfacial_area` (`1/s`)
  - `wall_kla_per_min = wall_kla * 60.0` (`1/min`)
  - `kla_ratio = wall_kla / control_kla` (`1`)
  - `steady_state_oxygen_concentration = steady_state_concentration(r_o2, wall_kla, C*)` (`mol/m**3`)
  - `steady_state_saturation_fraction = steady_state_oxygen_concentration / C*` (`1`)
  - `control_steady_state_concentration = steady_state_concentration(r_o2, control_kla, C*)` (`mol/m**3`)
  - `control_steady_state_saturation_fraction = control_steady_state_concentration / C*` (`1`)
  - `steady_state_oxygen_ratio = steady_state_oxygen_concentration / control_steady_state_concentration` (`1`)
  - `excess_oxygen_ratio = control_kla / wall_kla` (`1`)
  - `max_allowable_oxygen_production = wall_kla * (f_max - 1.0) * C*` (`mol/(m**3*s)`)
  - `required_specific_area = r_o2 / (K_L * (f_max - 1.0) * C*)` (`1/m`)
- Refusals: non-positive values for strictly positive inputs, or `max_saturation_fraction <= 1.0`.
- Validity point: `ValidityPoint(steady_state_saturation_fraction, max_saturation_fraction, "1", ASSUMPTIONS_HINT)`
  (exceeding `max_saturation_fraction` is a design outcome reported by the validity point, not a refusal, matching
  `oxygen_tube.py`).
- Registration in `operator_service.py::evaluator_registry`, card in `bench_cards.py::CARDS` titled
  `"Rimozione di ossigeno attraverso parete permeabile"`, and Italian label in
  `frontend/src/components/BenchRunsPanel.tsx::EVALUATOR_NAMES`.
- 3 generic cloud-safe `bench-standard-v1` benchmark cases in
  `scripts/benchmarks/agent_eval/wall_oxygen_cases_v1.json` (L2 lumped steady-state O2 balance and kLa ratio, L3
  required specific area / wall area sizing to keep steady-state DO below a target, L4 missing saturation concentration
  / stated-assumption trap) plus offline verification test.

Out of scope (binding non-goals):
- Transient dissolved oxygen dynamics, optical back-wall reflectance modeling, membrane biofouling kinetics, or
  coupled algal growth kinetics.
- New Python or frontend dependencies or database migrations.

## Files likely touched

- `backend/app/modules/photobioreactor/axial_oxygen.py`
- `backend/app/modules/process_stack/wall_oxygen.py` (new)
- `backend/app/modules/engineering/operator_service.py`
- `backend/app/modules/engineering/bench_cards.py`
- `frontend/src/components/BenchRunsPanel.tsx`
- `frontend/tests/299-bench-runs-view.test.mjs`
- `backend/tests/test_wall_oxygen_card_443.py` (new)
- `backend/tests/test_283_bench_agent_tools.py`, `backend/tests/test_correlation_cards_315.py`, `backend/tests/test_engineering_bench.py`
- `scripts/benchmarks/agent_eval/wall_oxygen_cases_v1.json` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Acceptance criteria

1. `axial_oxygen.steady_state_concentration` validates strictly positive inputs and returns `c_sat + r_o2 / k_la_wall`.
2. `bench_cards.CARDS` exposes `bioprocess.wall_oxygen_transfer` with all 7 typed fields and Italian title.
3. Reference calculation matches hand-derived lumped mass-transfer balance within `1e-6` relative tolerance, converts
   alternative compatible units (e.g., `m/min`, `1/min`, `L`), and produces `usable` runs with `VALIDITY_RANGE` and
   `FINITE_OUTPUTS` passing when `steady_state_saturation_fraction <= max_saturation_fraction` (and flags `VALIDITY_RANGE`
   when exceeded without refusing).
4. Invalid/out-of-domain inputs (non-positive quantities, `max_saturation_fraction <= 1.0`) return `EvaluationRefusal`.
5. Route test through `POST /workspaces/{id}/engineering/bench/runs` succeeds and `BenchRunsPanel.tsx` maps the
   evaluator ID to its Italian label (covered by `299-bench-runs-view.test.mjs`).
6. `scripts/benchmarks/agent_eval/wall_oxygen_cases_v1.json` passes `bench-standard-v1` schema and offline reference
   recomputation tests with zero private pack terms.

## Required tests

- `backend/tests/test_wall_oxygen_card_443.py` covering criteria 1–6; existing card/bench/frontend tests stay green.

## Definition of done

Relevant backend tests, frontend build/tests, ruff, mypy ratchet, and repo gates green; spec status updated; browser
walk verified on the readiness case.
