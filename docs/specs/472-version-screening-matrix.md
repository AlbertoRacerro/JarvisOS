# 472 — Version screening matrix: technical checks first, cost only as tie-break

Status: draft
Depends on: none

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
- `frontend/src/components/design/VersionPareto.tsx::VersionPareto` renders the comparison in `frontend/src/pages/DesignProject.tsx::DesignProject`.

## Scope

In scope:

- Two optional fields on each objective, in both the request and the saved preferences: `limit` (the worst acceptable
  value, in the criterion's reference unit; for `minimize` a value above it violates, for `maximize` a value below it
  violates) and `equivalence` (a nonnegative absolute band in the same unit). Both are validated as finite numbers.
  When absent they are omitted from the canonical JSON, so existing saved revisions keep their digest.
- **Screening, before ranking.** For each version and each criterion with a limit: `pass`, `violates` (with the signed
  amount beyond the limit) or `unknown` (missing value or unit mismatch, with that reason). A version with any
  `violates` is screened out; a version with no violation but some `unknown` is listed as `unknown`, not ranked as
  passing. Only versions that pass every limit enter the front and the ranking. The existing incomplete handling
  remains for criteria without a limit.
- **Cost as tie-break.** `annualized_cost` can no longer be chosen as a weighted objective; a request or saved preference
  that contains it is refused with a message that cost is a tie-break. After ranking, versions on the front whose values
  differ by no more than the `equivalence` band on every technical criterion form an equivalence group; within a group,
  lower annualized cost orders the versions. The result says, per group, whether cost was used, the cost values, and
  `cost incomplete` when the cost model is incomplete. If any criterion has no `equivalence`, no group is formed on it
  (exact equality only) and the result says so. A version without a cost value in a group is reported as `cost unknown`
  and is not ordered by cost.
- The matrix view: rows are versions in the order screened-out, unknown, ranked; columns are the criteria with value,
  limit and verdict per cell, plus a cost column marked as tie-break only. Every limit and band is editable in the same
  view and saved through the existing preferences revision with its note.
- The assistant read tool returns the same screening verdicts and tie-break notes, from the same function.

Out of scope (binding non-goals):

- Recorded discard reasons beyond the computed violation, and a user veto that keeps a screened-out version (follow-on,
  with the decision records of spec 465).
- Cost items derived from the CAD bill of materials or printed-part estimates (follow-on slice).
- Comparisons of anything other than Design project versions (Studies points stay as they are).
- New KPIs, new simulations, or any default limit or band.
- A new table or migration.

## Files likely touched

- `backend/app/modules/workspaces/version_pareto.py`, `backend/app/modules/workspaces/kpi_preferences.py`,
  `backend/app/modules/workspaces/design_versions.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` only if its payload mapping must pass the new fields
- `frontend/src/components/design/VersionPareto.tsx`, `frontend/src/api/designProject.ts`
- Existing backend tests for version Pareto and KPI preferences; relevant `frontend/tests/*.mjs`
- `frontend/src/api/generated` regenerated only through `scripts/generate_frontend_contracts.py`

## Design constraints

- Deterministic code computes every verdict, group and order; no model output changes them.
- A missing or unit-mismatched value is never `pass`.
- Cost never enters the technical front, the weighted score or the screening.
- Saved revisions without the new fields read and digest exactly as before; a revision with them is a new revision.
- The reference unit per criterion stays the existing most-common-unit rule; limits and bands are in that unit and the
  view shows it.

## Acceptance criteria

1. A criterion with a limit marks each version `pass`, `violates` (with the amount) or `unknown` (with the reason);
   screened-out and unknown versions never appear on the front or in the ranking.
2. A version cheaper than all others but violating a limit is screened out and never ranked first.
3. `annualized_cost` as a weighted objective is refused with a message; the cost column appears as tie-break only.
4. Two front versions within every equivalence band are ordered by lower annualized cost, and the result states that
   cost was used and whether the cost model is complete; versions outside a band are not reordered by cost.
5. Existing saved preferences without limits or bands keep their digest and produce the same front and technical ranking
   as before, apart from the removal of cost from the weights.
6. Limits and bands are editable and saved as a new preferences revision; restoring an older revision restores them.
7. From a clean browser profile at `/`, visible controls lead to a project's version comparison, set a limit and a band,
   and show screened-out, unknown and tie-broken versions; the browser walk covers the three Italian lines above and
   records evidence.

## Required tests

- Offline backend tests for each screening verdict, limit direction per sense, unit mismatch as `unknown`, cost refusal
  as an objective, equivalence grouping and cost ordering, `cost incomplete` and `cost unknown`, and digest stability of
  saved revisions without the new fields.
- Frontend `.mjs` tests for the limit and band inputs, verdict labels and the tie-break-only cost column.
- The `e2e/` browser walk for the changed surface, with its evidence directory, before maintainer review.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; exact-head CI and the browser walk pass; a
severe diff review is addressed; the registry row is updated and the remaining screening-matrix slices (discard records
and veto, cost from the CAD bill of materials) are reported.
