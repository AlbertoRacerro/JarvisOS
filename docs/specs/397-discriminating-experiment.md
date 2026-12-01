# 397 — DISCRIMINATING-EXPERIMENT-1

Status: ready
Depends on: none

## Goal

Given two to six finished dynamic runs of the same draft, each standing for a competing hypothesis (a different
parameter set, model card or scenario), Jarvis computes deterministically which single measurement tells them apart
best: the channel and the time at which their predictions differ most relative to the stated measurement noise. It
says how clearly that measurement separates every pair, which pairs no single measurement can separate at that
noise, and how many repeats would be needed. "What should I measure first to know which model is right" then starts
from computed predictions, not a guess.

## Why

Directive L20261127191802-5834, item 25 (discriminating experiment: given competing hypotheses, compute what each
predicts and propose the measurement that tells them apart best; value of information). It pairs with spec 396
(residuals of one run against measurements): 396 says which term misses, 397 says which measurement would settle
between candidate fixes.

### Reuse check (invariants 1 and 3)

- Internal (finding L20261130220037-22c3): no hypothesis, candidate-measurement or experiment-ranking owner exists
  in `backend/app`. A hypothesis is therefore represented by what already exists: a succeeded dynamic run, whose
  identity already pins card, card revision and parameter-set digests. Running the model per hypothesis stays the
  existing run start; this slice only reads finished runs.
- Spec 396's `residual_analysis` interpolation (post-event row at duplicate times) and `dynamic_jobs` digest-verified
  reads are reused, not copied.
- External: GPdoemd (Gaussian-process surrogates for model discrimination) and MIDDoE (MBDoE-MD with T-optimality)
  optimise future experimental conditions by evaluating model callables and estimating parameters. Here the
  predictions are already computed series, so the criterion reduces to the classic divergence of predictions
  normalised by measurement noise (Hunter–Reiner / T-optimal style) over existing time points: a few NumPy lines.
  No dependency is adopted; optimising run conditions is out of scope.

## Code facts checked at `8cc3ba6d`

- `backend/app/modules/process_stack/dynamic_jobs.py::read_full_channels` returns every row of `t_s` and the named
  channels of a succeeded run after `_verify`, refusing a non-succeeded run with 409 and an unknown channel with 422.
- `backend/app/modules/process_stack/dynamic_jobs.py::read_start_epoch` reads `start_epoch` from the pinned
  `input.json`.
- `backend/app/modules/process_stack/dynamic_jobs.py::read_manifest` returns the verified manifest; its `channels`
  maps channel name to unit.
- `backend/app/modules/process_stack/dynamic_jobs.py::status` returns the job record, whose `identity` carries
  `scenario_id`, `draft_revision` and per-unit `card_refs` (`tag`, `card_id`, `card_revision`, `card_digest`,
  `parameter_set_digest`).
- `backend/app/modules/process_stack/residual_analysis.py::_interpolate` interpolates linearly and uses the last
  (post-event) row at a repeated model time.
- `backend/app/modules/process_stack/dynamic_routes.py::residual_analysis_route` is the pattern for a read-only
  analysis POST under `/workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic`.
- `frontend/src/components/dynamic/RunResultsView.tsx::ResidualSection` is the collapsed analysis section pattern;
  `frontend/src/components/dynamic/dynamicApi.ts::listDynamicRuns` lists the draft's runs.

## Scope

In scope:
- New pure module `backend/app/modules/process_stack/discriminating_experiment.py` with
  `rank(runs: list[dict], noise: dict[str, dict], default_rel: float) -> dict`, where each run gives `label`,
  `t_s` and its channel arrays:
  - Channels compared: those present in every run, except `t_s`. Time grid: the first run's `t_s` points inside the
    common span (latest start to earliest end), each run interpolated onto it with the reused `_interpolate`
    (moved to a shared place or imported; not duplicated). Fewer than 2 grid points in the common span is a refusal.
  - Noise per channel and time: `σ = sqrt(abs² + (rel · mean_i |y_i|)²)`, where `abs` and `rel` come from
    `noise[channel]` (either or both) and otherwise `rel = default_rel` with the channel marked `noise_assumed`.
    Points with σ = 0 or non-finite values are skipped.
  - Pair separation `d_ij(c, t) = |y_i − y_j| / σ`. Score of a candidate (c, t) = the minimum over all pairs (the
    hardest pair limits). For each channel, its best time is the argmax of the score (earliest on ties).
  - Output: `candidates` = the best time of each channel, sorted by score descending then channel name, top 10;
    each with `channel`, `t_s`, `elapsed_h`, `clock_h` (from the first run's `start_epoch` plus `utc_offset_hours`,
    modulo 24), each run's predicted value, σ, `noise_assumed`, and every pair's separation. `pairs` = for each pair
    its best channel and time and that separation, and `separable` when it reaches 2.
  - Verdict on the top candidate, deterministic: score ≥ 3 "clear", 2–3 "marginal", below 2 "not separable by one
    measurement"; `repeats_needed = ceil((3 / score)²)` when 0 < score < 3 (averaging n independent repeats divides σ
    by √n). Message, plain: "Measure <channel> at about <elapsed> h (clock <hh:mm>): the hypotheses differ there by
    at least <score>σ" or the not-separable wording naming the weakest pair. Thresholds are module constants with a
    one-line reason each.
  - Refusals with a plain reason, never an exception: fewer than 2 or more than 6 runs, no common channel, no
    common span, all candidates skipped.
- New route `POST /hypotheses/discriminate` in `dynamic_routes.py`, body
  `{ "runs": [{"job_id": str, "label": str?}], "noise": {channel: {"abs": float≥0?, "rel": float≥0?}},
  "default_rel": float = 0.05, "utc_offset_hours": float = 0 }` (2–6 distinct runs; `rel` and `default_rel` ≤ 1;
  offset within −14…14). It reads each run through `read_full_channels`, `read_manifest` and `status`, returns the
  ranking plus per run its label (default `scenario_id` and short job id), `scenario_id`, `draft_revision` and the
  units whose card or parameter-set digest differs from the first run (so the user sees what the hypotheses
  differ in), and each channel's unit. Non-succeeded runs 409, unknown runs 404, ranking refusals 422. It writes
  nothing.
- Frontend: in `RunResultsView.tsx`, a collapsed section "Esperimento discriminante" beside the residual section:
  checkboxes for the draft's other succeeded runs (from `listDynamicRuns`), an optional label per run, a default
  relative noise field in percent, an optional per-channel noise text area (`channel,abs[,rel]` per line) and a
  "Trova la misura" button. The result shows the message, the verdict and repeats, the candidate table (channel,
  time, each run's prediction, σ, score) and the pair table. A new `discriminateHypotheses` call in `dynamicApi.ts`;
  the contract is regenerated with `scripts/generate_frontend_contracts.py`.

Out of scope (binding non-goals):
- Starting runs, creating hypotheses from parameter overrides, or optimising scenario conditions (PARK: after a
  measured-data store and a sweep owner exist).
- Bayesian posterior or expected-information value, multi-measurement designs, measurement costs.
- A Hermes view (PARK, same as spec 396), schema changes and new dependencies.

## Files likely touched

- `backend/app/modules/process_stack/discriminating_experiment.py` (new), `residual_analysis.py` (only if
  `_interpolate` moves to a shared name)
- `backend/app/modules/process_stack/dynamic_routes.py`
- `backend/tests/test_dynamic_discriminating_experiment.py` (new)
- `frontend/src/components/dynamic/RunResultsView.tsx`, `dynamicApi.ts`, `dynamicLogic.ts`,
  `frontend/src/api/generated` (regenerated)
- `frontend/tests/173-process-dynamic.mjs`
- `e2e/process_dynamic_physics_walk.mjs`

## Design constraints

- Deterministic and offline; no model call. Same input gives byte-identical JSON.
- Read-only: every file under every run directory stays byte-identical. Reuse `_owned`/`_verify` through the
  existing readers; never bypass the artifact digest. Runs must belong to the path's draft.
- No paths in responses or messages. Numbers are rounded only for display.
- The message says what to measure and how clearly; it never says which hypothesis is true.

## Acceptance criteria

1. Two runs where one channel differs by a step of 5σ after t₀ and the others are equal: that channel is first, its
   time is ≥ t₀, score ≈ 5, verdict "clear", and the equal channels score 0.
2. Three runs where A and B differ only in channel X and B and C only in channel Y: no single channel separates
   all pairs (top score < 2, "not separable" naming a pair), while `pairs` gives X for A–B and Y for B–C as separable.
3. A top score of 1.5 gives "not separable" with `repeats_needed = 4`; a score of 2.5 gives "marginal" with 2.
4. Runs with different spans use only the common span; a channel missing from one run is not compared.
5. Absolute, relative and default noise combine as stated; channels using the default are marked `noise_assumed`.
6. One run, seven runs, a duplicate run, a run of another draft, a non-succeeded run or no common span give a plain
   refusal (422/404/409), never a 500.
7. The route leaves every file in every run directory byte-identical, and the response names the units whose
   parameter-set digest differs between runs.
8. In the browser, from a finished run's results, ticking a second finished run and pressing "Trova la misura"
   shows the message and the candidate table.

## Required tests

- `backend/tests/test_dynamic_discriminating_experiment.py`: unit tests of `rank` for criteria 1–5 on hand-built
  arrays, and route tests on a temporary data root for criteria 6–7 using runs produced by the existing dynamic job
  test helpers (two scenarios or parameter sets of one draft).
- `frontend/tests/173-process-dynamic.mjs`: section title, button and the noise-line parser.
- UI walk: extend `e2e/process_dynamic_physics_walk.mjs` to run two scenarios of the walk's draft that differ in one
  input, open one run's results, tick the other and assert the message and table. Attach the evidence directory.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, browser walk evidence attached, STATUS row moved to
`merged` with the PR link, the two PARK items recorded in `docs/FUTURE_IMPROVEMENTS.md`.
