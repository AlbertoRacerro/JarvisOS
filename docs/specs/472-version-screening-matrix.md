# 472 — Version screening matrix: technical checks first, cost only as tie-break

Status: planned
Depends on: none

## Maintainer direction (2026-12-09)

The maintainer rejected acceptable limits and equivalence bands: they are not known in advance. The comparison
shows the options with their numbers, ranked by the primary KPI (productivity), with cost next to it in its own column.
This replaces "cost only as a tie-break". Back to `planned` for a rewrite of goal, scope and acceptance.

## Goal

The existing comparison of a Design project's versions becomes a screening matrix. Each chosen criterion may carry an
acceptable limit and an equivalence band. Versions are first checked against the limits: a version that violates a limit
is screened out with the criterion and by how much, and a missing value is `unknown`, never a pass. Among the versions
that pass, the technical criteria alone decide the non-dominated set and the ranking. Annualized cost is no longer a
weighted criterion: it breaks ties only between versions whose technical values all lie within the declared equivalence
bands, and the matrix says when cost was used, why, and whether the cost model is complete.

## Why

The engineer compares alternatives (diameters, inserts, layouts) to decide what to build. The rule is that technical
performance and constraint violations decide first and cost only separates options that are technically equivalent.
Today the comparison mixes cost into a weighted score and has no notion of an unacceptable value, so a cheap version that
violates a limit can rank first. The comparison, KPI collection and saved preferences already exist; this slice changes
their rules instead of adding a new screen.

## Removes or replaces

Replaces the weighted inclusion of `annualized_cost` in the version ranking with the tie-break rule. The weighted score
over technical criteria and the Pareto front stay. Nothing else is removed.

## What you will see

In Design → progetto → confronto versioni, per ogni criterio posso fissare un limite accettabile e una banda entro cui due valori sono equivalenti.
La matrice mostra prima le versioni scartate, con il criterio violato e di quanto, e i valori mancanti come "sconosciuto", mai come superati.
Il costo compare solo per separare versioni tecnicamente equivalenti, e la tabella dice quando è stato usato e se il modello dei costi è completo.

## Code facts checked at `a6c1369d`

- `backend/app/modules/workspaces/version_pareto.py::rank_versions` splits versions into comparable and incomplete (missing value or unit mismatch), computes the non-dominated set with `backend/app/modules/engineering/studies.py::non_dominated`, a min–max normalised weighted score, and per-version dominance evidence.
- `backend/app/modules/workspaces/version_pareto.py::_version_kpis` collects each version's latest stored simulation results and, when a cost model has items, adds `annualized_cost` with its completeness from `backend/app/modules/economics/service.py::get_workspace_economics_response`.
- `backend/app/modules/workspaces/version_pareto.py::pareto_for_project` ranks with request objectives, or else the project's saved KPI preferences, and reports `available_kpis` and `cost_complete`.
- `backend/app/modules/workspaces/kpi_preferences.py::KpiObjective` holds `kpi`, `sense` and `weight` with `extra="forbid"`; revisions store objectives as JSON (`objectives_json`) and their digest comes from `backend/app/modules/workspaces/kpi_preferences.py::objectives_digest` over `backend/app/modules/workspaces/kpi_preferences.py::canonical_json`.
- `backend/app/modules/workspaces/version_pareto.py::ParetoObjective` is the request shape; `backend/app/modules/workspaces/design_versions.py` exposes the route and `backend/app/modules/agents/hermes/knowledge_read_tool.py` lets the assistant read the same result.
- `backend/app/modules/workspaces/kpi_preferences.py::validate_objectives` rebuilds each objective with only `kpi`, `sense` and `weight`; `backend/app/modules/workspaces/kpi_preferences.py::describe_change` compares only sense and weight.
- `backend/app/modules/workspace_actions/models.py::KpiObjectiveInput` is the assistant action input for saving preferences; `backend/app/modules/workspace_actions/service.py` and `backend/app/modules/ai/thread_service.py` use `annualized_cost` as their example objective.
- `frontend/src/components/design/VersionPareto.tsx::VersionPareto` renders the comparison in `frontend/src/pages/DesignProject.tsx::DesignProject`.

## Scope

In scope:

- **Fields.** Three optional fields on each objective, in the request, the saved preferences and the assistant action
  input: `limit` (the worst acceptable value; for `minimize` a value strictly above it violates, for `maximize` a value
  strictly below it violates, a value equal to it passes), `equivalence` (a nonnegative absolute band) and `unit` (the
  unit the limit and band are written in). `unit` is required when `limit` or `equivalence` is set. All numbers are
  finite. `validate_objectives` keeps the new keys only when set and never writes `None`, so a revision without them
  has the same canonical JSON and digest as before. `describe_change` reports limit, band and unit changes.
- **Units are pinned.** The limit and band are compared only with version values in the stored `unit`, exact string
  match, no conversion. A version whose value has another unit or no value is `unknown` for that criterion with the
  reason. The view shows the stored unit next to each limit and band and prefills it with the current reference unit.
- **Screening, before ranking, never refused.** For each version and each criterion with a limit the verdict is `pass`,
  `violates` (with the signed amount beyond the limit, in the stored unit) or `unknown` (with the reason). Each version
  then gets one status by fixed precedence: `violates` if any criterion violates, else `unknown` if any limited
  criterion is unknown, else `incomplete` if an unlimited ranked criterion is missing or unit-mismatched (existing
  rule), else `ranked`. Only `ranked` versions enter the front and the ranking. A criterion with weight 0 and a limit
  screens but does not rank. When no version is `ranked` the result is still returned with every row and verdict and an
  empty front, never an error.
- **Cost as tie-break.** `annualized_cost` is no longer a weighted objective. A new save or request that contains it is
  refused with a message that cost is a tie-break only. A saved revision that already contains it is read without
  error: the cost objective is dropped before ranking and the result lists it under `ignored_objectives` with the
  reason; restoring such a revision behaves the same. The assistant action and chat examples stop proposing it.
- **Equivalence groups.** After ranking, walk the ranked versions in score order. The first version not yet grouped is
  an anchor; every later ungrouped version whose value on every weighted criterion differs from the anchor's by at
  most that criterion's `equivalence` (compared with a relative tolerance of 1e-9) joins the anchor's group. A criterion
  without `equivalence` requires exact equality. Within a group, versions with a cost value are ordered by lower
  annualized cost, then by score, then by version id; versions without a cost value (`cost unknown`) follow them in
  score order. Groups keep their anchor's position in the ranking. Each group reports `cost_used` (true when it has two
  or more versions with a cost value), the cost values, and `cost_complete` from the existing cost model completeness.
- **Response.** The result adds, per version, `status` and per-criterion `verdicts` (`{kpi, value, unit, limit,
  verdict, amount, reason}`), and `groups` (`{versions, cost_used, cost_complete, costs}`) and `ignored_objectives`
  at the top level. Existing fields stay.
- **Matrix view.** Rows are versions in the order `violates`, `unknown`, `incomplete`, ranked (by group order); columns
  are the criteria with value, limit and verdict per cell, plus a cost column labelled as tie-break only. Every limit,
  band and unit is editable in the same view and saved through the existing preferences revision with its note.
- The assistant read tool returns the same statuses, verdicts and groups, from the same function.

Out of scope (binding non-goals):

- Recorded discard reasons beyond the computed violation, and a user veto that keeps a screened-out version (follow-on,
  with the decision records of spec 465).
- Cost items derived from the CAD bill of materials or printed-part estimates (follow-on slice).
- Comparisons of anything other than Design project versions (Studies points stay as they are).
- New KPIs, new simulations, unit conversion, or any default limit or band.
- A new table or migration.

## Files likely touched

- `backend/app/modules/workspaces/version_pareto.py`, `backend/app/modules/workspaces/kpi_preferences.py`,
  `backend/app/modules/workspaces/design_versions.py`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`,
  `backend/app/modules/ai/thread_service.py` (example objective only)
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` only if its payload mapping must pass the new fields
- `frontend/src/components/design/VersionPareto.tsx`, `frontend/src/api/designProject.ts`
- Existing backend tests for version Pareto, KPI preferences and workspace actions (tests asserting cost as a weighted
  objective change to the tie-break rule); relevant `frontend/tests/*.mjs`
- `frontend/src/api/generated` regenerated only through `scripts/generate_frontend_contracts.py`

## Design constraints

- Deterministic code computes every verdict, status, group and order; no model output changes them.
- A missing or unit-mismatched value is never `pass`.
- Cost never enters the technical front, the weighted score or the screening.
- Saved revisions without the new fields read and digest exactly as before; a revision with them is a new revision.
- The Italian lines under "What you will see" describe the behaviour; UI labels follow the existing language of the
  comparison view.

## Acceptance criteria

1. A criterion with a limit gives each version `pass`, `violates` (with the amount) or `unknown` (with the reason); a
   value equal to the limit passes; only versions with status `ranked` appear on the front or in the ranking.
2. A version cheaper than all others but violating a limit has status `violates` and is not in the ranking.
3. A new save or request with `annualized_cost` as an objective is refused with a message; a saved revision that
   already contains it is read, ranked without it and lists it in `ignored_objectives`.
4. With bands set, versions A, B, C where A~B and B~C but not A~C give groups {A, B} and {C} when A is first by score;
   inside a group lower cost comes first and the group reports `cost_used` and `cost_complete`; a version without cost
   follows those with cost and is marked `cost unknown`.
5. A limit in a unit different from a version's value gives `unknown` for that version, never a converted verdict.
6. When every version is screened out the result returns all rows with verdicts and an empty front.
7. Existing saved preferences without limits or bands keep their digest and give the same front and technical ranking
   as before, apart from the removal of cost from the weights.
8. Limits, bands and units are editable, saved as a new preferences revision with a change description that names
   them; restoring an older revision restores them.
9. From a clean browser profile at `/`, visible controls lead to a project's version comparison, set a limit and a band,
   and show screened-out, unknown and tie-broken versions; the browser walk records evidence.

## Required tests

- Offline backend tests for each acceptance criterion 1–8, including limit direction per sense, the equality edge,
  status precedence, zero-weight limited criteria, saved-cost read, anchor grouping, `cost unknown`, and digest
  stability of saved revisions without the new fields.
- Frontend `.mjs` tests for the limit and band inputs, verdict labels and the tie-break-only cost column.
- The `e2e/` browser walk for the changed surface, with its evidence directory, before maintainer review.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; exact-head CI and the browser walk pass; a
severe diff review is addressed; the registry row is updated and the remaining screening-matrix slices (discard records
and veto, cost from the CAD bill of materials) are reported.
