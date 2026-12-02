# 411 — VERSION-SCENARIO-ROBUSTNESS-1

Status: ready
Depends on: 398

## Goal

For a Design project with several versions (variants), Jarvis evaluates each version deterministically across its stored
dynamic scenario runs (seasons, weather, site profiles), computes worst-case, best-case, mean, p10, p50 and p90
statistics for a chosen productivity metric, ranks versions by worst-case (robust) performance, and explicitly flags any
"fragile best" design that wins on good days (`best_case`) but loses under worst-case conditions.

## Why

Directive L20261127191802-5834, item 28 (second slice: scenario-envelope robustness across Design versions, following
Spec 398 `VERSION-PARETO-1`). A single-condition KPI comparison hides variants that only perform well under favourable
weather or site assumptions; exposing worst-case and percentile spreads directly from stored dynamic runs lets the
engineer compare resilience before committing to a prototype configuration.

### Reuse check (invariants 1 and 3)

- `backend/app/modules/process_stack/dynamic_jobs.py` already stores durable workspace-scoped dynamic runs under
  `data_root / "process_dynamic" / workspace_id / <job_id> / {job.json, manifest.json}` with `scenario_id`,
  `status`, `created_at` and SHA-256 verified `manifest.json` (`read_manifest`, `list_jobs`). Reused directly; no new
  storage or schema table is needed.
- `backend/app/modules/process_stack/dynamic_engine.py::run` writes `manifest["productivity"]` (`harvest_kg`,
  `volumetric_kg_m3_day`, `areal_kg_m2_day`) and `manifest["campaign"]["loops"][loop_id]["summary"]`
  (`mean_last_k_net_volumetric_productivity_kg_m3_day`, `harvested_biomass_kg`). Reused as the read-only metric source.
- `backend/app/modules/workspaces/design_versions.py` and `version_pareto.py` already validate `project_id` and
  `version_ids` from `design_project_versions` on a read-only SQLite connection (`MAX_VERSIONS = 20`). Reused pattern.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` already serves `version_pareto`, `version_similarity`, and
  `evidence_distance` via `jarvis_knowledge_read` with zero new MCP schema properties.
- External: numpy/scipy percentiles are unnecessary for <= 32 scenarios; a small deterministic linear-interpolation
  percentile helper (identical to NumPy `method="linear"`) adds zero dependencies.

## Code facts checked at `906d9afe`

- `backend/app/modules/process_stack/dynamic_jobs.py::_workspace_root`, `_read_json`, `_verify` locate and verify
  `job.json` and `manifest.json` per workspace under `build_paths().data_root / "process_dynamic" / workspace_id`.
- `backend/app/modules/process_stack/dynamic_engine.py::run` (lines 2075–2082, 2521–2533) writes `manifest["productivity"]`
  and `manifest["campaign"]["loops"]`.
- `backend/app/modules/workspaces/version_pareto.py::pareto_for_project` resolves project versions from
  `design_project_versions` (`id, label, data_workspace_id`), enforcing `MAX_VERSIONS = 20` and 404 on unknown project
  or foreign version.
- `backend/app/modules/workspaces/design_versions.py` hosts the read-only design-version analysis routes.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` routes `jarvis_knowledge_read` views (`version_pareto`,
  `version_similarity`, `evidence_distance`) using the existing `query` string parameter without adding MCP properties.
- `frontend/src/pages/DesignProject.tsx` renders `<VersionPareto>`, `<VersionSimilarity>`, and `<EvidenceDistance>`
  inside the "Versions" `<details>` fold.

## Scope

In scope:
- New pure + read-only module `backend/app/modules/workspaces/version_robustness.py`:
  - Supported metrics registry (strict, explicit, unit-checked):
    - `volumetric_productivity` (`kg/m3/day`, default, sense `maximize`) from `manifest["productivity"]["volumetric_kg_m3_day"]`
    - `harvest_kg` (`kg`, sense `maximize`) from `manifest["productivity"]["harvest_kg"]`
    - `areal_productivity` (`kg/m2/day`, sense `maximize`) from `manifest["productivity"]["areal_kg_m2_day"]`
    - `campaign_net_productivity` (`kg/m3/day`, sense `maximize`) from `manifest["campaign"]["loops"]` when exactly one
      loop has a finite `summary["mean_last_k_net_volumetric_productivity_kg_m3_day"]` (or mean across loops with finite
      values, documented honestly).
  - Pure function `evaluate_robustness(versions: list[dict], *, metric: str, sense: str = "maximize", scenario_ids: list[str] | None = None, require_common_scenarios: bool = True) -> dict`:
    - Each version supplies `id`, `label`, and `scenarios: dict[str, float]` (finite values per `scenario_id`).
    - Resolves the target scenario envelope (caller-supplied `scenario_ids` deduplicated/bounded <= 32, or the union of
      scenarios present across the versions sorted deterministically).
    - When `require_common_scenarios` is true, a version is `comparable` only if it has finite values for every scenario
      in the envelope; missing versions are listed in `incomplete` with `missing_scenarios` (never silently dropped or
      imputed). When `require_common_scenarios` is false, any version with >= 2 covered scenarios is `comparable` and
      still reports its `missing_scenarios`.
    - Refuses cleanly (`status: "refused"`, explicit `code` and `reason`) when: unknown metric, unknown sense,
      `len(envelope_scenarios) < 2` (`too_few_scenarios`), `len(envelope_scenarios) > 32` (`too_many_scenarios`), or
      `len(comparable) < 2` (`too_few_comparable_versions`).
    - For each comparable version computes: `worst_case`, `worst_scenario_id`, `best_case`, `best_scenario_id`, `mean`,
      `p10`, `p50`, `p90` (linear interpolation on sorted values), `spread` (`best_case - worst_case` for `maximize`,
      `worst_case - best_case` for `minimize`), `fragility_ratio` (`worst_case / best_case` for `maximize` when
      `best_case > 0`, `best_case / worst_case` for `minimize` when `worst_case > 0`, else `None`), `covered_scenarios`,
      `missing_scenarios`, and per-scenario `scenario_values`.
    - Ranks comparable versions by `worst_case` (descending for `maximize`, ascending for `minimize`), tie-breaking by
      `p50`, then `mean`, then `label`, then `id`.
    - **Fragile-winner detection**: identifies the best-day winner (`best_case` leader) and the worst-case winner
      (`ranking[0]`). When they differ (the best-day winner has strictly worse `worst_case` than `ranking[0]`), sets
      `fragile_best = {"detected": True, "best_day_version_id": ..., "best_day_label": ..., "best_day_value": ..., "best_day_scenario_id": ..., "best_day_worst_value": ..., "best_day_worst_scenario_id": ..., "robust_version_id": ..., "robust_label": ..., "robust_worst_value": ..., "robust_worst_scenario_id": ..., "summary": ...}`; otherwise `{"detected": False, ...}`.
    - Plain summary `message` stating how many versions were evaluated across how many scenarios, the most robust
      version by worst-case, and whether a fragile best-day winner was exposed.
  - Project collector `robustness_for_project(connection, project_id, request) -> dict`:
    - Validates `project_id` and `version_ids` (`MAX_VERSIONS = 20`) on read-only SQLite connection.
    - For each version's `data_workspace_id`, scans `process_dynamic/<workspace_id>/*/job.json` (read-only), selects the
      latest `status == "succeeded"` run per `scenario_id` (ordered by `created_at`, `job_id`), verifies `manifest.json`
      via `dynamic_jobs._verify` (skipping corrupt/missing artifacts without crashing and recording skipped count), and
      extracts the requested metric.
    - Returns the `evaluate_robustness` payload plus `available_scenarios`, `available_metrics`, `version_count`, and
      `unit`. Writes nothing.
- Read-only route `POST /workspaces/{project_id}/design-versions/robustness` in `design_versions.py` with strict
  Pydantic request model `RobustnessRequest` (`version_ids`, `scenario_ids`, `metric`, `sense`,
  `require_common_scenarios`).
- Hermes: `jarvis_knowledge_read(view="version_robustness")` in `knowledge_read_tool.py` accepting optional JSON in
  `query` (`metric`, `sense`, `version_ids`, `scenario_ids`, `require_common_scenarios`), zero new MCP properties, and
  returning a bounded summary payload.
- Frontend:
  - API helper `evaluateVersionRobustness` in `frontend/src/api/designProject.ts` (and regenerated frontend contracts).
  - New component `frontend/src/components/design/VersionRobustness.tsx`, mounted as a collapsed `"Robustezza sugli scenari"`
    `<details>` section in the Versions fold of `DesignProject.tsx` (shown when `versions.versions.length > 1`).
  - Controls: metric selector, "Richiedi scenari comuni" checkbox, "Valuta robustezza" button, fragile-winner warning
    banner when `fragile_best.detected` is true, table (version, worst-case + scenario, p10, p50, p90, best-case +
    scenario, mean), and incomplete versions list with missing scenarios.

Out of scope (binding non-goals):
- Running new dynamic simulations or creating scenarios automatically (read-only over stored dynamic runs).
- Schema migrations, persisting robustness results, or modifying `dynamic_engine.py` physics.
- Coupling to site-profile CRUD (Directive item 6 is a separate spec).

## Files likely touched

- `backend/app/modules/workspaces/version_robustness.py` (new)
- `backend/app/modules/workspaces/design_versions.py`
- `backend/app/modules/workspaces/module.toml`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`
- `backend/tests/test_version_robustness.py` (new)
- `frontend/src/api/designProject.ts`, `frontend/src/api/generated/*` (regenerated)
- `frontend/src/components/design/VersionRobustness.tsx` (new)
- `frontend/src/pages/DesignProject.tsx`
- `frontend/tests/411-version-robustness.mjs` (new) and `frontend/package.json`
- `e2e/design_version_pareto_walk.mjs` (or new `e2e/design_version_robustness_walk.mjs`)
- `docs/MODULES.md` (regenerated)

## Acceptance criteria

1. Pure math: `evaluate_robustness` computes exact worst-case, best-case, mean, p10, p50, p90, spread, fragility ratio,
   ranking, and fragile-winner detection; refuses cleanly on `< 2` scenarios, `< 2` comparable versions, unknown metric
   or sense, and never fabricates missing scenario values.
2. Read-only route `POST /workspaces/{project_id}/design-versions/robustness` reads latest succeeded digest-verified
   dynamic runs per `(version, scenario_id)`, returns 404 on unknown project or foreign version, and exposes a fragile
   winner when version A beats version B on a good-day scenario but loses on worst-case.
3. Hermes `jarvis_knowledge_read(view="version_robustness")` returns the deterministic robustness payload with zero new
   MCP schema properties.
4. Frontend "Robustezza sugli scenari" collapsed section renders in the Versions fold of `DesignProject.tsx`, triggers
   evaluation, displays the fragile-winner warning banner and percentile table, and passes static `.mjs` tests +
   software-rendered clean-profile Chromium walk.
5. All gates pass: `ruff`, focused pytest, `frontend` build, `generate_frontend_contracts.py --check`,
   `gen_modules.py`, `check_architecture_enforcement.py`, `check_typecheck_ratchet.py`, `check_doc_paths.py`,
   `check_spec_status.py`.

## Risk and evidence

- Risk: Medium (read-only analysis + UI section, no schema migration, no egress, no solver execution).
- Evidence: focused offline pytest suite, frontend `.mjs` tests + build, CI green on exact head, one severe coordinator
  diff review, and a clean-profile software-rendered Chromium browser walk covering the Versions fold robustness panel.
