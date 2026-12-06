# 442 — CROSSFLOW-UF-CARD-1: bench card for cross-flow ultrafiltration mass and energy balance

Status: ready
Depends on: 315, 329

## Goal

The engineering bench offers a card "Ultrafiltrazione tangenziale (bilancio massa-energia)" backed by a deterministic
evaluator `separation.crossflow_ultrafiltration`. For a batch cross-flow ultrafiltration concentration cycle with a
specified permeate flux, concentration factor, cross-flow recirculation loop, and backflush step, it computes the
permeate and retentate volumes, final solids concentration, harvested biomass, cycle duration, harvesting rate,
recirculation loop Reynolds number, Darcy-Weisbach head loss, pumping power, backflush energy, total cycle energy,
specific energy per unit treated volume (`kWh/m**3`), and specific energy per unit harvested mass (`kWh/kg`). A
cross-flow membrane harvesting literature case can then be walked end to end through the existing case walk (`e2e/case_walk.mjs`).

## Why

Directives `L20261204085758-a3f4` and `L20261204090248-a369` (walk the remaining literature readiness cases; when a
case needs physics Jarvis does not have, pause the walk, spec and implement the missing capability with 2–5 benchmark
cases per `L20261204084828-204b` B7, then redo the walk). The existing `SpecifiedSeparator` unit in `process_stack`
explicitly carries no pressure or energy model (`"No energy or pressure effect."`) and requires DWSIM for standalone
steady-state runs; none of the seven bench cards computes membrane harvesting mass-and-energy balance. Adding this
screening card reuses `fluids` via `correlations.darcy_pipe_pressure_drop` and plugs into the existing bench card,
readiness board, verdict, and browser walk pipeline without new dependencies or schema changes.

## Code facts checked at `f1bd3ded`

- `backend/app/modules/process_stack/oxygen_tube.py::TubeOxygenBuildupEvaluator` is the reference pattern for a
  screening bench card evaluator using `evaluate_card`, `required_inputs`, `quantities`, `ValidityPoint`, and
  `EvaluationRefusal` from `backend/app/modules/process_stack/_common.py`.
- `backend/app/modules/process_stack/correlations.py::darcy_pipe_pressure_drop` already computes `(reynolds, darcy,
  pressure_drop_pa)` using `fluids` (`Clamond` Colebrook for turbulent `Re >= 4000`, `64/Re` for laminar `Re < 2040`)
  and raises `EvaluationRefusal` for transitional regime or `e/D > 0.05`.
- `backend/app/modules/engineering/bench_cards.py::CARDS` lists `BenchCard` entries (Italian title, formula, validity,
  source, typed `CardNumericField` inputs).
- `backend/app/modules/engineering/operator_service.py::evaluator_registry` registers evaluators by id.
- `frontend/src/components/BenchRunsPanel.tsx::EVALUATOR_NAMES` maps evaluator IDs to Italian display names;
  `frontend/tests/299-bench-runs-view.test.mjs` asserts those display names.
- Existing tests that enumerate registered evaluators/cards: `backend/tests/test_283_bench_agent_tools.py`,
  `backend/tests/test_correlation_cards_315.py`, `backend/tests/test_engineering_bench.py`.
- Benchmark standard format (`bench-standard-v1`): `scripts/benchmarks/agent_eval/tubular_pbr_walk_cases_v1.json` and
  `backend/tests/test_tubular_pbr_walk_cases_441.py`.

## Scope

In scope:
- New module `backend/app/modules/process_stack/crossflow_uf.py` with `CrossflowUltrafiltrationEvaluator`
  (`evaluator_id = "separation.crossflow_ultrafiltration"`, `backend_kind = "specialist"`,
  `backend_name = "crossflow_uf"`, `fidelity = "screening"`, `required_checks = ("VALIDITY_RANGE", "FINITE_OUTPUTS")`).
- Required numeric inputs (all editable in the bench card form):
  - `feed_volume` (`m**3`, `> 0`, default `0.45`): initial batch feed volume `V_i`
  - `feed_concentration` (`kg/m**3`, `> 0`, default `0.50`): initial suspended solids concentration `C_i` (`1 g/L = 1 kg/m**3`)
  - `concentration_factor` (`1`, `> 1`, default `20.0`): target ratio `r = C_f / C_i`
  - `biomass_recovery` (`1`, `0 < R <= 1`, default `1.0`): membrane solids retention fraction `R`
  - `membrane_area` (`m**2`, `> 0`, default `1.0`): active filtration surface area `A_f`
  - `permeate_flux` (`L/(m**2*h)`, `> 0`, default `16.0`): cycle-mean permeate flux `J`
  - `crossflow_velocity` (`m/s`, `> 0`, default `1.2`): tangential cross-flow velocity `v_cf` inside the module
  - `crossflow_area` (`m**2`, `> 0`, default `0.0003`): total module cross-sectional flow area `A_cf`
  - `loop_pipe_diameter` (`m`, `> 0`, default `0.015`): recirculation piping inner diameter `D`
  - `loop_equivalent_length` (`m`, `> 0`, default `3.5`): total piping length plus fittings equivalent length `L + L_eq`
  - `pipe_roughness` (`m`, `>= 0`, default `0.000015`): internal pipe roughness `eps`
  - `elevation_head` (`m`, `>= 0`, default `1.0`): static elevation head `dZ`
  - `fluid_density` (`kg/m**3`, `> 0`, default `1000.0`): culture density `rho`
  - `fluid_viscosity` (`Pa*s`, `> 0`, default `0.001`): culture dynamic viscosity `mu`
  - `pump_efficiency` (`1`, `0 < eta <= 1`, default `0.60`): hydraulic pump efficiency `eta`
  - `backflush_volume` (`m**3`, `>= 0`, default `0.09`): backflush permeate volume per cycle `V_bf`
  - `backflush_pressure` (`Pa`, `>= 0`, default `121000.0`): backflush transmembrane pressure `TMP_bf`
- Deterministic equations (with standard gravity `g = 9.80665 m/s**2`):
  - `retentate_volume = V_i * R / r` (`m**3`)
  - `permeate_volume = V_i - retentate_volume` (`m**3`)
  - `final_concentration = C_i * r` (`kg/m**3`)
  - `harvested_biomass = V_i * C_i * R` (`kg`)
  - `cycle_duration = (permeate_volume * 1000.0) / (J * A_f)` (`h`)
  - `harvesting_rate = (harvested_biomass * 1000.0) / (A_f * cycle_duration)` (`g/(m**2*h)`)
  - `crossflow_rate = v_cf * A_cf` (`m**3/s`)
  - `loop_velocity = crossflow_rate / (pi * D**2 / 4.0)` (`m/s`)
  - `(loop_reynolds_number, loop_friction_factor, loop_pressure_drop)` via `correlations.darcy_pipe_pressure_drop(...)`
  - `loop_head_loss = loop_pressure_drop / (rho * g)` (`m`)
  - `recirculation_power = crossflow_rate * (loop_pressure_drop + rho * g * dZ) / eta` (`W`)
  - `backflush_energy = (V_bf * TMP_bf / eta) / 3.6e6` (`kWh`)
  - `cycle_energy = (recirculation_power / 1000.0) * cycle_duration + backflush_energy` (`kWh`)
  - `energy_per_volume = cycle_energy / V_i` (`kWh/m**3`)
  - `energy_per_mass = cycle_energy / harvested_biomass` (`kWh/kg`)
- Refusals: non-positive values for strictly positive inputs, negative values for non-negative inputs,
  `concentration_factor <= 1`, `biomass_recovery` or `pump_efficiency` outside `(0, 1]`, or Darcy-Weisbach
  transitional regime / `e/D > 0.05` propagated from `darcy_pipe_pressure_drop`.
- Validity point: `loop_reynolds_number` against the laminar/turbulent boundary (same branch convention as
  `correlations._pipe_validity`), with assumptions hint noting constant mean flux and no fouling dynamics.
- Registration in `operator_service.py::evaluator_registry`, card in `bench_cards.py::CARDS` titled
  `"Ultrafiltrazione tangenziale (bilancio massa-energia)"`, and Italian label in
  `frontend/src/components/BenchRunsPanel.tsx::EVALUATOR_NAMES`.
- 3 generic cloud-safe `bench-standard-v1` benchmark cases in
  `scripts/benchmarks/agent_eval/crossflow_uf_cases_v1.json` (L2 mass-and-energy sizing, L3 sensitivity to flux or
  piping diameter, L4 missing piping geometry / stated-assumption trap) plus offline verification test.

Out of scope (binding non-goals):
- Dynamic membrane fouling kinetics, cake resistance, chemical CIP scheduling, or anaerobic digestion / GHG balance.
- New Python or frontend dependencies, database migrations, or changes to `SpecifiedSeparator`.

## Files likely touched

- `backend/app/modules/process_stack/crossflow_uf.py` (new)
- `backend/app/modules/engineering/operator_service.py`
- `backend/app/modules/engineering/bench_cards.py`
- `frontend/src/components/BenchRunsPanel.tsx`
- `frontend/tests/299-bench-runs-view.test.mjs`
- `backend/tests/test_crossflow_uf_card_442.py` (new)
- `backend/tests/test_283_bench_agent_tools.py`, `backend/tests/test_correlation_cards_315.py`, `backend/tests/test_engineering_bench.py`
- `scripts/benchmarks/agent_eval/crossflow_uf_cases_v1.json` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Acceptance criteria

1. `bench_cards.CARDS` exposes `separation.crossflow_ultrafiltration` with all 17 typed fields and Italian title.
2. Reference calculation with default/literature-scale inputs matches hand-derived Darcy-Weisbach + mass-energy balance
   within `1e-6` relative tolerance, and produces `usable` runs with `VALIDITY_RANGE` and `FINITE_OUTPUTS` passing.
3. All invalid/out-of-domain inputs (including `concentration_factor <= 1`, `pump_efficiency > 1`, transitional `Re`,
   `e/D > 0.05`) return `EvaluationRefusal`, never silent extrapolation.
4. Route test through `POST /workspaces/{id}/engineering/bench/runs` succeeds and `BenchRunsPanel.tsx` maps the
   evaluator ID to its Italian label (covered by `299-bench-runs-view.test.mjs`).
5. `scripts/benchmarks/agent_eval/crossflow_uf_cases_v1.json` passes `bench-standard-v1` schema and offline reference
   recomputation tests with zero private pack terms.

## Required tests

- `backend/tests/test_crossflow_uf_card_442.py` covering criteria 1–5; existing card/bench/frontend tests stay green.

## Definition of done

Relevant backend tests, frontend build/tests, ruff, mypy ratchet, and repo gates green; spec status updated; browser
walk verified on the readiness case.
