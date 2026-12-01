# 398 — VERSION-PARETO-1

Status: ready
Depends on: none

## Goal

For a Design project with several versions (variants), Jarvis computes deterministically which versions are
non-dominated on the KPIs the user picks (each with minimise or maximise), ranks them with weights given in the
request, and says for every dominated version which version beats it and on what. The comparison reads each
version's latest stored simulation results and, when present, its annualized cost, so "which variant is best, and
which are simply worse" comes from numbers, not from a guess.

## Why

Directive L20261127191802-5834, item 28 (Pareto front across KPIs, ranked with the maintainer's weights), and the
design loop's "comparison → next variant" step. This is the first slice: the robustness half of item 28 (each
variant across a scenario envelope of seasons and site profiles) needs per-version dynamic runs on several
environment profiles and is a later slice; persistent KPI weights are item 14 and do not exist yet, so weights
come with the request here.

### Reuse check (invariants 1 and 3)

- `engineering/studies.py::_pareto` computes the non-dominated set over study points of one study definition. The
  dominance rule is reused (moved to a shared pure helper or imported); its study-point input shape is not.
- Spec 392 already reads each version's stored data: `version_diff._collect_simulation_results` (latest value per
  output name) and `_parse_float`. They are reused, not copied.
- Spec 393 gives each workspace an annualized cost (`economics/service.py::get_workspace_economics_response`,
  `EconomicsEvaluation.total_annualized_cost`, `is_complete`); it is offered as one more KPI.
- External: pymoo and paretoset implement non-dominated sorting; for at most 20 variants and a few KPIs the
  existing O(n²) rule is enough. No dependency is adopted.

## Code facts checked at `5e12bc3b`

- `backend/app/modules/engineering/studies.py::_pareto` returns indices of non-dominated feasible study points,
  negating maximised objectives.
- `backend/app/modules/workspaces/version_diff.py::_collect_simulation_results` returns, per lower-cased output name,
  the latest `simulation_result_values` row (`quantity`, `value_text`, `unit`, `status`, `created_at`) of a workspace.
- `backend/app/modules/workspaces/version_diff.py::_parse_float` parses a finite float or returns None.
- `backend/app/modules/workspaces/version_diff.py::diff_design_versions` resolves a version's `data_workspace_id`
  from `design_project_versions` after checking the project; it is the pattern for project/version validation.
- `backend/app/modules/workspaces/design_versions.py::get_design_version_diff` is the read-only route pattern
  (`open_sqlite_connection(read_only=True)`) under the design-versions router.
- `backend/app/modules/economics/service.py::get_workspace_economics_response` evaluates a workspace's cost model.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_handle_design_versions` is the pattern for a
  `jarvis_knowledge_read` view over design versions.
- `frontend/src/pages/DesignProject.tsx::DesignProject` renders the "Versions" fold where the comparison is added.

## Scope

In scope:
- New pure function (in a new `backend/app/modules/workspaces/version_pareto.py`)
  `rank_versions(versions: list[dict], objectives: list[dict]) -> dict`, where each version gives `id`, `label` and
  a KPI map `{name: {"value": float | None, "unit": str | None}}`, and each objective gives `kpi`, `sense`
  (`minimize`/`maximize`) and `weight` ≥ 0 (default 1):
  - A version is comparable when every objective KPI has a finite value and the same unit as the other comparable
    versions (empty and "unspecified" count as one unit, as in spec 392). Others are listed as `incomplete` with the
    missing or unit-mismatched KPIs, never silently dropped.
  - Non-dominated set by the reused dominance rule. For each dominated version: the dominating versions and, for the
    first of them by label, the per-KPI differences.
  - Weighted score for ranking: each KPI min–max normalised over the comparable versions (0 = worst, 1 = best by
    sense; a KPI constant across versions contributes 0.5), weighted mean with the request weights. Front members
    are listed first, then dominated ones, each by score descending then label. The score is a ranking aid; the
    response says the weights came from the request.
  - Message, plain: "<n> of <m> versions are on the front: <labels>. Best by your weights: <label>." plus
    "<k> versions lack a KPI" when any are incomplete.
  - Refusals with a plain reason: fewer than 2 comparable versions, no objectives, more than 8 objectives, unknown
    sense, negative or all-zero weights.
- Route `POST /workspaces/{project_id}/design-versions/pareto` (read-only connection), body
  `{ "version_ids": [str] | null, "objectives": [{"kpi": str, "sense": str, "weight": float}] }` (null = all
  versions of the project, at most 20). It collects each version's KPIs from its data workspace with the reused
  `_collect_simulation_results` and `_parse_float`, adds `annualized_cost` from the economics evaluation (with
  `cost_complete`), returns the ranking and the list of KPI names available across the versions with their units.
  It writes nothing.
- Hermes: a `version_pareto` view in `jarvis_knowledge_read` with the same inputs, so the local model gets the
  computed front instead of comparing numbers itself.
- Frontend: in the "Versions" fold of `DesignProject.tsx`, a collapsed "Confronta versioni" section: the KPI list
  from the route (one row each: include checkbox, minimise/maximise select, weight field), a "Calcola fronte"
  button, then the message and a table (version, on front or "dominated by …", score, one column per KPI) and the
  incomplete versions with what they lack. A new call in `frontend/src/api/designProject.ts`; contracts regenerated.

Out of scope (binding non-goals):
- Robustness across a scenario envelope (worst case, percentiles over seasons/site profiles): next slice of item 28,
  PARK with its trigger (per-version dynamic runs on several environment profiles).
- Stored KPI weights or preferences (item 14), unit conversion between versions, running any simulation, writing
  results, schema changes, new dependencies.

## Files likely touched

- `backend/app/modules/workspaces/version_pareto.py` (new), `backend/app/modules/workspaces/design_versions.py`,
  `backend/app/modules/engineering/studies.py` (only if the dominance rule moves to a shared helper)
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`
- `backend/tests/test_version_pareto.py` (new)
- `frontend/src/pages/DesignProject.tsx`, `frontend/src/api/designProject.ts`, `frontend/src/api/generated`
- a frontend static test under `frontend/tests/` for the section (added to the `build` chain if new)
- an e2e walk under `e2e/` (extend the design-version walk if one exists, otherwise a new small walk)

## Design constraints

- Deterministic and offline; no model call. Same input gives byte-identical JSON.
- Read-only: no row or file changes (read-only SQLite connection; the economics evaluation is computed, not saved).
- Versions must belong to the path's project; a version of another project is 404.
- No paths in responses. Numbers are rounded only for display.
- Study points keep their current Pareto behaviour (existing study tests stay green).

## Acceptance criteria

1. Three versions where A beats B on every objective and C trades off against A: the front is {A, C}; B is
   "dominated by A" with the per-KPI differences.
2. Maximise and minimise senses are honoured (flipping one sense changes the front as expected in a test).
3. Weights change the order inside the front but never move a dominated version above a front member.
4. A version missing an objective KPI, or with a different unit for it, is listed as incomplete with the reason
   and excluded from the front; fewer than 2 comparable versions is a plain refusal (422).
5. `annualized_cost` appears as a KPI when the economics model has a cost, with `cost_complete` reported.
6. The route leaves the database and data root byte-identical; a version of another project is 404.
7. `jarvis_knowledge_read(view="version_pareto")` returns the same front as the route.
8. In the browser, from the Versions fold with two versions holding results, choosing two KPIs and pressing
   "Calcola fronte" shows the message and the table.

## Required tests

- `backend/tests/test_version_pareto.py`: unit tests of `rank_versions` for criteria 1–4 and route tests on a
  temporary data root with versions created through the design-versions API and results inserted through the
  existing simulation-result helpers, for criteria 5–7.
- Frontend static test for the section title, button and KPI row controls.
- UI walk covering criterion 8 from a clean browser profile; evidence attached to the PR.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, browser walk evidence attached, STATUS row moved to
`merged` with the PR link, the robustness slice recorded as a PARK item in `docs/FUTURE_IMPROVEMENTS.md`.
