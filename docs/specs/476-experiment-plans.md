# 476 — Experiment plans: the measurement that decides, saved with its decision rule

Status: cancelled
Depends on: none

## Maintainer direction (2026-12-09)

Cancelled. The maintainer does not need a saved experiment-plan record or deterministic reading of measurements against
a predeclared rule; that happens in chat. The existing discriminating-measurement ranking stays as it is. The planning
need is replaced by a generic blocker-coverage view inside the project design map (Spec 474), registered as Spec 479.

## Goal

From competing dynamic runs (each one a hypothesis about how the process behaves), the engineer saves an experiment
plan: the decision the experiment informs, the hypotheses, the measurements chosen from the existing discriminating
ranking with their noise and repeats, a protocol, and, written before any data exists, which decision follows from
each hypothesis. When measurements arrive, they are attached to the plan and compared with every hypothesis at the
planned points; the plan then shows which hypothesis the data supports, by how much, and the decision that the
predeclared rule gives. Nothing is fitted, and the model never chooses the outcome.

## Why

The model exists to design the prototype and its experiments. Jarvis already ranks the measurement that best
separates competing runs, estimates the repeats needed and computes residuals against measured values, but each
result vanishes when the screen closes and none is tied to the decision it was for. The same need recurs for every
experiment: prototype instrumentation, bench tests of a component effect, material or ageing tests, a comparison of
two kinetic assumptions, a check of a heat-transfer correlation. A saved plan with a predeclared rule turns the
existing analyses into a record of "what we measure, why, and what we do with each result", and protects against
reading the result into the data after the fact.

## Removes or replaces

The existing on-screen ranking and residual analysis remain the calculation sources. The plan adds a persistent
decision record; it replaces no working screen or calculation.

## What you will see

Dalla schermata Results, dopo "Trova la misura", apro "Save as experiment plan" e salvo la decisione, le ipotesi, le misure e il protocollo.
Dalla lista "Experiment plans" apro il piano e inserisco i valori raccolti in "Attach measurements".
Vedo lo scarto di ogni ipotesi, il margine e la decisione predefinita, oppure "non decisivo" quando i dati non bastano.

## Code facts checked at `c6b5a795`

- `backend/app/modules/process_stack/discriminating_experiment.py::rank` takes 2–6 runs, a per-channel noise mapping
  (`abs`, `rel`) and `default_rel`; it keeps **one** best point per common channel (the first maximum of the minimum
  pair separation on the first run's time grid inside the common span) and returns the top 10 channels as
  `candidates` (channel, `t_s`, per-run `values`, `sigma`, `noise_assumed`, `score`, `pairs`), plus `pairs`, a
  `verdict` and a single `repeats_needed` for the top candidate only (`None` when its score is at least `CLEAR_SCORE`,
  3σ; `MIN_SEPARABLE_SCORE` is 2σ). `score` is the minimum separation over all run pairs. The grid and the clock hour
  depend on the run order and on `utc_offset_hours`.
- `backend/app/modules/process_stack/dynamic_routes.py::discriminate` reads each run through
  `backend/app/modules/process_stack/dynamic_jobs.py` (`status`, `read_manifest`, `read_full_channels`,
  `read_start_epoch`), refuses runs that did not succeed (`RUN_NOT_SUCCEEDED`, 409), and returns per run only
  `job_id`, `label`, `scenario_id`, `draft_revision` and `differing_units` (it pops `card_refs`), plus `units` and the
  ranking, without storing anything. Errors are raised as `HTTPException` with `{"code", "message"}`
  (`backend/app/modules/process_stack/dynamic_routes.py::_error`).
- A run's `identity` in its `job.json` (`dynamic_jobs.py`, written at start) holds `draft_revision`,
  `content_digest`, `snapshot_digest` and `card_refs` (card id, revision, digest, parameter-set digest per unit).
  `backend/app/modules/process_stack/dynamic_jobs.py::_current` compares the stored `content_digest` with `draft.current_digest` and returns False when
  the draft or workspace no longer exists.
- Dynamic runs live under the data root in `process_dynamic/{workspace_id}/{job_id}`; `backend/app/modules/process_stack/dynamic_jobs.py::_workspace_root`
  checks the workspace id with `_ID_RE` and validates the workspace through `draft.drafts_root`; job writes are
  serialised by the module `_lock` (`threading.RLock`).
- `backend/app/modules/process_stack/dynamic_routes.py::residual_analysis_route` compares one channel of one run with measured rows through
  `backend/app/modules/process_stack/residual_analysis.py::analyse`, without storing.
- `frontend/src/components/dynamic/RunResultsView.tsx` renders the discriminating section ("Trova la misura", run
  checkboxes and labels, noise inputs, candidate and pair tables) through
  `frontend/src/components/dynamic/dynamicApi.ts::discriminateHypotheses`.
- Offline tests for both analyses are `backend/tests/test_dynamic_discriminating_experiment.py` and
  `backend/tests/test_dynamic_residual_analysis.py`.

## Scope

In scope:

- **Plan record**, a JSON file per plan under `process_dynamic_plans/{workspace_id}/{draft_id}/{plan_id}.json`, a
  separate root so a plan never shares a directory with run ids. The workspace is validated as in
  `dynamic_jobs._workspace_root`, `draft_id` and `plan_id` are checked with the same `_ID_RE` (and never `.` or `..`),
  `plan_id` is a server-generated uuid, and every read checks that the stored `workspace_id` and `draft_id` match the
  route. Writes are atomic and serialised by a module lock, so the state check and the write of an edit, attach or
  delete happen under the lock. Caps: 200 plans per draft (`plan_limit`), 256 KiB per plan file.
- **Fields.** `id`, `workspace_id`, `draft_id`, `title` (1–120 characters), `decision` (what the experiment informs,
  1–500), `inputs` (the ranking inputs as used: job ids in order, labels, noise mapping, `default_rel`,
  `utc_offset_hours`), `hypotheses` (2–6, in input order; each a succeeded run's `job_id`, `label`, `if_supported`
  1–300 characters, and from the run's `identity` read through `dynamic_jobs.status`: `draft_revision`,
  `content_digest`, `snapshot_digest` and the card and parameter-set digests per unit), `measurements` (1–8, each
  copied from one ranking candidate: `channel`, `t_s`, `sigma`, `noise_assumed` shown as noise source `assumed` or
  `user`, the predicted value per hypothesis, `score`, and `repeats`), `protocol` (at most 4000 characters: where,
  how, sampling, handling), `created_at`, `updated_at`, `state` (`planned` or `data_attached`) and, once measured,
  `observations` and `evaluation`.
- **Measurements are ranking candidates, one per channel.** The engineer chooses channels among the returned
  candidates; the time is the candidate's `t_s`, never chosen freely. The default `repeats` per measurement comes from
  that candidate's own score: 1 when `score ≥ CLEAR_SCORE`, otherwise `ceil((CLEAR_SCORE / score)²)`, capped at 50
  (and 50 when the score is not positive). Because `score` is the weakest pair, with more than two hypotheses the
  default can be high even when most pairs separate well; the plan shows the per-pair separations copied from the
  candidate so the engineer can see why.
- **Create.** `POST /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/plans` takes the job ids, labels,
  noise, `default_rel`, `utc_offset_hours`, the chosen channels, optional repeats per channel and the text fields. The
  server re-runs the same ranking path as `discriminate` on those inputs in that order and copies `t_s`, predictions,
  `sigma` and scores from the recomputed candidates; client-supplied predictions or times are never stored. Refusal
  codes (all `{"code", "message"}`): `workspace_not_found`, `draft_not_found`, `job_not_found`, `RUN_NOT_SUCCEEDED`,
  the ranking's own codes (`TOO_FEW_RUNS`, `TOO_MANY_RUNS`, `INVALID_NOISE`, …), `plan_channel_unknown` (a chosen
  channel not among the recomputed candidates), `plan_channel_duplicate`, `plan_too_many_measurements`,
  `plan_if_supported_missing` (one per hypothesis, non-empty), `plan_invalid_text` (length limits),
  `plan_invalid_repeats` (outside 1–50), `plan_limit`.
- **Edit.** `PATCH .../dynamic/plans/{plan_id}` changes only `title`, `protocol` and per-measurement `repeats` while
  `state` is `planned`. Hypotheses, `if_supported`, measurements, predictions, noise and `decision` are frozen at
  creation; a different noise or set of runs is a new plan. Refusals: `plan_not_found`, `plan_frozen_field`,
  `plan_data_attached`, the text and repeats codes above.
- **Delete.** `DELETE .../dynamic/plans/{plan_id}` removes a `planned` plan. A plan with data attached is evidence and
  is refused (`plan_data_attached`); there is no override in this slice.
- **Attach data.** `POST .../dynamic/plans/{plan_id}/observations` takes, for every planned measurement and no other,
  1–50 finite measured values and an optional source note (at most 500 characters). Missing, extra or non-finite
  values are refused (`plan_observations_invalid`); a second attach is refused (`plan_data_attached`). The measurement
  time is the planned `t_s`; an actual sampling time is not recorded in this slice and the view says so.
- **Evaluation**, a pure function in new `backend/app/modules/process_stack/experiment_plans.py`, stored once with the
  observations. Per measurement: observed mean, the actual count `n` of attached values, and standard error
  `sigma / √n` with the planned `sigma`. Per hypothesis: the normalised distance `z = (mean − prediction) / standard
  error` at each measurement and `SS`, the sum of `z²` over measurements. Rules, in this order:
  1. **Fit.** A hypothesis fits when `|z| ≤ 3` at every measurement (a documented fixed threshold; with `m`
     measurements a correct model still fails it with probability about `1 − 0.9973^m`, which the view states). When
     no hypothesis fits, the verdict is `not_decisive` with reason `no_hypothesis_fits`; this takes precedence.
  2. **Supported.** Among fitting hypotheses, the lowest `SS`, ties broken by hypothesis order. The margin is the
     runner-up's `SS` minus the supported one's, over all other hypotheses (fitting or not).
  3. **Decisive** when the margin is at least `CLEAR_SCORE²` (9), a fixed heuristic that matches a 3σ single-measurement
     separation and is documented as a heuristic, not as a significance test; otherwise `not_decisive` with reason
     `too_close` (exact ties included).
  4. The result names the supported hypothesis's predeclared `if_supported` only when decisive.
  Warnings, which never change the verdict: `scatter_above_sigma` when `n ≥ 2` and the sample standard deviation
  exceeds twice the planned `sigma`, because the noise is an assumption; `noise_assumed` when any measurement's noise
  was the default. The view states that model error beyond `sigma` is not modelled.
- **Read.** List (newest first) and read routes return the plans of a draft with their state and evaluation. Read and
  evaluation use only the plan file; they never open the runs, which may since have changed or been deleted.
- **Staleness.** At read time each hypothesis carries `current`: its stored `content_digest` compared with
  `draft.current_digest`, False when the draft no longer exists; reading still works then. A plan with any
  non-current hypothesis shows "draft changed since the plan" naming those hypotheses; a plan whose runs came from
  different draft revisions shows that too. Nothing is re-evaluated.
- **View.** Under the candidate table, "Save as experiment plan" opens a form with title, decision, one "if supported"
  field per run, a checkbox per candidate row, repeats with their default, and protocol. An "Experiment plans" list in
  Results shows each plan with its hypotheses, measurements (with noise and its source), rule and staleness; a planned
  plan has "Attach measurements" (a value box per measurement) and delete; an evaluated plan shows the per-hypothesis
  table (`z` per measurement, `SS`, fits), the verdict with its reason, warnings and, if decisive, the predeclared
  decision.

Out of scope (binding non-goals):

- Parameter fitting or calibration from the attached data (a later slice that uses the plan's observations).
- Sensor count and placement from spatial sensitivity, and the scale at which a risk appears; both need field or
  multi-scale models and follow later.
- Free choice of measurement times, or several times per channel (needs a change to the ranking).
- Linking a plan's decision to project design variables or decisions (it becomes possible once spec 474 is built).
- Assistant writes of plans; the assistant may read them later through a read view.
- Changes to the ranking or residual algorithms.

## Files likely touched

- New `backend/app/modules/process_stack/experiment_plans.py` (store and evaluation) and its offline tests
- `backend/app/modules/process_stack/dynamic_routes.py` (plan routes; the ranking-input assembly of `discriminate`
  factored so create reuses it), `backend/app/modules/process_stack/module.toml` (entrypoint `experiment_plans.py`)
- `frontend/src/components/dynamic/RunResultsView.tsx`, a new `frontend/src/components/dynamic/ExperimentPlans.tsx`,
  `frontend/src/components/dynamic/dynamicApi.ts`, a `.mjs` test added to the `build` chain in `frontend/package.json`
- `frontend/src/api/generated` and `docs/MODULES.md` regenerated through their scripts; the registry row in
  `docs/specs/STATUS.md` (gates `scripts/check_spec_status.py`, `scripts/generate_frontend_contracts.py --check`)

## Design constraints

- Deterministic: the same plan and observations always give the same evaluation; no model call.
- Predictions and times in a plan come only from the server's recomputed ranking.
- No schema migration: plans are files under the data root.
- The decision text is the engineer's; Jarvis only reports which predeclared branch the data selects.
- The external-tool settings rule does not apply (no external tool); the noise behind every measurement and its source
  are shown, and changing them means a new plan, so a stored prediction never silently changes.
- New UI labels are fixed literals asserted by the `.mjs` test. Fixtures and tests use generic channel and unit names.

## Acceptance criteria

1. Creating a plan from two succeeded fixture runs and two candidate channels stores `t_s`, predictions, `sigma` and
   scores equal to the recomputed ranking, the run identities from `job.json` and the ranking inputs; client-supplied
   predictions are ignored; default repeats follow the per-candidate rule (score ≥ 3 gives 1, score 1.5 gives 4, score
   0.1 gives 50); each create refusal code in Scope is returned by a test.
2. `title`, `protocol` and `repeats` can be patched while planned; a frozen field returns `plan_frozen_field`; patching
   or deleting after data is attached returns `plan_data_attached`; deleting a planned plan removes it.
3. Evaluation: observations equal to hypothesis A's predictions give `decisive`, A and A's `if_supported`; a margin of
   exactly 9 is decisive and one just under 9 is `too_close`; an exact tie is `too_close` with the earlier hypothesis
   supported; observations far from all hypotheses give `no_hypothesis_fits` even when one `SS` is far below the
   others; standard errors use the actual count of values; `scatter_above_sigma` appears when the sample scatter
   exceeds twice `sigma`; missing, extra or non-finite observations and a second attach are refused.
4. After the draft content changes, a plan reads with `current: false` on its hypotheses and the "draft changed"
   marker and keeps its stored evaluation; after the draft is deleted the plan is still readable through the read route.
5. Plans of another workspace or draft, and traversal-shaped ids (`..`, `a/b`, empty), return not found; two
   concurrent attaches on one plan give one success and one `plan_data_attached`.
6. From a clean browser profile at `/`, visible controls lead to a dynamic run's Results, "Trova la misura", "Save as
   experiment plan", then "Attach measurements" with values, and show the verdict; the walk records evidence.

## Required tests

- Offline backend tests for acceptance criteria 1–5.
- Frontend `.mjs` test for the plan form, list and verdict labels.
- The `e2e/` browser walk for criterion 6, with its evidence directory, before maintainer review.

## Definition of done

Risk is medium (feature code with tests, files under the data root, no migration): acceptance criteria and offline
tests pass on the implementation head; exact-head CI and the browser walk pass; one severe review of the diff is
addressed; the registry row is updated and the follow-ons (calibration from plan data, sensor placement and
scale-of-risk, links to the project design map, assistant read view) are reported.
