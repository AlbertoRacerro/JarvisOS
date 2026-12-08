# 476 — Experiment plans: the measurement that decides, saved with its decision rule

Status: draft
Depends on: none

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

Nothing.

## What you will see

Dopo "Trova la misura" in Results c'è "Save as experiment plan": scrivo la decisione che l'esperimento informa, per ogni ipotesi cosa deciderei se i dati le danno ragione, e il protocollo; le misure scelte, con rumore e ripetizioni, restano salvate nel piano.
Quando ho i dati li incollo nel piano: vedo per ogni ipotesi lo scarto rispetto alle misure, quale ipotesi i dati sostengono e con quale margine, e la decisione che avevo scritto prima, oppure "non decisivo" se il margine non basta.

## Code facts checked at `c6b5a795`

- `backend/app/modules/process_stack/discriminating_experiment.py::rank` ranks measurement candidates (channel, time, per-run predicted values, `sigma`, `score`) for 2–6 succeeded runs, with pair separations, a `verdict`, `repeats_needed` and the thresholds `CLEAR_SCORE` (3σ) and `MIN_SEPARABLE_SCORE` (2σ).
- `backend/app/modules/process_stack/dynamic_routes.py::discriminate` reads each run through `backend/app/modules/process_stack/dynamic_jobs.py` (`status`, `read_manifest`, `read_full_channels`), refuses runs that did not succeed, and returns runs, units and the ranking without storing anything; `backend/app/modules/process_stack/dynamic_routes.py::residual_analysis_route` compares one channel of one run with measured rows (`MeasuredRow`: `t_s`, `value`, at most 20000) through `backend/app/modules/process_stack/residual_analysis.py::analyse` (bias, RMSE, MAE), also without storing.
- Dynamic runs live under the data root in `process_dynamic/{workspace_id}/{job_id}` (`dynamic_jobs.py::_workspace_root`, `_job_dir`), with ids checked by `_ID_RE`.
- `frontend/src/components/dynamic/RunResultsView.tsx` renders the discriminating section ("Trova la misura", run checkboxes and labels, noise inputs, candidate and pair tables) through `frontend/src/components/dynamic/dynamicApi.ts::discriminateHypotheses`.
- Offline tests for both analyses are `backend/tests/test_dynamic_discriminating_experiment.py` and `backend/tests/test_dynamic_residual_analysis.py`.

## Scope

In scope:

- **Plan record**, a JSON file per plan under `process_dynamic_plans/{workspace_id}/{draft_id}/{plan_id}.json` (a
  separate root, so a plan never shares a directory with run ids), written
  atomically, id checked like job ids. Fields: `id`, `draft_id`, `title` (1–120 characters), `decision` (what the
  experiment informs, 1–500 characters), `hypotheses` (2–6, each a succeeded run's `job_id`, the run's draft revision
  and card digests as returned by `discriminate`, a `label`, and `if_supported`, the decision that follows when the data
  supports it, 1–300 characters), `measurements` (1–8, each a channel, time `t_s`, noise `sigma` with its source
  `assumed` or `user`, the predicted value of every hypothesis and the separation score, copied from a ranking
  candidate), `repeats` per measurement (default `repeats_needed`, editable, 1–50), `protocol` (free text, at most 4000
  characters: where, how, sampling, handling), `created_at`, a `state` (`planned`, `data_attached`) and, once measured,
  `observations` and `evaluation`. Hypotheses, measurements, predictions and `if_supported` are frozen at creation;
  only `protocol`, `repeats` and `title` change while `state` is `planned`. Deleting a plan is allowed; plans are never
  edited after data is attached.
- **Create.** `POST /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/plans` takes the job ids, labels, noise, the chosen candidates (channel and `t_s`
  from a ranking) and the text fields; the server re-runs `discriminate` on the same runs and noise and copies
  predictions and scores from that result, so the plan never stores client-supplied predictions. A chosen point absent
  from the recomputed candidates is refused (`plan_point_unknown`). Other refusals: run not succeeded or not found,
  fewer than two or more than six hypotheses, a missing `if_supported`, a duplicate measurement point.
- **Attach data.** `POST .../dynamic/plans/{id}/observations` takes, per planned measurement, 1–50 measured values (the
  repeats) and an optional source note. The evaluation, a pure function in new
  `backend/app/modules/process_stack/experiment_plans.py`, computes per measurement the observed mean and standard
  error (the planned `sigma` divided by √n), per hypothesis the normalised distance `(mean − prediction) / standard
  error` and its sum of squares over all measurements, and ranks hypotheses by that sum. The supported hypothesis is the
  lowest; the plan is `decisive` when every other hypothesis is at least `CLEAR_SCORE`² higher and the supported one is
  within 2 standard errors at every measurement, otherwise `not_decisive` with the reason (`too_close`, or
  `no_hypothesis_fits` when even the best one misses). The result names the predeclared `if_supported` of the supported
  hypothesis only when decisive. Observations and evaluation are stored once; a second attach is refused
  (`plan_data_attached`).
- **Read.** List and read routes return plans of a draft, newest first, with their state and evaluation.
- **Staleness.** A plan whose hypothesis runs belong to an older draft revision than the head is shown with "draft
  changed since the plan" (from the stored revision), never silently re-evaluated.
- **View.** Under the candidate table, "Save as experiment plan" opens a form with title, decision, one "if
  supported" field per run, the checked candidate rows, repeats and protocol. An "Experiment plans" list in Results
  shows each plan with its hypotheses, measurements and rule; a planned plan has "Attach measurements" (a value box per
  measurement); an evaluated plan shows the per-hypothesis table, the verdict and, if decisive, the predeclared
  decision.

Out of scope (binding non-goals):

- Parameter fitting or calibration from the attached data (a later slice that uses the plan's observations).
- Sensor count and placement from spatial sensitivity, and the scale at which a risk appears; both need field or
  multi-scale models and follow later.
- Linking a plan's decision to project design variables or decisions (it becomes possible once spec 474 is built).
- Assistant writes of plans; the assistant may read them later through a read view.
- Changes to the ranking or residual algorithms.

## Files likely touched

- New `backend/app/modules/process_stack/experiment_plans.py` and its offline tests
- `backend/app/modules/process_stack/dynamic_routes.py` (plan routes), `backend/app/modules/process_stack/module.toml`
  (entrypoint `experiment_plans.py`)
- `frontend/src/components/dynamic/RunResultsView.tsx`, a new `frontend/src/components/dynamic/ExperimentPlans.tsx`,
  `frontend/src/components/dynamic/dynamicApi.ts`, a `.mjs` test added to the `build` chain in `frontend/package.json`
- `frontend/src/api/generated` and `docs/MODULES.md` regenerated through their scripts

## Design constraints

- Deterministic: the same plan and observations always give the same evaluation; no model call.
- Predictions in a plan come only from the server's recomputed ranking.
- No schema migration: plans are files under the data root.
- The decision text is the engineer's; Jarvis only reports which predeclared branch the data selects.
- Fixtures and tests use generic channel and unit names only.

## Acceptance criteria

1. Creating a plan from two succeeded fixture runs and two ranking candidates stores predictions and scores equal to
   the recomputed ranking; client-supplied predictions are ignored; each create refusal in Scope returns its code.
2. Text, repeats and protocol can be edited while planned; frozen fields cannot; editing after data is refused.
3. Observations equal to hypothesis A's predictions with the planned repeats give `decisive`, hypothesis A and A's
   `if_supported`; observations halfway between A and B give `not_decisive` with `too_close`; observations far from
   both give `no_hypothesis_fits`; a second attach is refused.
4. A plan made before a draft revision change reads with the "draft changed" marker and keeps its stored evaluation.
5. Plans of another workspace or draft are not readable through these routes.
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
