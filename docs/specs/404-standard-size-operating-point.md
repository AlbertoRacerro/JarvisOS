# 404 — STANDARD-SIZE-OPERATING-POINT-1

Status: in_review
Depends on: none

## Goal

Two deterministic bench cards that turn a computed pipe and pump design into purchasable numbers: snap a required inner
diameter to the nearest standard pipe size of a chosen schedule and rerun the pressure drop at the snapped size, and
intersect a pump curve with the system curve to give the real operating point (flow, head, power).

## Why

Directive L20261127191802-5834, item 30 (standard sizes and catalogues: design values are snapped to the nearest
commercial size and rerun; pump curve against system curve gives the real operating point). This is the first slice:
standard pipe tables shipped with an already installed library, and a pump curve authored by the engineer. Catalogue
items with price and availability are pack content and are not in this slice.

### Reuse check (invariants 1 and 3)

- Inside Jarvis: `backend/app/modules/process_stack/correlations.py::darcy_pipe_pressure_drop` already computes Darcy
  pressure drop (laminar 64/Re, Clamond turbulent, refusal of the transitional regime and of e/D > 0.05). The pump
  operating point in `process_stack/pbr_unit.py` uses a fixed efficiency and no pump curve. No code snaps a diameter
  to a standard size or intersects a pump curve with a system curve.
- The engineering bench (`backend/app/modules/engineering/bench_cards.py::CARDS`, `POST .../bench/runs`) already
  renders any card with numeric fields and options in `frontend/src/components/BenchRunsPanel.tsx` ("Banco di prova"
  on the Runs screen), and `backend/app/modules/engineering/bench.py::AGENT_RUNNABLE_EVALUATORS` already lets Hermes
  run listed evaluators. New capabilities are new cards on these, not a new panel or tool.
- External: `fluids` 1.3.1 (MIT, already in `backend/requirements.txt`) ships `fluids.piping.nearest_pipe(Di=...,
  schedule=...)` with ASME/ASTM/BS schedule tables. Checked at `1fc941a9`: it returns the smallest standard pipe whose
  inner diameter is not below the requested one, e.g. `nearest_pipe(Di=0.05, schedule="40") == (2.0, 0.05248, 0.0603,
  0.00391)`, and raises `ValueError` above the largest size of the schedule. `fluids.friction.friction_factor` is
  reused for the system curve. No dependency is added.

## Code facts checked at `1fc941a9`

- `backend/app/modules/engineering/operator_service.py::evaluator_registry` lists evaluator factories with backend
  kind, backend name and fidelity.
- `backend/app/modules/engineering/bench_cards.py::BenchCard` has `card_id`, `evaluator_id`, `title`, `formula`,
  `validity`, `source`, numeric `fields` and string `options`; `CARD_BY_ID` indexes `CARDS`.
- `backend/app/modules/process_stack/correlations.py::PipePressureDropEvaluator` is the pattern for an evaluator card
  (`descriptor`, `availability` via `import_availability`, `evaluate` via `evaluate_card`, `EvaluationRefusal`).
- `frontend/src/components/BenchRunsPanel.tsx` maps evaluator ids to Italian labels (e.g.
  `"fluids.pipe_pressure_drop": "Perdita di carico in tubo"`).
- `e2e/bench_runs_walk.mjs` walks the bench panel from `/`.

## Scope

In scope:
- New module `backend/app/modules/process_stack/standard_sizes.py` with two evaluators following the
  `correlations.py` pattern (`fidelity="screening"`, backend `fluids`):
  - `fluids.standard_pipe_size` (`StandardPipeSizeEvaluator`):
    - Inputs (SI): `inner_diameter` (required), `flow_rate` (m3/s), `density`, `dynamic_viscosity`, `length`,
      `roughness`. Option `schedule`, choices `40`, `80`, `10S`, `40S`, `PVCD2665`, `S40F441SI`, `DR21D2241`, default
      `40`.
    - Calls `fluids.piping.nearest_pipe(Di=inner_diameter, schedule=schedule)`; refuses with
      `outside_validity_domain` / `above_largest_standard_size` when the schedule has no size large enough.
    - Reruns `darcy_pipe_pressure_drop` at the requested and at the snapped inner diameter with the same flow rate
      (velocity = flow_rate / (π D² / 4)); its refusals (transitional regime, roughness range) propagate.
    - Outputs: `nominal_size` (unit `1`; the schedule's own nominal designation, inch NPS or DN), `snapped_inner_diameter`,
      `snapped_outer_diameter`, `wall_thickness`, `requested_velocity`, `snapped_velocity`, `requested_pressure_drop`,
      `snapped_pressure_drop`, `pressure_drop_ratio` (snapped / requested, unit `1`).
  - `pumps.operating_point` (`PumpOperatingPointEvaluator`):
    - Pump curve from three engineer-supplied points `(pump_flow_1, pump_head_1)`, `(pump_flow_2, pump_head_2)`,
      `(pump_flow_3, pump_head_3)` (m3/s, m), fitted exactly by the quadratic through them. Refuses `invalid_input`
      unless `0 <= Q1 < Q2 < Q3`, heads positive at Q1, and the fitted head is non-increasing on `[Q1, Q3]`.
    - System curve `H_sys(Q) = static_head + (f(Re)·L/D + minor_loss_coefficient) · v² / (2 g)`, `g = 9.80665`,
      `f` from `fluids.friction.friction_factor` (laminar 64/Re below fluids' laminar limit, Clamond above).
      Inputs `static_head` (m, may be 0 or negative), `minor_loss_coefficient` (>= 0), `diameter`, `length`,
      `roughness`, `density`, `dynamic_viscosity`, `pump_efficiency` (percent, `(0, 100]`).
    - Operating point by bisection of `H_pump - H_sys` on `[Q1, Q3]` to relative tolerance 1e-9 on flow. No
      extrapolation: refuses `outside_validity_domain` with `no_flow_static_head` when `H_sys(Q1) >= H_pump(Q1)`, and
      `beyond_pump_curve_data` when `H_pump(Q3) > H_sys(Q3)`. Refuses `transitional_regime` when the Reynolds number
      at the operating point is between fluids' laminar limit and 4000, consistent with the pipe card.
    - Outputs: `operating_flow_rate`, `operating_head`, `velocity`, `reynolds_number`, `darcy_friction_factor`,
      `hydraulic_power` (ρ g Q H, W), `shaft_power` (hydraulic / efficiency, W), `bisection_iterations` in diagnostics.
- Register both in `operator_service.py::evaluator_registry`, in `bench.py::AGENT_RUNNABLE_EVALUATORS`, and as two
  `BenchCard`s in `bench_cards.py::CARDS` with Italian titles "Diametro commerciale più vicino" and "Punto di lavoro
  della pompa", formula, validity and source text, and defaults that produce a valid result (water at 20 °C).
- Frontend: label entries for both evaluator ids in `BenchRunsPanel.tsx`; a static test
  `frontend/tests/404-standard-size-operating-point.mjs` added to the `build` chain in `frontend/package.json`.
- Browser walk: extend `e2e/bench_runs_walk.mjs` with a step that selects "Punto di lavoro della pompa", runs it with
  the defaults and verifies the run result shows an operating flow; zero console/page/HTTP errors.
- `backend/app/modules/process_stack/module.toml` entrypoints updated; `docs/MODULES.md` regenerated.

Out of scope (binding non-goals):
- Catalogue items with price and availability, pack-supplied size tables (for example clear plastic tubes not in the
  fluids schedules), pump efficiency curves, NPSH, and automatic snapping inside flowsheet runs: PARK in
  `docs/FUTURE_IMPROVEMENTS.md`.
- No schema migration, no model call, no GPU work, no new dependency.

## Files likely touched

- `backend/app/modules/process_stack/standard_sizes.py` (new), `backend/app/modules/process_stack/module.toml`
- `backend/app/modules/engineering/operator_service.py`, `backend/app/modules/engineering/bench.py`,
  `backend/app/modules/engineering/bench_cards.py`
- `backend/tests/test_standard_sizes_404.py` (new); existing bench card catalogue tests if they pin the card count
- `frontend/src/components/BenchRunsPanel.tsx`, `frontend/tests/404-standard-size-operating-point.mjs` (new),
  `frontend/package.json`, `frontend/src/api/generated` (regenerated if contracts change)
- `e2e/bench_runs_walk.mjs`; `docs/FUTURE_IMPROVEMENTS.md` (PARK item); `docs/MODULES.md` (regenerated)

## Design constraints

- Deterministic, offline, screening fidelity; refusals instead of silent extrapolation.
- Pump curves are the engineer's input; the core ships no pump model, vendor or catalogue data.
- Reuse `darcy_pipe_pressure_drop` and `fluids`; do not re-implement friction or pipe tables.

## Acceptance criteria

1. `fluids.standard_pipe_size` with `inner_diameter=0.05`, schedule `40` returns `snapped_inner_diameter=0.05248`,
   `snapped_outer_diameter=0.0603`, `wall_thickness=0.00391`, `nominal_size=2`, and `pressure_drop_ratio < 1`
   consistent with the two independent `darcy_pipe_pressure_drop` calls; an inner diameter above the largest size of
   the schedule is refused with `above_largest_standard_size`.
2. `pumps.operating_point` on a hand-checkable case (horizontal pipe, `static_head` given, turbulent operating point)
   returns a flow at which `|H_pump - H_sys| / H_pump < 1e-6`, checked in the test by recomputing both heads
   independently; `hydraulic_power == ρ g Q H` and `shaft_power == hydraulic_power / (efficiency/100)`.
3. Refusals: static head above the shutoff head (`no_flow_static_head`), intersection beyond the last pump point
   (`beyond_pump_curve_data`), non-increasing flows or a rising fitted curve (`invalid_input`), transitional operating
   Reynolds number (`transitional_regime`).
4. `GET .../engineering/bench/cards` lists both cards; `POST .../engineering/bench/runs` with each card's defaults
   returns a completed run; both evaluators appear in `GET .../engineering/evaluators`.
5. Clean-profile browser walk `e2e/bench_runs_walk.mjs` reaches the bench from `/` via visible controls, runs "Punto di
   lavoro della pompa" with its defaults, and shows the result with zero console/page/HTTP errors.

## Risk

Medium (new screening evaluator cards on the existing bench, Hermes evaluator allow-list and bench UI labels; no
migration, no security, egress or supervisor change). Requires CI green on the exact head, one coordinator severe
diff review, and a passing exact-head clean-profile browser walk.
