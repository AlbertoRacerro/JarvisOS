# 472 — Version comparison ranked by the primary KPI, cost in its own column

Status: planned
Depends on: none

## Maintainer direction (2026-12-09)

The maintainer rejected acceptable limits and equivalence bands: they are not known in advance. The comparison
shows the options with their numbers, ranked by the primary KPI (productivity), with cost next to it in its own column.
This replaces "cost only as a tie-break". This revision implements that direction; the earlier
limit, band and tie-break contract is withdrawn.

## Goal

The comparison of a Design project's versions shows every chosen version with its numbers, ordered by one primary KPI
chosen by the engineer (for example productivity). Annualized cost is shown next to it in its own column with the cost
model's completeness, and is never mixed into a weighted score. A version without a value for a KPI stays in the table
with that cell marked missing and the reason; the comparison is never refused because some values are missing.

## Why

The engineer compares alternatives to decide what to build, and does not know acceptable limits or equivalence bands in
advance. He wants to see the options side by side, best first by the KPI that matters most, with cost visible beside
it. Today the comparison folds cost into a weighted score, orders by that score, and refuses to show anything when fewer
than two versions hold every KPI.

## Removes or replaces

Replaces ordering by the weighted score with ordering by the primary KPI, removes `annualized_cost` as a weighted
objective, and removes the `too_few_comparable_versions` refusal of the version comparison (it stays in
`version_robustness.py`, which is a different view). The Pareto front flag, dominance evidence and weighted score stay
as information columns; weights keep their current meaning for the score only.

## What you will see

In Design → progetto → confronto versioni scelgo il KPI principale (per esempio la produttività).
La tabella mostra tutte le versioni con i loro numeri, dalla migliore alla peggiore per quel KPI, e il costo annuo in una colonna a parte con l'indicazione se il modello dei costi è completo.
Una versione senza un valore resta in tabella con la cella "manca" e il motivo.

## Code facts checked at `3ad54ee1`

- `backend/app/modules/workspaces/version_pareto.py::rank_versions` validates objectives, picks a reference unit per KPI, splits versions into comparable and incomplete, refuses with `too_few_comparable_versions` below two comparable versions, computes the front with `backend/app/modules/engineering/studies.py::non_dominated`, a min–max normalised weighted score and dominance evidence, and sorts by front membership then score.
- `backend/app/modules/workspaces/version_pareto.py::_version_kpis` adds `annualized_cost` (`COST_KPI`) with its completeness from `backend/app/modules/economics/service.py::get_workspace_economics_response` when a cost model has items.
- `backend/app/modules/workspaces/version_pareto.py::pareto_for_project` ranks with request objectives or the saved KPI preferences and reports `available_kpis` and per-version `cost_complete`.
- `backend/app/modules/workspaces/kpi_preferences.py::KpiObjective` holds `kpi`, `sense`, `weight` with `extra="forbid"`; `backend/app/modules/workspaces/kpi_preferences.py::validate_objectives` rebuilds objectives from those keys; `backend/app/modules/workspaces/kpi_preferences.py::objectives_digest` digests the canonical JSON; `backend/app/modules/workspaces/kpi_preferences.py::describe_change` compares sense and weight.
- `backend/app/modules/workspace_actions/models.py::KpiObjectiveInput` is the assistant action input for saving preferences.
- `frontend/src/components/design/VersionPareto.tsx::VersionPareto` renders the comparison in `frontend/src/pages/DesignProject.tsx::DesignProject`.

## Scope

In scope:

- **Primary KPI.** An optional boolean `primary` on an objective (request, saved preferences, assistant action input).
  At most one objective may be primary; more than one is refused. With none marked, the first objective is primary.
  `validate_objectives` writes `primary` only when true, so revisions without it keep their canonical JSON and digest;
  `describe_change` reports a change of primary KPI.
- **Order.** Rows are ordered by the primary KPI value in its sense (descending for `maximize`, ascending for
  `minimize`), ties by weighted score, then label and id. Versions whose primary value is missing or in another unit
  follow, ordered by label and id. The reference-unit rule is unchanged; no unit conversion.
- **Every version is a row.** Each row carries, per objective, `{kpi, value, unit, status}` with status `ok`, `missing`
  or `unit_mismatch` (with the expected unit). The front, dominance evidence and score are computed over versions that
  hold every objective, as today, and are null for the others with the reason. With zero or one such version the result
  is still `ok` with an empty or single front; the `too_few_comparable_versions` refusal is removed from this function.
- **Cost column.** `annualized_cost` is never a weighted objective: a new save or request containing it is refused with
  a message that cost is shown in its own column. A saved revision that already contains it is read without error, the
  cost objective is dropped before ranking and listed under `ignored_objectives` with the reason. Every row carries
  `cost` (`{value, unit, complete}` or `missing`) from `_version_kpis`, whatever the objectives.
- **View.** The table shows the primary KPI first with a selector to change it (saved as a new preferences revision
  with its note, as weights are today), then the other KPIs, then cost and its completeness, then front and score as
  information. Missing cells read "manca" with the reason.
- The assistant read tool returns the same rows from the same function.

Out of scope (binding non-goals):

- Limits, equivalence bands, screening verdicts or any default threshold (rejected by the maintainer).
- Cost items from the CAD bill of materials; new KPIs or simulations; unit conversion; a new table or migration.
- Removing weights (they still define the score shown as information).

## Files likely touched

- `backend/app/modules/workspaces/version_pareto.py`, `backend/app/modules/workspaces/kpi_preferences.py`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py` (example
  objective only)
- `frontend/src/components/design/VersionPareto.tsx`, `frontend/src/api/designProject.ts`
- Existing backend tests for version Pareto, KPI preferences and workspace actions; relevant `frontend/tests/*.mjs`
- `frontend/src/api/generated` regenerated only through `scripts/generate_frontend_contracts.py`

## Design constraints

- Deterministic code computes every order, status and cost cell; no model output changes them.
- A missing or unit-mismatched value is shown as missing with its reason, never as a number or a pass.
- Cost never enters the weighted score or the front.
- Saved revisions without `primary` read and digest exactly as before.

## Acceptance criteria

1. With objectives productivity (maximize) and a second KPI, rows are ordered by productivity descending; marking the
   second KPI primary reorders by it; two `primary` objectives are refused.
2. A version without the primary KPI is listed after all versions with it, with the cell `missing`; a version with a
   different unit is listed there with `unit_mismatch` and the expected unit.
3. With one version holding every KPI, the result is `ok`, lists every version, and the front contains that version.
4. A new save or request with `annualized_cost` as an objective is refused; a saved revision that contains it is read,
   ranked without it and lists it in `ignored_objectives`; every row shows cost and completeness from the cost model.
5. Existing saved preferences without `primary` keep their digest; the first objective is primary.
6. The primary KPI selector saves a new preferences revision whose change description names the new primary KPI;
   restoring an older revision restores it.
7. From a clean browser profile at `/`, visible controls lead to a project's version comparison, change the primary
   KPI and show the reordered table with the cost column and a missing cell; the browser walk records evidence.

## Required tests

- Offline backend tests for criteria 1–6, including order per sense, ties, the missing-primary tail, the single
  comparable version, saved-cost read, and digest stability.
- Frontend `.mjs` tests for the primary selector, the cost column and the missing label.
- The `e2e/` browser walk for the changed surface, with its evidence directory, before maintainer review.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; exact-head CI and the browser walk pass; a
severe diff review is addressed; the registry row is updated.
