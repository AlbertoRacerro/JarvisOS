# 444 — SIDESTREAM-CO2-CARD-1: bench card for side-stream CO₂ contactor hydraulics and carbon balance

Status: ready
Depends on: 315, 322, 329

## Goal

The engineering bench offers a card "Bilancio CO₂ e colonna di scambio laterale" backed by a deterministic evaluator
`bioprocess.sidestream_co2_balance`. For a closed tubular photobioreactor coupled to a side-stream gas-exchange
contactor, given total liquid working volume `V_total`, contactor liquid working volume `V_contactor`, main-loop tube
inner diameter `D`, main-loop volumetric flow rate `Q_main`, side-stream volumetric flow rate `Q_side`, illuminated
projected area `A_illum`, target dry biomass areal productivity `P_algae`, biomass carbon mass fraction `f_C`, active
solar day duration `D_solar`, contactor CO₂ volumetric mass transfer coefficient `kLa_CO2`, sparged gas CO₂ mole
fraction `y_CO2`, contactor total pressure `P_gas`, liquid temperature `T`, salinity `S`, and bulk dissolved CO₂
saturation fraction `f_bulk = C_bulk / C*`, it computes main-loop velocity and turnover time, side-stream turnover
time, contactor residence time, side-stream volume fraction per minute, Henry CO₂ saturation concentration `C*` (via
Weiss 1974), mass-transfer driving force, volumetric CO₂ transfer rate, reactor volumetric carbon uptake rate,
detention time ratio `DTR`, reactor-wide carbon supply-to-demand safety factor, and demand-to-supply ratio. A
side-stream gas-treatment literature readiness case can then be walked end to end through the existing case walk
(`e2e/case_walk.mjs`).

## Why

Directives `L20261204085758-a3f4` and `L20261204090248-a369` (walk the remaining literature readiness cases; when a
case needs physics Jarvis does not have, pause the walk, spec and implement the missing capability with 2–5 benchmark
cases per `L20261204084828-204b` B7, then redo the walk). `backend/app/modules/process_stack/carbonate.py` (Spec 322)
already implements temperature- and salinity-dependent CO₂ Henry solubility (`co2_saturation_mol_m3`), while no bench
card currently combines main-loop/side-stream turnover hydraulics with contactor CO₂ mass transfer and reactor carbon
uptake balance. Wrapping `carbonate.co2_saturation_mol_m3` in a screening bench card reuses existing Jarvis physics
and plugs directly into the bench card, readiness board, verdict, and browser walk pipeline without new dependencies
or schema changes.

## Code facts checked at `f0372221`

- `backend/app/modules/process_stack/carbonate.py::co2_saturation_mol_m3` computes Henry's law aqueous CO₂ saturation
  concentration `[CO2*]_sat` in `mol/m**3` from `p_co2_atm`, `temperature_k`, and `salinity_g_kg` (Weiss 1974).
- `backend/app/modules/process_stack/wall_oxygen.py::WallOxygenTransferEvaluator` is the latest bioprocess screening
  bench card pattern (Spec 443) using `evaluate_card`, `required_inputs`, `quantities`, `ValidityPoint`, and
  `EvaluationRefusal` from `backend/app/modules/process_stack/_common.py`.
- `backend/app/modules/engineering/bench_cards.py::CARDS` lists `BenchCard` entries (Italian title, formula, validity,
  source, typed `CardNumericField` inputs).
- `backend/app/modules/engineering/operator_service.py::evaluator_registry` registers evaluators by id.
- `frontend/src/components/BenchRunsPanel.tsx::EVALUATOR_NAMES` maps evaluator IDs to Italian display names;
  `frontend/tests/299-bench-runs-view.test.mjs` asserts those display names.
- Existing tests that enumerate registered evaluators/cards: `backend/tests/test_283_bench_agent_tools.py`,
  `backend/tests/test_correlation_cards_315.py`, `backend/tests/test_engineering_bench.py`.
- Benchmark standard format (`bench-standard-v1`): `scripts/benchmarks/agent_eval/wall_oxygen_cases_v1.json` and
  `backend/tests/test_wall_oxygen_card_443.py`.

## Scope

In scope:
- New module `backend/app/modules/process_stack/sidestream_co2.py` with `SidestreamCO2BalanceEvaluator`
  (`evaluator_id = "bioprocess.sidestream_co2_balance"`, `backend_kind = "specialist"`,
  `backend_name = "sidestream_co2"`, `fidelity = "screening"`, `required_checks = ("VALIDITY_RANGE", "FINITE_OUTPUTS")`).
- Required numeric inputs (all editable in the bench card form):
  - `reactor_volume` (`m**3`, `> 0`, default `0.100`): total system liquid working volume `V_total`
  - `contactor_volume` (`m**3`, `> 0`, default `0.008`): liquid working volume of the side-stream contactor `V_contactor`
  - `tube_inner_diameter` (`m`, `> 0`, default `0.10`): main-loop tube inner diameter `D`
  - `main_loop_flow` (`m**3/s`, `> 0`, default `0.0015`): main-loop volumetric recirculation flow `Q_main`
  - `sidestream_flow` (`m**3/s`, `> 0`, default `0.00008`): side-stream volumetric flow to contactor `Q_side`
  - `illuminated_area` (`m**2`, `> 0`, default `0.65`): illuminated projected reactor area `A_illum`
  - `target_areal_productivity` (`g/(m**2*d)`, `> 0`, default `18.0`): target dry biomass areal productivity `P_algae`
  - `biomass_carbon_fraction` (`1`, `0 < f_C <= 1`, default `0.50`): carbon mass fraction of dry biomass `f_C`
  - `solar_day_hours` (`h`, `0 < D_solar <= 24`, default `10.0`): active solar illumination duration `D_solar`
  - `contactor_kla` (`1/s`, `> 0`, default `0.0030`): contactor CO₂ volumetric mass transfer coefficient `kLa_CO2`
  - `co2_gas_mole_fraction` (`1`, `0 < y_CO2 <= 1`, default `0.08`): sparged gas CO₂ mole fraction `y_CO2`
  - `contactor_pressure` (`Pa`, `> 0`, default `101325.0`): total gas pressure in contactor `P_gas`
  - `temperature` (`K`, `> 273.15`, default `293.15`): liquid temperature `T`
  - `salinity` (`g/kg`, `>= 0`, default `0.0`): liquid salinity `S`
  - `bulk_co2_saturation_fraction` (`1`, `0 <= f_bulk < 1`, default `0.75`): bulk dissolved CO₂ fraction `C_bulk / C*`
- Deterministic equations (reusing `carbonate.co2_saturation_mol_m3`, with `M_C = 12.011 g/mol`, `P_ATM_PA = 101325.0 Pa`):
  - `main_loop_velocity = Q_main / (pi * D**2 / 4)` (`m/s`)
  - `main_loop_turnover_time = V_total / Q_main` (`s`)
  - `sidestream_turnover_time = V_total / Q_side` (`s`)
  - `contactor_residence_time = V_contactor / Q_side` (`s`)
  - `sidestream_volume_fraction_per_min = (Q_side * 60.0) / V_total` (`1/min`)
  - `co2_saturation_concentration = co2_saturation_mol_m3(y_CO2 * P_gas / P_ATM_PA, T, S)` (`mol/m**3`)
  - `co2_driving_force = co2_saturation_concentration * (1.0 - f_bulk)` (`mol/m**3`)
  - `co2_transfer_rate = kLa_CO2 * co2_driving_force` (`mol/(m**3*s)`)
  - `carbon_uptake_rate = (P_algae * f_C * A_illum) / (12.011 * V_total * D_solar * 3600.0)` (`mol/(m**3*s)`)
  - `detention_time_ratio = co2_transfer_rate / carbon_uptake_rate` (`1`)
  - `carbon_safety_factor = (co2_transfer_rate * V_contactor) / (carbon_uptake_rate * V_total)` (`1`)
  - `carbon_demand_to_supply_ratio = 1.0 / carbon_safety_factor` (`1`)
- Refusals: non-positive values for strictly positive inputs; `biomass_carbon_fraction <= 0` or `> 1`;
  `solar_day_hours <= 0` or `> 24`; `co2_gas_mole_fraction <= 0` or `> 1`; `temperature <= 273.15`; `salinity < 0`;
  `bulk_co2_saturation_fraction < 0` or `>= 1`.
- Validity point: `ValidityPoint(carbon_demand_to_supply_ratio, 1.0, "1", ASSUMPTIONS_HINT)`
  (carbon-limited operation where `carbon_safety_factor < 1.0`, i.e., `carbon_demand_to_supply_ratio > 1.0`, is a
  design outcome reported by the validity point, not a refusal, matching `oxygen_tube.py` and `wall_oxygen.py`).
- Registration in `operator_service.py::evaluator_registry`, card in `bench_cards.py::CARDS` titled
  `"Bilancio CO₂ e colonna di scambio laterale"`, and Italian label in
  `frontend/src/components/BenchRunsPanel.tsx::EVALUATOR_NAMES`.
- 3 generic cloud-safe `bench-standard-v1` benchmark cases in
  `scripts/benchmarks/agent_eval/sidestream_co2_cases_v1.json` (L2 loop/side-stream hydraulics and CO₂ mass transfer
  balance, L3 contactor sizing / detention-time ratio and carbon safety factor check, L4 missing bulk CO₂ saturation
  fraction / stated-assumption trap aligned with directives 8bba and 9a60) plus offline verification test.

Out of scope (binding non-goals):
- Transient diurnal pH swing dynamics, axial gas-phase CO₂ depletion along the bubble column, settling/harvesting
  efficiency, or swirl-vane pressure drop modeling.
- New Python or frontend dependencies or database migrations.

## Files likely touched

- `backend/app/modules/process_stack/sidestream_co2.py` (new)
- `backend/app/modules/engineering/operator_service.py`
- `backend/app/modules/engineering/bench_cards.py`
- `frontend/src/components/BenchRunsPanel.tsx`
- `frontend/tests/299-bench-runs-view.test.mjs`
- `backend/tests/test_sidestream_co2_card_444.py` (new)
- `backend/tests/test_283_bench_agent_tools.py`, `backend/tests/test_correlation_cards_315.py`, `backend/tests/test_engineering_bench.py`
- `scripts/benchmarks/agent_eval/sidestream_co2_cases_v1.json` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Acceptance criteria

1. `bench_cards.CARDS` exposes `bioprocess.sidestream_co2_balance` with all 15 typed fields and Italian title.
2. Reference calculation matches hand-derived hydraulics, Weiss 1974 Henry saturation (`carbonate.co2_saturation_mol_m3`),
   volumetric transfer/uptake rates, detention time ratio, and carbon safety factor within `1e-6` relative tolerance,
   converts alternative compatible units (e.g., `L/min`, `1/min`, `L`, `degC`, `bar`), and produces `usable` runs with
   `VALIDITY_RANGE` and `FINITE_OUTPUTS` passing when `carbon_safety_factor >= 1.0` (and flags `VALIDITY_RANGE` when
   `< 1.0` without refusing).
3. Invalid/out-of-domain inputs return `EvaluationRefusal`.
4. Route test through `POST /workspaces/{id}/engineering/bench/runs` succeeds and `BenchRunsPanel.tsx` maps the
   evaluator ID to its Italian label (covered by `299-bench-runs-view.test.mjs`).
5. `scripts/benchmarks/agent_eval/sidestream_co2_cases_v1.json` passes `bench-standard-v1` schema and offline
   reference recomputation tests with zero private pack terms, and its L4 missing-data case aligns with directives
   8bba and 9a60.

## Required tests

- `backend/tests/test_sidestream_co2_card_444.py` covering criteria 1–5; existing card/bench/frontend tests stay green.

## Definition of done

Relevant backend tests, frontend build/tests, ruff, mypy ratchet, and repo gates green; spec status updated; browser
walk verified on the readiness case.
