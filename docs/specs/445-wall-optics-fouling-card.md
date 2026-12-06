# 445 — WALL-OPTICS-FOULING-CARD-1: bench card for transparent wall transmittance, fouling loss, and cleaning recovery

Status: ready
Depends on: 315, 323, 329

## Goal

The engineering bench offers a card "Trasmissione ottica parete, sporcamento e pulizia" backed by a deterministic
evaluator `optics.wall_transmittance_fouling`. For a transparent photobioreactor wall exposed to culture medium and
illumination, given incident PAR irradiance `I_0`, virgin wall transmittance `T_0`, exposure duration `t`, exponential
fouling rate constant `k_f`, asymptotic fouled transmittance fraction `f_min = T_inf / T_0`, cleaning recovery fraction
`r_clean = (T_clean - T_fouled) / (T_0 - T_fouled)`, and minimum acceptable post-cleaning transmittance `T_min`, it
computes fouled transmittance (reusing `slab.wall_transmission_factor`), fouled absolute and relative transmission
losses, post-cleaning transmittance, permanent absolute and relative transmission losses, virgin / fouled /
post-cleaning delivered PAR, cleaning PAR recovery, and permanent PAR loss. A transparent wall-material optical
degradation and cleanability literature readiness case can then be walked end to end through the existing case walk
(`e2e/case_walk.mjs`).

## Why

Directives `L20261204085758-a3f4` and `L20261204090248-a369` (walk the remaining literature readiness cases; when a
case needs physics Jarvis does not have exposed, pause the walk, spec and implement the missing capability with 2–5
benchmark cases per `L20261204084828-204b` B7, then redo the walk). `backend/app/modules/bio_models/slab.py` (Spec 323)
already implements `wall_transmission_factor(elapsed_s, base_transmittance, fouling_rate_1_s, fouling_floor)`, while no
bench card currently exposes wall-material transmittance, fouling attenuation, post-cleaning recovery, and delivered
PAR sensitivity for direct comparison and readiness verification. Wrapping `slab.wall_transmission_factor` in a
screening bench card reuses existing Jarvis optics code and plugs directly into the bench card, readiness board,
verdict, and browser walk pipeline without new dependencies or schema changes.

## Code facts checked at `b7643b1a`

- `backend/app/modules/bio_models/slab.py::wall_transmission_factor` computes effective wall transmittance
  `base * (floor + (1 - floor) * exp(-rate * elapsed_s))` from `elapsed_s`, `base_transmittance`, `fouling_rate_1_s`,
  and `fouling_floor`.
- `backend/app/modules/process_stack/sidestream_co2.py::SidestreamCO2BalanceEvaluator` is the latest screening bench
  card pattern (Spec 444) using `evaluate_card`, `required_inputs`, `quantities`, `ValidityPoint`, and
  `EvaluationRefusal` from `backend/app/modules/process_stack/_common.py`.
- `backend/app/modules/engineering/bench_cards.py::CARDS` lists `BenchCard` entries (Italian title, formula, validity,
  source, typed `CardNumericField` inputs).
- `backend/app/modules/engineering/operator_service.py::evaluator_registry` registers evaluators by id.
- `frontend/src/components/BenchRunsPanel.tsx::EVALUATOR_NAMES` maps evaluator IDs to Italian display names;
  `frontend/tests/299-bench-runs-view.test.mjs` asserts those display names.
- Existing tests that enumerate registered evaluators/cards: `backend/tests/test_283_bench_agent_tools.py`,
  `backend/tests/test_correlation_cards_315.py`, `backend/tests/test_engineering_bench.py`.
- Benchmark standard format (`bench-standard-v1`): `scripts/benchmarks/agent_eval/sidestream_co2_cases_v1.json` and
  `backend/tests/test_sidestream_co2_card_444.py`.

## Scope

In scope:
- New module `backend/app/modules/process_stack/wall_optics.py` with `WallOpticsFoulingEvaluator`
  (`evaluator_id = "optics.wall_transmittance_fouling"`, `backend_kind = "specialist"`,
  `backend_name = "wall_optics"`, `fidelity = "screening"`, `required_checks = ("VALIDITY_RANGE", "FINITE_OUTPUTS")`).
- Required numeric inputs (all editable in the bench card form):
  - `incident_par` (`umol/(m**2*s)`, `> 0`, default `500.0`): incident PAR irradiance `I_0`
  - `virgin_transmittance` (`1`, `0 < T_0 <= 1`, default `0.92`): virgin wall PAR transmittance `T_0`
  - `exposure_days` (`d`, `>= 0`, default `70.0`): exposure duration `t`
  - `fouling_rate` (`1/d`, `>= 0`, default `0.037`): exponential fouling decay rate constant `k_f`
  - `fouling_floor` (`1`, `0 <= f_min <= 1`, default `0.50`): asymptotic fouled transmittance fraction `f_min = T_inf / T_0`
  - `cleaning_recovery_fraction` (`1`, `0 <= r_clean <= 1`, default `0.97`): fraction of fouling loss recovered by cleaning `r_clean`
  - `min_acceptable_transmittance` (`1`, `0 < T_min <= 1`, default `0.80`): minimum acceptable post-cleaning transmittance `T_min`
- Deterministic equations (reusing `slab.wall_transmission_factor`, with `SECONDS_PER_DAY = 86400.0`):
  - `elapsed_s = exposure_days * 86400.0`
  - `fouling_rate_1_s = fouling_rate / 86400.0`
  - `fouled_transmittance = wall_transmission_factor(elapsed_s=elapsed_s, base_transmittance=T_0, fouling_rate_1_s=fouling_rate_1_s, fouling_floor=f_min)` (`1`)
  - `fouled_transmission_loss = T_0 - fouled_transmittance` (`1`)
  - `fouled_relative_loss = fouled_transmission_loss / T_0` (`1`)
  - `post_cleaning_transmittance = fouled_transmittance + r_clean * fouled_transmission_loss` (`1`)
  - `permanent_transmission_loss = T_0 - post_cleaning_transmittance` (`1`)
  - `permanent_relative_loss = permanent_transmission_loss / T_0` (`1`)
  - `virgin_delivered_par = I_0 * T_0` (`umol/(m**2*s)`)
  - `fouled_delivered_par = I_0 * fouled_transmittance` (`umol/(m**2*s)`)
  - `post_cleaning_delivered_par = I_0 * post_cleaning_transmittance` (`umol/(m**2*s)`)
  - `cleaning_par_recovery = I_0 * (post_cleaning_transmittance - fouled_transmittance)` (`umol/(m**2*s)`)
  - `permanent_par_loss = I_0 * permanent_transmission_loss` (`umol/(m**2*s)`)
- Refusals: `incident_par <= 0`; `virgin_transmittance <= 0` or `> 1`; `exposure_days < 0`; `fouling_rate < 0`;
  `fouling_floor < 0` or `> 1`; `cleaning_recovery_fraction < 0` or `> 1`; `min_acceptable_transmittance <= 0` or `> 1`.
- Validity point: `ValidityPoint(min_acceptable_transmittance / post_cleaning_transmittance, 1.0, "1", ASSUMPTIONS_HINT)`
  (when `post_cleaning_transmittance == 0.0`, use `math.inf` or flag via `ValidityPoint`; actually if
  `post_cleaning_transmittance <= 0.0`, flag `VALIDITY_RANGE` cleanly without ZeroDivisionError, e.g.
  `ratio = min_acceptable_transmittance / post_cleaning_transmittance if post_cleaning_transmittance > 0.0 else 1e9`,
  so `FINITE_OUTPUTS` stays finite while `VALIDITY_RANGE` flags that post-cleaning transmittance is below `T_min`).
  Below-threshold post-cleaning transmittance is a design outcome reported by the validity point, not a refusal,
  matching `wall_oxygen.py` and `sidestream_co2.py`.
- Registration in `operator_service.py::evaluator_registry`, card in `bench_cards.py::CARDS` titled
  `"Trasmissione ottica parete, sporcamento e pulizia"`, and Italian label in
  `frontend/src/components/BenchRunsPanel.tsx::EVALUATOR_NAMES`.
- 3 generic cloud-safe `bench-standard-v1` benchmark cases in
  `scripts/benchmarks/agent_eval/wall_optics_cases_v1.json` (L2 fouled/cleaned transmittance and delivered PAR on a
  single polymer wall, L3 two-material comparison of permanent PAR loss after cleaning, L4 missing cleaning recovery
  fraction / stated-assumption trap aligned with directives 8bba and 9a60) plus offline verification test.

Out of scope (binding non-goals):
- Wavelength-resolved spectral integration (400–700 nm narrow bands), multi-year marine UV weathering kinetics, or
  surface-roughness / contact-angle mechanical modeling.
- New Python or frontend dependencies or database migrations.

## Files likely touched

- `backend/app/modules/process_stack/wall_optics.py` (new)
- `backend/app/modules/engineering/operator_service.py`
- `backend/app/modules/engineering/bench_cards.py`
- `frontend/src/components/BenchRunsPanel.tsx`
- `frontend/tests/299-bench-runs-view.test.mjs`
- `backend/tests/test_wall_optics_card_445.py` (new)
- `backend/tests/test_283_bench_agent_tools.py`, `backend/tests/test_correlation_cards_315.py`, `backend/tests/test_engineering_bench.py`
- `scripts/benchmarks/agent_eval/wall_optics_cases_v1.json` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Acceptance criteria

1. `bench_cards.CARDS` exposes `optics.wall_transmittance_fouling` with all 7 typed fields and Italian title.
2. Reference calculation matches `slab.wall_transmission_factor`, post-cleaning recovery, and delivered PAR within
   `1e-6` relative tolerance, converts alternative compatible units (e.g., `percent`, `h`, `1/s`, `mol/(m**2*s)`),
   handles zero-transmittance edge cases without `ZeroDivisionError` or non-finite outputs, and produces `usable` runs
   with `VALIDITY_RANGE` and `FINITE_OUTPUTS` passing when `post_cleaning_transmittance >= min_acceptable_transmittance`
   (and flags `VALIDITY_RANGE` when below without refusing).
3. Invalid/out-of-domain inputs return `EvaluationRefusal`.
4. Route test through `POST /workspaces/{id}/engineering/bench/runs` succeeds and `BenchRunsPanel.tsx` maps the
   evaluator ID to its Italian label (covered by `299-bench-runs-view.test.mjs`).
5. `scripts/benchmarks/agent_eval/wall_optics_cases_v1.json` passes `bench-standard-v1` schema and offline
   reference recomputation tests with zero private pack terms, and its L4 missing-data case aligns with directives
   8bba and 9a60.

## Required tests

- `backend/tests/test_wall_optics_card_445.py` covering criteria 1–5; existing card/bench/frontend tests stay green.

## Definition of done

Relevant backend tests, frontend build/tests, ruff, mypy ratchet, and repo gates green; spec status updated; browser
walk verified on the readiness case.
