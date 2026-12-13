# 472 — Primary-KPI version comparison with cost alongside

Status: ready
Depends on: 484

## Goal

In Design's existing version comparison, show each option's results and order the options by one engineer-selected **primary KPI**. Productivity is the intended KPI for the current process work, but no KPI name, acceptable limit or equivalence band is presumed. Show per-version cost from Spec 484 beside the physical results, with its unit and completeness. The table helps the engineer compare options; it does not select or promote a design decision.

## Why

The current comparison uses a Pareto front and weighted score across chosen KPIs; cost can enter those weights. The maintainer's 2026-12-09 direction replaces the draft limits, equivalence bands and cost tie-break: the comparison shows numbers, ranked by the primary KPI, with cost in its own column. Acceptable limits are not known in advance.

## Removes or replaces

Replaces the weighted score as the main ordering and recommendation in `VersionPareto`. Removes the rejected limit, band and screening design from this spec. Existing saved KPI preference revisions and Pareto calculation remain readable as secondary analysis; they must not silently become the primary KPI choice or be deleted. No new table or migration.

## What you will see

- In **Design → Confronta versioni**, scelgo quale risultato è il KPI principale; per il lavoro corrente posso scegliere la produttività quando un risultato attendibile è disponibile. Le versioni con dati confrontabili sono ordinate dal valore migliore al peggiore e vedo numero, unità e stato della prova per ciascuna.
- Accanto ai risultati vedo il costo per kg di biomassa secca da Costi nella valuta del modello, quando quel dato esiste, con l'indicazione dei dati mancanti o incompleti. Il costo non cambia l'ordine per produttività.
- Se una versione non ha il KPI scelto, o lo esprime in un'unità diversa, resta visibile come **non confrontabile** con il motivo. Posso aprire l'analisi Pareto esistente separatamente, senza confonderne il punteggio con la classifica principale.

## Code facts checked at `a7c6a821`

- `backend/app/modules/workspaces/version_pareto.py::rank_versions` computes the current Pareto front and weighted ranking; `_version_kpis` reads stored simulation results and `annualized_cost` from Economics.
- `backend/app/modules/workspaces/version_pareto.py::pareto_for_project` collects version rows, available KPI names/units and cost completeness. With no explicit objectives it reads `kpi_preferences.current`, whose objectives are sorted by KPI name in `kpi_preferences.validate_objectives`; their order cannot identify a primary KPI.
- `frontend/src/components/design/VersionPareto.tsx::VersionPareto` presents checkboxes, senses and weights, then the weighted front/score table. `frontend/src/pages/DesignProject.tsx` mounts it.
- Spec 484 extends `economics.service.get_workspace_economics_response` with `cost_per_kg_dry_weight` and missing-driver evidence. Those fields are not present at this checked head.
- `backend/app/modules/workspaces/version_diff.py::_collect_simulation_results` chooses the latest row by lowercased `output_name`; it retrieves `quantity`, `status`, `value_text` and `created_at` but drops batch/run provenance. `backend/app/modules/project_knowledge/sim_results.py::ingest_validated_calc_v0_run` populates this table for validated `calc_v0` runs.
- `backend/app/modules/workspaces/version_robustness.py::_collect_workspace_scenarios` and `METRICS` already read per-version stored dynamic Process runs from `data_root / process_dynamic / <workspace_id> / * / job.json` (verifying `manifest.json` with `dynamic_jobs._verify`) and extract `volumetric_productivity` (`kg/m3/day`), `areal_productivity` (`kg/m2/day`), `harvest_kg` (`kg`), and `campaign_net_productivity` (`kg/m3/day`) with real run provenance (`job_id`, `scenario_id`, `created_at`, manifest digest).

## Scope

- Let the engineer choose an available **physical result** as primary KPI and its sense (`maximize` or `minimize`) in the comparison view. The AI read path accepts the same explicit choice. `annualized_cost` and `cost_per_kg_dry_weight` are cost columns, not eligible primary KPIs. Without a choice, list available physical KPIs and ask the engineer to select; never infer productivity from a name or the saved weight order.
- Collect physical results deterministically (read-only, no new tables) from two existing per-version stores:
  1. **Validated simulation results** (`simulation_result_values` JOIN `simulation_result_batches`): latest row per `(output_name, quantity)`; `passed`, `corrected` and `confirmed` are eligible; `exception` is shown as unusable and must not fall back silently to an older row. Keep saved `conditions_json` visible alongside provenance (`run_id`, `batch_id`, `value_id`, `source_payload_digest`, `status`, `created_at`).
  2. **Verified dynamic Process manifests** (`data_root / process_dynamic / <workspace_id>`, reusing `version_robustness.py::METRICS` and `dynamic_jobs._verify`): latest succeeded run per version for `volumetric_productivity`, `areal_productivity`, `harvest_kg` and `campaign_net_productivity`, with provenance (`source="process_dynamic"`, `job_id`, `scenario_id`, `created_at`, manifest digest) and `scenario_id` exposed in conditions so scenario differences stay visible.
  Keep source and quantity explicit in KPI identity so values from different quantities or sources are never mixed silently.
- Order finite primary values with comparable units. Break ties by version label then ID. When more than one unit is present, let the engineer select the reference unit explicitly; do not make a majority or lexical group authoritative. An unspecified unit is its own group and cannot be equated to a named unit. Show versions with missing, invalid-number, exception or different-unit values below the ordered rows with a plain reason. A single comparable version is still shown without a false comparative claim.
- Show the selected result value and unit for every version; keep other available physical result columns visible. Include the stored result's status, timestamp, batch/run identifier and source digest where available. Label missing source references `provenienza non disponibile`; do not assign a source. Preserve raw `value_text` long enough to distinguish absent from invalid numbers. The primary KPI is visually distinct.
- Add a cost column from Spec 484's `cost_per_kg_dry_weight`, including the model's actual currency per kg and completeness or missing-driver reasons. A cost of zero is a value, not missing. Cost never changes primary-KPI ordering. The existing annualized cost may appear in an expanded cost detail, clearly labelled. If versions use different currencies, display each without a cross-currency delta.
- Keep the current Pareto/weighted analysis behind a clearly named secondary disclosure or mode, using its current endpoint and saved preferences. The primary comparison must not display its score as the recommended ranking.
- Expose the same primary comparison through a deterministic backend response and a distinct `jarvis_knowledge_read` view `version_primary_comparison`, leaving existing `version_pareto` behavior and callers unchanged. The frontend reads this response; it does not reimplement ranking or add a new top-level AI tool.

## Out of scope

Acceptable limits, equivalence bands, automatic screening, cost tie-breaks, new productivity calculations, new KPI defaults, model-selected primary KPI, automatic promotion or rejection of a version, changing stored KPI preference history, and price estimation beyond Spec 484.

## Acceptance criteria

1. With three versions holding comparable productivity values, the main table orders by the selected sense and shows their stored values and units; changing cost alone does not change that order.
2. Missing, non-finite and unit-mismatched primary values remain visible below comparable versions with distinct reasons; one comparable version returns a useful table rather than a refusal.
3. The cost column reads Spec 484's `cost_per_kg_dry_weight` in the model's actual currency per kg. Missing drivers or incomplete economics are shown as such; numeric zero is shown as zero. Neither cost nor saved weights affects ordering.
4. No default KPI is inferred from result names or old preference order. The backend and UI ask for an explicit choice and expose available KPI names when none is selected.
5. Existing Pareto/weighted analysis and saved revisions remain reachable as secondary analysis with their old semantics, visibly distinct from the main ordering.
6. A clean-profile browser walk from `/` uses visible Design controls to choose a primary KPI, compare versions, inspect one missing-result row and cost evidence, then open the secondary Pareto analysis. The same ordered response is available to the assistant. Zero page errors and HTTP 5xx.

## Evidence and risk

Medium: focused offline tests for ordering, ties, unit mismatch, missing values, single-version behavior, cost independence, old preference compatibility and AI parity; frontend build, severe diff review, exact-head CI and browser walk.
