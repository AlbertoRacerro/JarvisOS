# 437 — Long-chain multi-step benchmark cases (public set)

Status: ready
Depends on: 422, 431

## Goal

Add a public `bench-standard-v1` benchmark set (`long_chain_cases_v1.json`) composed of multi-step engineering chains where each intermediate result determines the next evaluation or option choice, mixing calculation, unit handling, project-memory reads, and genuine public web lookups, graded at key intermediate steps and at the final decision under `bench-score-v2-quantity`.

## Code facts checked at `4d57def6`

- `scripts/benchmarks/agent_eval/standard.py::SCORE_VERSION` (`bench-score-v2-quantity`) and `scripts/benchmarks/agent_eval/standard.py::validate_task_file` validate `bench-standard-v1` task files including Pint-backed `quantity` checks.
- `scripts/benchmarks/agent_eval/runner.py::_check_quantity` evaluates physical quantities with compatible unit conversion and dimensional rejection.
- `scripts/benchmarks/agent_eval/bench_cases_refs.py::darcy_weisbach_pressure_drop_pa` and `backend/tests/test_bench_cases_424.py::test_reference_calculations_are_recomputed` prove closed-form reference answers offline from each prompt's stated inputs.
- `scripts/benchmarks/agent_eval/new_functions_seed.py::seed_new_functions_workspace` provides the deterministic public seeded workspace for project-memory read steps.

## Scope

1. **Public long-chain case set (`scripts/benchmarks/agent_eval/long_chain_cases_v1.json`).**
   - Declare `standard: "bench-standard-v1"`, `set_id: "long_chain_v1"`, and 8 generic multi-step engineering cases (4–6 coupled steps each, level L2/L3, split `dev` = 6, `heldout` = 2):
     1. `lc_pipe_pump_selection` — unit conversion → velocity & Reynolds → Darcy pressure drop → 3-pump option choice → annual pumping energy cost.
     2. `lc_version_tradeoff_sizing` — workspace memory reads (`design_versions`, `kpi_preferences`, `version_robustness`, `economics_summary`) → robust baseline identification → upgrade payback calculation → keep vs upgrade decision.
     3. `lc_thermal_heat_exchanger_chain` — flow/temperature unit conversion → heat duty (kW) → LMTD → required UA (W/K) → area comparison across two U-value options → option selection.
     4. `lc_structural_beam_material_choice` — section inertia ($\mathrm{mm}^4$) → tip deflection (mm) & max bending stress (MPa) for two candidate materials → stiffness & safety-factor checks → lightest passing material choice.
     5. `lc_optics_area_power_chain` — PPFD to irradiance ($\mathrm{W/m}^2$) at 660 nm → incident power (W) → wall transmittance & fouling attenuation → daily energy (kWh/day) → LED bank sufficiency decision.
     6. `lc_memory_balance_fmea_chain` — workspace memory reads (`balance_closure`, `limiting_factors`, `fmea_checklist`, `site_delta`) → closure/limiting-factor/FMEA synthesis → prioritized action choice.
     7. `lc_web_water_viscosity_pump_chain` (`requires_web: true`) — public web lookup of liquid water viscosity & density at 20 °C → Reynolds & Darcy drop in a 50 mm, 40 m smooth pipe at 3.0 L/s → hydraulic power (W) vs 150 W motor limit.
     8. `lc_web_co2_molar_mass_dosing_chain` (`requires_web: true`) — public web lookup of IUPAC molar mass of $\text{CO}_2$ → mass flow (kg/day) at 80% transfer efficiency → 20 kg cylinder consumption over 7 days → 1- vs 2-cylinder manifold choice.
   - Each case includes Pint `quantity` / `number` / `contains_any` checks grading both key intermediate steps and the final option decision, plus a `rubric` summing to `max_points`.
2. **Deterministic closed-form reference recomputation (`scripts/benchmarks/agent_eval/long_chain_refs.py`).**
   - Recompute every numerical/quantity intermediate and final check value from the stated inputs in pure Python (no hand-copied magic numbers).
3. **Offline verification tests (`backend/tests/test_long_chain_cases_437.py`).**
   - Validate `long_chain_cases_v1.json` with `standard.validate_task_file`, confirm all 8 cases, `dev`/`heldout` counts, `requires_web` tagging on the 2 web cases, recompute every check value against `long_chain_refs.py`, and confirm every case's synthetic reference answer passes all its content checks under `runner.check_passes`.

## Boundaries

- Public generic engineering cases only; zero private project, organism, or customer names.
- Offline tests only; no GPU/model run required to merge the case set itself (benchmark runs follow separately).
- No product runtime code changes, no schema migration, no new dependency.

## Acceptance

- `backend/tests/test_long_chain_cases_437.py` passes offline and proves every closed-form reference matches its `quantity`/`number` check values.
- `runner.py` loads `long_chain_cases_v1.json` cleanly under `bench-standard-v1` / `bench-score-v2-quantity`.
- Lint (`ruff`), `gen_modules.py`, `check_spec_status.py`, `check_code_facts.py`, `check_doc_paths.py`, and exact-head CI pass. Low risk: coordinator diff review before merge.
