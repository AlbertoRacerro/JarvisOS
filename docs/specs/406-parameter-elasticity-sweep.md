# 406 — PARAMETER-ELASTICITY-SWEEP-1

Status: in_review
Depends on: none

## Goal

Deterministic one-at-a-time parameter sweeps with log-log elasticities and explicit scaling factors (`×k` / `÷k`) over the registered engineering bench correlation cards, exposed via a read-only workspace endpoint, a zero-new-property Hermes `jarvis_knowledge_read` view (`parameter_elasticity`), and a collapsed `"Analisi di elasticità"` section in `BenchRunsPanel.tsx` so both the engineer and Hermes can answer "what if I change X?" with computed elasticities and scaling ratios instead of guesses.

## Why

Directive L20261127191802-5834, item 5 (parameter sweeps with elasticities — e.g. "halve X: this ×2, that ÷4" for every "what if I change X" request). This is the first slice over the fast deterministic bench correlation cards (`fluids.pipe_pressure_drop`, `ht.internal_convection`, `coolprop.pure_fluid_properties`, `marine.rigid_body_waves`, `bioprocess.tube_oxygen_buildup`, `fluids.standard_pipe_size`, `pumps.operating_point`); multi-parameter Sobol/Morris global sensitivity and full dynamic/process-flowsheet sweeps are PARKed as later slices.

### Reuse check (invariants 1 and 3)

- Inside Jarvis:
  - `backend/app/modules/engineering/studies.py::run_study` runs multi-point studies over `EngineeringEvaluator` and computes `output_summaries` (mean, standard deviation, p05, p95), but has no elasticity computation or one-at-a-time half/double scaling summary.
  - `backend/app/modules/engineering/bench_cards.py::CARDS`, `CARD_BY_ID`, and `CARD_ALIASES` already declare the fast deterministic engineering evaluators with typed numeric fields, units, defaults, and options.
  - `backend/app/modules/engineering/bench.py::_run_registry_evaluator` and `backend/app/modules/engineering/operator_service.py::evaluator_registry` already instantiate and evaluate every registered `EngineeringEvaluator` and compute `result_verdict`.
  - `backend/app/modules/engineering/operator_routes.py` already hosts `/workspaces/{workspace_id}/engineering/bench/*` routes.
  - `backend/app/modules/agents/hermes/knowledge_read_tool.py` (`jarvis_knowledge_read`) already exposes read-only engineering views while keeping the local first-step schema within the spec 368 size guard.
  - `frontend/src/components/BenchRunsPanel.tsx` already loads the bench card catalog (`listBenchCards`), lets the user select a card and edit baseline `inputs` and `options`, and is walked by `e2e/bench_runs_walk.mjs`.
  - No module owns one-at-a-time parameter elasticity sweeps or `×k`/`÷k` scaling summaries.
- External: `SALib` (MIT) targets high-dimensional global sensitivity (Sobol/Morris/FAST) over large sample matrices rather than 1D deterministic log-log elasticities with explicit factor ratios (`×k`/`÷k`) and per-point validity verdicts over 3–25 points. Adding an external dependency would violate Never #10. Pure Python using the existing `math`, `pydantic`, `bench_cards`, and `evaluator_registry` is zero-dependency and exact.

## Code facts checked at `64f5cd55`

- `backend/app/modules/engineering/bench_cards.py::CARDS`, `backend/app/modules/engineering/bench_cards.py::CARD_BY_ID`,
  and `backend/app/modules/engineering/bench_cards.py::CARD_ALIASES` define the static bench correlation cards and their
  typed `CardNumericField` / `CardOption` schemas.
- `backend/app/modules/engineering/bench_cards.py::run_card` builds `EvaluationRequest` objects from `card.fields` and
  `card.options`.
- `backend/app/modules/engineering/operator_service.py::evaluator_registry` returns the map of registered
  `EngineeringEvaluator` instances; `backend/app/modules/engineering/evaluator_contracts.py::result_verdict` computes the
  shared verdict (`usable`, `usable_with_warnings`, `unchecked`, `not_usable`).
- `backend/app/modules/engineering/operator_routes.py::create_bench_card_run` and
  `backend/app/modules/engineering/operator_routes.py::list_bench_cards` serve `/engineering/bench/*` routes under
  `/workspaces/{workspace_id}/engineering`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS`,
  `backend/app/modules/agents/hermes/knowledge_read_tool.py::_VIEW_ALLOWED_KEYS`, and
  `backend/app/modules/agents/hermes/knowledge_read_tool.py::dispatch_knowledge_read_tool` register and dispatch
  read-only Hermes views without expanding the local MCP schema beyond spec 368 limits.
- `frontend/src/components/BenchRunsPanel.tsx` loads `listBenchCards(workspaceId)` and manages `cards`, `selectedCard`,
  `inputs`, and `options`.

## Scope

In scope:
- New pure read-only module `backend/app/modules/engineering/elasticity_sweep.py`:
  - Request contract `ElasticitySweepRequest` (`extra="forbid"`):
    - `card_id: str` (resolved through `bench_cards.CARD_ALIASES` / `CARD_BY_ID`)
    - `sweep_parameter: str` (must be a field name on the selected card)
    - `base_inputs: dict[str, float] = {}` (optional overrides merged onto `card.fields` defaults; rejects unknown keys, booleans, and non-finite values; baseline value of `sweep_parameter` must be strictly non-zero for multiplicative scaling, else `ValueError` with code `zero_baseline_for_sweep`)
    - `options: dict[str, str] = {}` (optional overrides merged onto `card.options` defaults; rejects unknown options or invalid choices)
    - `min_factor: float = 0.5` (strictly in `(0.05, 1.0)`)
    - `max_factor: float = 2.0` (strictly in `(1.0, 20.0]`)
    - `num_points: int = 5` (integer in `[3, 25]`)
  - Deterministic factor grid: always includes `min_factor`, `1.0` (baseline), and `max_factor`, plus logarithmically spaced interior points on `[min_factor, 1.0]` and `[1.0, max_factor]` up to `num_points`, sorted ascending and deduplicated.
  - Evaluates each point strictly in-memory via `evaluator_registry()[card.evaluator_id].evaluate(request)` + `validate_evaluation_result` + `result_verdict(desc, result)` (no files written, no DB writes). A point whose evaluator raises or returns `status != "succeeded"` or `verdict == "not_usable"` is recorded honestly as failed/not_usable and excluded from elasticity fitting (never fabricating outputs).
  - For each numeric output present at the baseline point (`factor == 1.0`):
    - Computes `local_elasticity` around the baseline using the nearest valid lower (`x_minus < x_0`) and upper (`x_plus > x_0`) bracket points (or one-sided with `x_0` if only one side is valid):
      - `log_log` method when both bracket values are finite and strictly same-sign non-zero: `math.log(abs(y_hi / y_lo)) / math.log(x_hi / x_lo)` (signed using `y_hi - y_lo` if needed; for positive outputs `ln(y_hi/y_lo)/ln(x_hi/x_lo)` directly preserves sign).
      - `normalized_slope` fallback when `y_0 != 0` and values cross zero or include zero: `((y_hi - y_lo) / y_0) / ((x_hi - x_lo) / x_0)`.
      - `unavailable` (`local_elasticity = None`) when baseline or both sides are missing/invalid or `y_0 == 0`.
    - Computes `at_min_factor` and `at_max_factor` (`value`, `ratio = y / y_0` when `y_0 != 0`, and concise human-readable `scaling_label`: `"×k"` when `ratio >= 1.05`, `"÷(1/k)"` when `0 < ratio <= 0.95`, `"+p%"`/`"-p%"` when near 1, `"≈ invariato"` when `|ratio - 1| < 0.005`, or `"n/d"` when unavailable).
    - Computes `monotonic`: `"increasing"`, `"decreasing"`, `"constant"`, `"non_monotonic"`, or `"insufficient"` across valid sorted points.
  - Sorts `elasticities` by `abs(local_elasticity)` descending (`None` last) so the strongest sensitivities appear first.
  - Builds concise plain-Italian summary lines `min_factor_headline` and `max_factor_headline` listing up to the top 3 affected outputs (e.g. `"Con diameter ×0.50: pressure_drop ×32.00, reynolds_number ×2.00"`).
  - Returns `ElasticitySweepResponse` with card/parameter metadata, baseline value/unit, point counts (`point_count`, `usable_point_count`, `failed_point_count`), `min_factor_headline`, `max_factor_headline`, `elasticities`, and `points`.
  - Helper `list_sweepable_cards()` returning the available cards and their sweepable field names/units/defaults.
- Read-only HTTP route on `backend/app/modules/engineering/operator_routes.py`:
  - `POST /workspaces/{workspace_id}/engineering/bench/elasticity-sweep` returning `ElasticitySweepResponse` (404 on unknown workspace, 422 on invalid card/parameter/bounds/zero baseline).
- Hermes read tool (`backend/app/modules/agents/hermes/knowledge_read_tool.py` + `broker_mcp.py`):
  - Add view `"parameter_elasticity"` to `_ALLOWED_VIEWS` and `_VIEW_ALLOWED_KEYS` using ONLY existing parameters (`{"view", "workspace_id", "node_ref", "query", "limit"}`) — zero new MCP schema properties (preserving spec 368 local first-step budget).
  - When `node_ref` is omitted, returns `list_sweepable_cards()`.
  - When `node_ref` is a `card_id` and `query` is `"<sweep_parameter>"` (optionally followed by `;key=value` overrides for baseline inputs, `min_factor`, `max_factor`, or options), runs `run_elasticity_sweep` with `num_points = limit` (clamped `3..15`, default `5`) and returns the compact structured summary.
- Frontend:
  - API helper `runElasticitySweep` and TypeScript types in `frontend/src/api/benchRuns.ts`.
  - Collapsed `<details className="bench-elasticity">` section titled `"Analisi di elasticità"` in `frontend/src/components/BenchRunsPanel.tsx` using the currently selected card, `inputs`, and `options` as baseline:
    - Parameter selector (`Parametro da variare`), `Fattore min` (`0.5`), `Fattore max` (`2.0`), `Punti` (`5`), and `"Calcola elasticità"` button.
    - Displays `min_factor_headline` / `max_factor_headline`, warning notice if any sweep points failed or were `not_usable`, and the ranked elasticity table (`Output`, `Base`, `Elasticità`, `A ×min`, `A ×max`, `Andamento`).
  - Static frontend test `frontend/tests/406-parameter-elasticity-sweep.mjs` added to the `build` chain in `frontend/package.json`.
- Browser walk: extend `e2e/bench_runs_walk.mjs` to open `"Analisi di elasticità"` on `BenchRunsPanel`, select `diameter` on `Perdita di carico in tubo`, click `"Calcola elasticità"`, verify the elasticity table and `pressure_drop` row render with zero console/page/HTTP errors.
- Update `backend/app/modules/engineering/module.toml` entrypoints, regenerate `docs/MODULES.md` and `frontend/src/api/generated` if contracts change, and add a PARK item in `docs/FUTURE_IMPROVEMENTS.md` for non-goals.

Out of scope (binding non-goals):
- Multi-parameter global sensitivity (Sobol/Morris/FAST) and process-flowsheet / dynamic-simulation elasticity sweeps: PARK in `docs/FUTURE_IMPROVEMENTS.md`.
- Persisting elasticity sweep runs to disk or SQLite (no schema migration, no new run artifacts).
- No AI/model calls, no GPU work, no new Python/npm dependency.

## Files likely touched

- `backend/app/modules/engineering/elasticity_sweep.py` (new), `backend/app/modules/engineering/module.toml`
- `backend/app/modules/engineering/operator_routes.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/tests/test_parameter_elasticity_sweep_406.py` (new), `backend/tests/test_hermes_knowledge_read_343.py`
- `frontend/src/api/benchRuns.ts`, `frontend/src/components/BenchRunsPanel.tsx`
- `frontend/tests/406-parameter-elasticity-sweep.mjs` (new), `frontend/package.json`
- `e2e/bench_runs_walk.mjs`
- `docs/FUTURE_IMPROVEMENTS.md`, `docs/MODULES.md` (regenerated), `frontend/src/api/generated` (regenerated if needed)

## Design constraints

- Strictly read-only, deterministic, offline, zero schema migrations, zero external dependencies.
- Zero new properties added to the `jarvis_knowledge_read` MCP input schema (reuse `node_ref`, `query`, `limit` so spec 368 local first-step token budget stays intact).
- Honest handling of invalid/out-of-range sweep points: points where the evaluator fails or returns `not_usable` are counted in `failed_point_count` and excluded from elasticity computation; never fabricate `NaN`/`inf` or silently use rejected outputs.
- Public core contains only generic engineering cards and terminology; zero private project names or data.

## Acceptance criteria

1. `POST /workspaces/{workspace_id}/engineering/bench/elasticity-sweep` on `fluids.pipe_pressure_drop` sweeping `velocity` (`min_factor=0.5`, `max_factor=2.0`, `num_points=5`) returns `pressure_drop` with `local_elasticity` near `+1.8`–`+2.0` (Darcy turbulent scaling), `reynolds_number` with `local_elasticity` near `+1.0`, `at_max_factor.ratio` near `2.0` for `reynolds_number`, and `elasticities` sorted by `abs(local_elasticity)` descending.
2. Sweeping `diameter` on `fluids.pipe_pressure_drop` reports negative elasticity for `pressure_drop` (around `-1.0` to `-1.2` at constant velocity, or strong negative scaling) and generates non-empty `min_factor_headline` and `max_factor_headline` with `×`/`÷` ratios; invalid `card_id`, unknown `sweep_parameter`, `min_factor >= 1.0`, `max_factor <= 1.0`, or zero baseline value return HTTP 422.
3. Out-of-validity sweep points (e.g. `fluids.pipe_pressure_drop` crossing into the transitional `2100 <= Re < 4000` zone where the card returns `not_usable`) are recorded in `points` with their verdict and counted in `failed_point_count` without crashing or polluting elasticities with rejected outputs.
4. `jarvis_knowledge_read(view="parameter_elasticity", ...)` lists sweepable cards when `node_ref` is omitted, and runs the deterministic elasticity sweep when `node_ref` and `query` are provided (including optional `;key=value` baseline overrides), without adding any new property to the `jarvis_knowledge_read` MCP schema.
5. Clean-profile browser walk (`e2e/bench_runs_walk.mjs`) reaches Runs from `/` via visible controls, opens `"Analisi di elasticità"`, runs a sweep, verifies the elasticity summary and ranked table render, and completes with zero console/page/HTTP errors.

## Risk

Medium (new read-only engineering module, workspace read route, Hermes read view reusing existing schema properties, and collapsed UI section on `BenchRunsPanel`; no schema migration, no security, egress or supervisor change). Requires CI green on the exact head, one coordinator severe diff review, and a passing exact-head clean-profile browser walk.
