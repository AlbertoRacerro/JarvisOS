# 402 — RUNTIME-ESTIMATOR-1

Status: in_review
Depends on: none

## Goal

Predict solver wall-clock runtime deterministically from completed past runs in the workspace (scaled by mesh/problem
size and grouped by solver kind and physics regime), returning a point estimate, range, human-readable duration, and
scheduling hint (`interactive`, `short_background`, `overnight`) for plans, UI, and Hermes.

## Why

Directive L20261127191802-5834, item 32 (Runtime estimator: predicts solver run time from past runs — mesh size,
physics — for plans, overnight scheduling and "this takes 2 h"). Helps the engineer and Jarvis decide whether to run a
CFD, FEM, or dynamic simulation interactively or schedule it in the background, without GPU usage or ML dependencies.

### Reuse check (invariants 1 and 3)

- `backend/app/modules/flowsheet/freshness.py::_calculate_estimated_rerun_seconds` already computes a coarse median
  rerun duration from `runner_jobs` and `simulation_runs` timestamps, but ignores solver kind, physics regime, mesh
  size, CFD `run.json` records, and dynamic `job.json` records.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py` already persists finished CFD run records (`cfd_runs/<ws>/<comp>/<run>/run.json`)
  with `state`, `regime`, `started_at`, `finished_at`, and `measurement.cells` / `contract.mesh.cell_count`.
- `backend/app/modules/process_stack/dynamic_jobs.py` already persists succeeded dynamic runs (`process_dynamic/<ws>/<job>/job.json`
  and `input.json`) with `status`, `started_at`, `finished_at`, `start_epoch`, `end_epoch`, `units`, and scenario
  `thermal_mode` / `carbon_mode`.
- `backend/app/modules/engineering/operator_routes.py::router` already hosts workspace engineering read routes under
  `/workspaces/{workspace_id}/engineering`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` already hosts read-only engineering views
  under the cloud IP boundary.
- External: ordinary least squares in log-log space over positive `(size, duration)` pairs with median fallback is ~40
  lines of standard-library `math`/`statistics`; no external library is needed.

## Code facts checked at `388b8c76`

- `backend/app/modules/flowsheet/freshness.py::_calculate_estimated_rerun_seconds` reads `runner_jobs` and
  `simulation_runs` timestamps (`started_at`, `completed_at`, `created_at`).
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::list_runs` reads CFD run records from `cfd_runs` under the data
  root.
- `backend/app/modules/process_stack/dynamic_jobs.py::list_jobs` reads dynamic run records from `process_dynamic` under
  the data root.
- `backend/app/modules/engineering/operator_routes.py::router` has prefix `/workspaces/{workspace_id}/engineering`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` registers read-only views for
  `jarvis_knowledge_read`.
- `frontend/src/pages/RunsWorkbench.tsx` renders `<BenchRunsPanel workspaceId={workspaceId} />` on the Runs screen.

## Scope

In scope:
- New pure + read-only module `backend/app/modules/engineering/runtime_estimator.py`:
  - `RuntimeSample` dataclass: `duration_s: float`, `size: float | None`, `solver_kind: str`, `physics_key: str`,
    `run_id: str`.
  - Supported `solver_kind` values: `"cfd"`, `"dynamic"`, `"fem"`, `"runner"`.
  - Pure `format_duration(seconds: float) -> str`: `"< 1 s"` (`< 1`), `"~N s"` (`< 90`), `"~N.N min"` (`< 5400`),
    `"~N.N h"` (`>= 5400`).
  - Pure `scheduling_hint(seconds: float) -> str`: `"interactive"` (`<= 60 s`), `"short_background"` (`<= 900 s`),
    `"overnight"` (`> 900 s`).
  - Pure `fit_and_predict(samples: list[RuntimeSample], *, target_size: float | None = None) -> dict[str, Any]`:
    - Filters to finite `duration_s > 0`.
    - When no valid samples exist: returns `{status: "insufficient_data", sample_count: 0, method: "none",
      estimated_seconds: None, low_seconds: None, high_seconds: None, formatted: None, scheduling_hint: None,
      extrapolated: False, exponent: None, message: "No completed past runs for this solver/physics yet"}`.
    - When `target_size` is provided (`> 0`):
      - Sized samples = samples with finite `size is not None and size > 0`.
      - If `len(sized) >= 3` and at least 2 distinct sizes exist: log-log OLS `log(t) = a + b * log(N)`, clamping
        exponent `b` to `[0.2, 3.0]` (recomputing `a = mean(log_t) - b * mean(log_n)` when clamped). Point estimate
        `t_hat = exp(a + b * log(target_size))`. Band `[t_hat / spread, t_hat * spread]` where `spread = max(1.2, exp(rms_residual))`
        capped at `5.0`. `method = "power_law_scaling"`, `extrapolated = target_size < min_size or target_size > max_size`.
      - Else if `len(sized) >= 1`: linear scaling `rate = median(t_i / N_i)`, `t_hat = rate * target_size`,
        `method = "linear_scaling"`, `extrapolated = target_size < min_size or target_size > max_size`.
      - Else: falls back to unsized `median`.
    - When `target_size` is omitted or no sized samples exist:
      - `t_hat = median(durations)`, band `[p25, p75]` (or `[t_hat * 0.8, t_hat * 1.2]` for `n == 1`), `method = "median"`.
    - Produces plain-language `message` (e.g., `"Estimated ~2.1 h (overnight) from 4 past cfd runs via power-law scaling (extrapolated beyond observed sizes)"`).
  - Read-only `collect_samples(connection: sqlite3.Connection, workspace_id: str, solver_kind: str, *, physics_key: str | None = None) -> list[RuntimeSample]`:
    - `"cfd"`: reads finished `run.json` under `build_paths().data_root / "cfd_runs" / workspace_id / "*" / "*" / "run.json"`
      (optional `physics_key` matches `regime`; `size` from `measurement.cells` or `contract.mesh.cell_count`).
    - `"dynamic"`: reads succeeded `job.json` (+ `input.json`) under `build_paths().data_root / "process_dynamic" / workspace_id / "*" / "job.json"`
      (`physics_key` = `f"{thermal_mode}_{carbon_mode}"`; `size` = simulated hours × unit count when positive).
    - `"fem"` / `"runner"`: reads completed rows from `runner_jobs` joined with `simulation_runs` for `workspace_id`
      (for `"fem"`, restricts to `runner_type` containing `"fem"` or `"calculix"`; extracts optional numeric `size`
      from `output_payload`/`input_payload` keys `node_count`, `element_count`, `cell_count`, `dof_count`).
  - `estimate_runtime(connection: sqlite3.Connection, workspace_id: str, solver_kind: str, *, physics_key: str | None = None, target_size: float | None = None) -> dict[str, Any]`:
    - Path-free deterministic JSON response.
- Route `GET /workspaces/{workspace_id}/engineering/runtime-estimate` on
  `backend/app/modules/engineering/operator_routes.py` accepting `solver_kind: Literal["cfd", "dynamic", "fem", "runner"]`,
  `physics_key: str | None = None`, `target_size: float | None = Query(default=None, gt=0)`.
- Hermes: view `"runtime_estimate"` in `jarvis_knowledge_read` (`workspace_id`, `solver_kind`, optional `physics_key`,
  optional `target_size`) in `knowledge_read_tool.py` and `broker_mcp.py`, respecting existing cloud IP boundary and
  scrubbing.
- Frontend:
  - Collapsed `<details className="runtime-estimator" data-runtime-estimator><summary>Stima tempi di calcolo</summary>`
    component `frontend/src/components/RuntimeEstimatorPanel.tsx` rendered inside `frontend/src/pages/RunsWorkbench.tsx`:
    - Select `Tipo risolutore` (`cfd`, `dynamic`, `fem`, `runner`), optional `Regime / fisica`, optional `Dimensione (celle / ore×unità)`,
      and `"Stima tempo"` button (fetches only on click, never on mount).
    - Renders `<p data-runtime-estimate-message>`, formatted duration, range, scheduling hint badge (`Interattivo`,
      `In background`, `Notturno`), sample count, and extrapolation notice when `extrapolated` is true.
  - Static test `frontend/tests/402-runtime-estimator.mjs` added to `frontend/package.json` build chain.
  - Browser walk: extend `e2e/bench_runs_walk.mjs` with a step opening `"Stima tempi di calcolo"`, clicking `"Stima tempo"`,
    and verifying the estimate response renders with zero console/page/HTTP errors.

Out of scope (binding non-goals):
- Automatic job scheduling / overnight queue execution or hardware-profile cross-machine calibration: PARK in
  `docs/FUTURE_IMPROVEMENTS.md`.
- Schema migrations, ML models, GPU work, or new dependencies.

## Files likely touched

- `backend/app/modules/engineering/runtime_estimator.py` (new)
- `backend/app/modules/engineering/operator_routes.py`, `backend/app/modules/engineering/module.toml`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`,
  `backend/tests/test_hermes_knowledge_read_343.py`
- `backend/tests/test_runtime_estimator.py` (new)
- `frontend/src/components/RuntimeEstimatorPanel.tsx` (new), `frontend/src/pages/RunsWorkbench.tsx`,
  `frontend/tests/402-runtime-estimator.mjs` (new), `frontend/package.json`
- `e2e/bench_runs_walk.mjs`; `docs/FUTURE_IMPROVEMENTS.md` (PARK item); `docs/MODULES.md` (regenerated)

## Design constraints

- Strictly read-only, deterministic, offline; no model call, no schema migration, no new dependency.
- Same database and data-root state produces byte-identical JSON.
- No filesystem paths in API or Hermes responses.
- UI section is reachable from `/` via visible controls only and fetches only when the user clicks `"Stima tempo"`.

## Acceptance criteria

1. Given 4 synthetic CFD runs following `t = 0.001 * N^1.5` (e.g. `N = 1000, 4000, 16000, 64000`), `fit_and_predict`
   with `target_size = 25000` uses `method = "power_law_scaling"`, recovers `exponent` within `0.05` of `1.5`, predicts
   `estimated_seconds` within `5%` of exact, and sets `extrapolated = false`; for `target_size = 200000`,
   `extrapolated = true`.
2. Given 1-2 sized samples, `fit_and_predict` uses `method = "linear_scaling"`; given unsized samples, `method = "median"`;
   given 0 samples, `status = "insufficient_data"` and `estimated_seconds = None`.
3. `scheduling_hint` returns `"interactive"` (`<= 60 s`), `"short_background"` (`61..900 s`), and `"overnight"` (`> 900 s`);
   `format_duration` formats seconds, minutes, and hours cleanly.
4. `collect_samples` reads completed runs from CFD `run.json`, dynamic `job.json`, and SQLite `runner_jobs`/`simulation_runs`,
   ignoring failed/running/non-positive-duration records and filtering by `physics_key` when given.
5. `GET /workspaces/{workspace_id}/engineering/runtime-estimate` returns 200 with the estimate payload (and 422 on
   invalid `solver_kind` or `target_size <= 0`).
6. `jarvis_knowledge_read(view="runtime_estimate", workspace_id=..., solver_kind=...)` returns the scrubbed payload
   gated by the cloud IP boundary.
7. Clean-profile browser walk `e2e/bench_runs_walk.mjs` reaches `"Stima tempi di calcolo"` from `/` via visible
   controls, clicks `"Stima tempo"`, and verifies `[data-runtime-estimate-message]` renders with zero console/page/HTTP
   errors.

## Risk

Medium (new read-only engineering estimator, API route, Hermes read view, and Runs UI section; no migrations, no
security/egress/supervisor mutation). Requires CI green on exact head, one coordinator severe diff review, and a
passing exact-head clean-profile browser walk.
