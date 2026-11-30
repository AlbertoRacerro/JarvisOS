# 396 — DYNAMIC-RESIDUAL-ANALYSIS-1

Status: ready
Depends on: none

## Goal

Given a finished dynamic run and a set of measured values for one of its channels, Jarvis computes the residuals
(measured minus model) deterministically and says which input they follow: light (PAR), temperature, time of day
or elapsed time (drift). The result names the model term most likely at fault in plain words ("the model misses
when light is high: check the light response") and shows the numbers behind it, so a mismatch points to what to
fix instead of only "the curve is off".

## Why

Directive L20261127191802-5834, item 24 (residual analysis for data against model: code correlates residuals with
the inputs and with time, so "the model misses when light is high" points to the model term to fix). It is the
first deterministic piece of the data-against-model stage: fitting comes later and needs this diagnosis to choose
which term to fit.

### Reuse check (invariant 1)

- Searched `backend/app` for fitting, residual and measured-data code. `scipy.optimize` is used only for solving
  (`process_stack/carbonate.py`), `engineering/studies.py` runs design studies and Pareto fronts, and
  `bluecad/cfd_pipe/residuals.py` is solver convergence. No module stores measured data or compares it with a
  model trajectory. Spec 305 (`READINESS-COMPARE-1`) compares one computed scalar with one published value, not a
  series.
- The model side already exists: a dynamic run's series (`t_s`, `par`, `temperature`, per-unit channels) and its
  pinned input with `start_epoch`. This spec reads them; it adds no simulation.
- Rank correlation and binning need only NumPy, already a dependency. SciPy is present but not needed.
- Storing measured datasets is not reused because nothing exists; this slice takes the measured rows in the request
  and stores nothing (see Out of scope).

## Code facts checked at `ea051c59`

- `backend/app/modules/process_stack/dynamic_routes.py` mounts the router at
  `/workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic`; `GET /runs/{job_id}/series` calls
  `backend/app/modules/process_stack/dynamic_jobs.py::read_series`.
- `backend/app/modules/process_stack/dynamic_jobs.py::read_series` resolves the run with `_owned`, verifies the
  `series` artifact with `_verify` and loads it with `np.load(..., allow_pickle=False)`; channel names are the npz
  keys, `t_s` is elapsed seconds from the run start. It returns a strided subset capped by `MAX_SERIES_POINTS`.
- `backend/app/modules/process_stack/dynamic_jobs.py` writes the pinned snapshot payload to `input.json` in the run
  directory; that payload carries `start_epoch` (UTC seconds), set in
  `backend/app/modules/process_stack/dynamic_engine.py::prepare`.
- `backend/app/modules/process_stack/dynamic_engine.py::_result_series` always writes `t_s`, `par` and
  `temperature`, plus per-unit `<tag>_X`, `<tag>_N`, `<tag>_O2`, `<tag>_temperature` and optional carbon/thermal
  channels. Action events can produce two rows with the same `t_s` (`event_phase` -1/+1).
- `frontend/src/components/dynamic/RunResultsView.tsx` shows a finished run; `frontend/src/components/dynamic/dynamicApi.ts`
  holds the dynamic API calls; `frontend/tests/173-process-dynamic.mjs` is its static test.

## Scope

In scope:
- New pure module `backend/app/modules/process_stack/residual_analysis.py` with
  `analyse(model_t_s, model_values, measured_t_s, measured_values, drivers: dict[str, array], start_epoch: float,
  utc_offset_hours: float) -> dict`:
  - Model values are interpolated linearly onto the measured times. For duplicate model times (action events) the
    row after the event is used. Measured points outside the run's time span are dropped and counted.
  - Residual `r = measured − model`. Summary: `n_used`, `n_dropped_outside`, `n_dropped_nonfinite`, `bias` (mean
    r), `rmse`, `mae`, `relative_bias` (bias / mean |measured|, null when that mean is 0) and the lag-1
    autocorrelation of r in time order (null when n < 3).
  - Drivers, each interpolated onto the measured times the same way: `par`, `temperature`, `time_of_day_h`
    (from `start_epoch + t_s`, shifted by `utc_offset_hours`, modulo 24) and `elapsed_h`.
  - Per driver: Spearman rank correlation of r with the driver (average ranks for ties; NumPy only; null when the
    driver or r is constant), and the mean residual in three equal-count bins (low / middle / high) with each bin's
    driver range. `time_of_day_h` uses four fixed bins (0–6, 6–12, 12–18, 18–24) instead.
  - Finding rule, deterministic: a driver is `flagged` when n ≥ 8, |ρ| ≥ 0.4, and the spread between its highest
    and lowest bin means is ≥ 0.25 × rmse. Flagged drivers are listed by |ρ| descending. Each maps to a fixed hint:
    `par` → "light response", `temperature` → "temperature response", `time_of_day_h` → "day/night terms
    (respiration, photoinhibition recovery)", `elapsed_h` → "slow drift (fouling, adaptation, a missing loss term)".
    The message reads "The model misses when <driver> is <high|low>: check the <hint>", with high/low taken from
    the sign of the extreme bin's mean. When none is flagged and |bias| ≥ 0.25 × rmse, the message is a constant
    offset; otherwise "no structured residual found at this sample size".
  - Refusals with a plain reason (no exception escapes): fewer than 4 usable points, mismatched lengths, non-finite
    times, or an unknown channel.
- New route `POST /runs/{job_id}/residual-analysis` in `dynamic_routes.py` with body
  `{ "channel": str, "measured": [{"t_s": float, "value": float}, ...], "utc_offset_hours": float = 0 }`
  (at most 20 000 rows, `utc_offset_hours` within −14…14). It reads the full series of the channel, `t_s`, `par`
  and `temperature` and the run's `start_epoch` through `dynamic_jobs` (a new `read_full_channels` and
  `read_start_epoch` that reuse `_owned` and `_verify`), refuses runs that are not `succeeded` with 409, and returns
  the analysis. It writes nothing.
- Frontend: in `RunResultsView.tsx`, a collapsed section "Residui rispetto alle misure" with a channel select (the
  run's channels), a text area for pasted `t_s,value` rows (comma, semicolon or tab; header line optional), a UTC
  offset field and an "Analizza" button. The result shows the message, the summary numbers and one row per driver
  (ρ, the three or four bin means with their ranges, flagged or not). A new `analyseResiduals` call in
  `dynamicApi.ts`; the contract is regenerated with `scripts/generate_frontend_contracts.py`.

Out of scope (binding non-goals):
- Storing measured datasets, importing files from disk or sensors, unit conversion of measured values (the user
  supplies values in the channel's unit; the response repeats the unit when the manifest gives one).
- Parameter fitting, changing models, multi-channel or multi-run analysis.
- A Hermes view of the analysis (PARK: after a measured-data store exists).
- Schema changes and new dependencies.

## Files likely touched

- `backend/app/modules/process_stack/residual_analysis.py` (new)
- `backend/app/modules/process_stack/dynamic_jobs.py`, `backend/app/modules/process_stack/dynamic_routes.py`
- `backend/tests/test_dynamic_residual_analysis.py` (new)
- `frontend/src/components/dynamic/RunResultsView.tsx`, `frontend/src/components/dynamic/dynamicApi.ts`,
  `frontend/src/api/generated` (regenerated)
- `frontend/tests/173-process-dynamic.mjs`
- `e2e/process_dynamic_physics_walk.mjs` (reaches the Dynamic scenario editor and saves a scenario; does not run it today)

## Design constraints

- Deterministic and offline; no model call. Same input gives byte-identical JSON.
- Read-only: no file under the run directory changes. Reuse `_owned`/`_verify`; never bypass the artifact digest.
- No paths in responses or messages. Numbers are rounded only for display, not in the response.
- The finding rule's thresholds are module constants with a one-line reason each; they are a screening aid, and the
  message says "check", never "the model is wrong".

## Acceptance criteria

1. Synthetic run where measured = model + k·(PAR − mean PAR): `par` is flagged with ρ > 0.9 and the message names
   the light response and "high" when k > 0.
2. Measured = model + c·elapsed: `elapsed_h` is flagged with drift wording; `par` is not flagged when PAR is
   uncorrelated with time in the fixture.
3. Measured = model + constant: no driver flagged; the message reports a constant offset with the bias.
4. Measured = model + small white noise: no driver flagged and the message says no structured residual was found.
5. Points outside the run span are dropped and counted; duplicate model times use the post-event row.
6. Fewer than 4 points, an unknown channel or a non-succeeded run give a plain refusal (422/409), never a 500.
7. The route leaves every file in the run directory byte-identical.
8. In the browser, pasting rows into a finished run's residual section and pressing "Analizza" shows the message
   and the driver table.

## Required tests

- `backend/tests/test_dynamic_residual_analysis.py`: unit tests of `analyse` for criteria 1–5 with hand-built arrays
  (fixed seed for noise), and route tests on a temporary data root for criteria 6–7 using a run produced by the
  existing dynamic job test helpers.
- `frontend/tests/173-process-dynamic.mjs`: the section title, the button and the paste parser (comma, semicolon,
  tab, optional header).
- UI walk: extend `e2e/process_dynamic_physics_walk.mjs`, which today stops after saving a scenario, to start that
  scenario from the visible controls, wait for the run to finish, open its results and paste rows built from that
  run's own series plus a PAR-proportional offset, and assert the light-response message. Attach the evidence
  directory to the PR.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, browser walk evidence attached, STATUS row moved to
`merged` with the PR link, the Hermes view recorded as a PARK item in `docs/FUTURE_IMPROVEMENTS.md`.
