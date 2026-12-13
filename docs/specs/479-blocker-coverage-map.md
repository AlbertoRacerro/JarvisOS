# 479 — BLOCKER-COVERAGE-MAP-1: Blocker coverage view in the project design map

Status: ready
Depends on: 474, 470, 473

## Goal

Add a generic **Blocker Coverage** view inside the project design map (Spec 474) for any project and any test article (`prototype`, `pilot`, `plant`, `component`, or custom label). It tracks the fundamental open blockers of a project, links each blocker to real simulation and calculation runs (OpenFOAM CFD, dynamic Process, steady Process, quick-bounds scans, or literature notes), resolves each linked run's live reliability and validity deterministically from its authoritative owner (Spec 470 CFD coverage, Spec 473 quick-bounds, dynamic manifest/limit checks), surfaces residual doubt without ever masking missing data as `"ok"`, displays per-blocker KPI estimates plus unlinked workspace KPI preferences ordered `productivity` → `resistance_durability` → `cost`, manages editable/removable proposed physical measurements (reusing `discriminating_experiment.rank` when dynamic runs exist), and exposes both UI controls and assistant read/propose tools (`jarvis_knowledge_read` `view="blocker_coverage"` and `jarvis_blocker_coverage_act` with `"scritto dall'assistente"` badge and one-click undo).

## Why

Maintainer directives `L20261209135910-322e` and `L20261210100849-533c` (Lane A item 8) require simulating as much as possible before building a physical test article, so one ambitious test article settles the remaining fundamental blockers instead of many small ad-hoc benches. Spec 474 (`#576`) established the project design map (`DesignMapView`, `design_variables`, `design_couplings`); Spec 479 replaces cancelled Spec 476 (`EXPERIMENT-PLANS-1`) by turning that map into an actionable simulation-and-measurement planner without duplicating Spec 470, 472, 473 or 474 records.

## Removes or replaces

Replaces cancelled Spec 476 (`EXPERIMENT-PLANS-1`). Adds no parallel record of CFD coverage (owned by Spec 470), quick-bounds utilisation (owned by Spec 473), dynamic manifests/limits (owned by `process_stack/dynamic_jobs.py`), or design variables/couplings (owned by Spec 474).

## What you will see

- In Project Basis → Mappa → **Copertura blocchi**, aggiungo e modifico i blocchi fondamentali del progetto (filtrabili per articolo di prova: prototipo, pilota, impianto, componente) e li collego ai run reali di CFD, Process dinamico/stazionario o limiti rapidi, vedendo subito l'affidabilità dal manifest (Spec 470/473) e il dubbio residuo (con "manca" esplicito, mai "ok", quando i dati mancano).
- Nella stessa schermata vedo le stime KPI ordinate (produttività, resistenza/durabilità, costo) con intervallo e dipendenze, e per ogni blocco ancora incerto gestisco le misure fisiche proposte (sensore, punto di misura, durata), modificabili, eliminabili o suggeribili automaticamente dai run dinamici esistenti.
- Anche l'assistente può leggere la mappa di copertura per rispondere a "quale blocco è meno coperto" o "cosa simulare dopo", e proporre nuovi blocchi, collegamenti o misure marcati "scritto dall'assistente" con annullamento in un clic.

## Code facts checked at `4ff8439d`

- `backend/app/core/schema.py::CURRENT_SCHEMA_MIGRATION_ID` and `backend/app/core/project_knowledge_schema.py::PROJECT_KNOWLEDGE_SCHEMA_STATEMENTS` define the additive SQLite tables for the Spec 474 project design map (`design_variables`, `design_couplings`) and are checked by `backend/tests/test_migration_discipline.py::_column_set_digest`.
- `backend/app/modules/project_knowledge/design_map.py::get_design_map` and `backend/app/modules/project_knowledge/design_map.py::DesignMapRead` serve the Spec 474 design map read model via `backend/app/modules/project_knowledge/routes.py::get_design_map_endpoint`.
- `backend/app/modules/workspaces/kpi_preferences.py::current` returns the active workspace KPI preference revision used by `backend/app/modules/project_knowledge/design_map.py::_resolve_known_kpis`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run` and `backend/app/modules/bluecad/cfd_pipe/run_quality.py::run_quality` compute the deterministic Spec 470 CFD quality verdict (`label`, `coverage`) from the saved run record and contract.
- `backend/app/modules/process_stack/quick_bounds.py::limiting_scan` computes deterministic Spec 473 quick-bounds utilisation and explicit `missing` inputs for a Process draft's head revision.
- `backend/app/modules/process_stack/dynamic_jobs.py::read_manifest` and `backend/app/modules/process_stack/dynamic_jobs.py::evaluate_dynamic_limit_checks` serve immutable dynamic run manifests and Spec 471 limit checks.
- `backend/app/modules/process_stack/discriminating_experiment.py::rank` ranks channels and clock hours that best distinguish 2–6 succeeded dynamic runs.
- `backend/app/modules/agents/hermes/broker_mcp.py::_KNOWLEDGE_READ_TOOL` and `backend/app/modules/agents/hermes/knowledge_read_tool.py::_VIEW_GROUPS["general"]` expose the Spec 474 `design_map` assistant read view; `backend/app/modules/agents/hermes/broker_mcp.py::_TOOLS` registers broker MCP tools; `backend/app/modules/ai/thread_service.py::_turn_tools` admits up to 7 model-visible tools per turn by surface and keyword rules (enforced by `backend/tests/test_hermes_local_budget_368.py`).
- `backend/app/modules/agents/hermes/supervisor.py`, `backend/app/modules/agents/hermes/worker_shim.py`, and `backend/app/modules/agents/hermes/tool_disclosure.py` own tool dispatch, worker capability mapping, and disclosure filtering.
- `frontend/src/components/fusion/DesignMapView.tsx::DesignMapView` renders the Project Basis `Mappa` tab inside `frontend/src/components/fusion/ProjectKnowledgePanel.tsx::ProjectKnowledgePanel`.

## Capability map entries touched

- `backend/app/modules/project_knowledge/blocker_coverage.py` (new): `wired` (consumed by `project_knowledge/routes.py`, `knowledge_read_tool.py`, and `DesignMapView.tsx`).
- `GET /project-knowledge/workspaces/{workspace_id}/design-map/blocker-coverage`: `wired` (UI `DesignMapView.tsx` + `jarvis_knowledge_read` `view="blocker_coverage"`).
- `POST /project-knowledge/workspaces/{workspace_id}/design-map/blockers`, `PATCH /project-knowledge/workspaces/{workspace_id}/design-map/blockers/{blocker_id}` (also handles `lifecycle_state="retired"`): `wired` (UI + `jarvis_blocker_coverage_act`).
- `POST /project-knowledge/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/coverage-links`, `DELETE /project-knowledge/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/coverage-links/{link_id}`: `wired` (UI + `jarvis_blocker_coverage_act`).
- `POST /project-knowledge/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/measurements`, `PATCH /project-knowledge/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/measurements/{measurement_id}`, `DELETE /project-knowledge/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/measurements/{measurement_id}`, `POST /project-knowledge/workspaces/{workspace_id}/design-map/blockers/{blocker_id}/measurements/suggest-from-dynamic`: `wired` (UI + `jarvis_blocker_coverage_act`).
- `POST /project-knowledge/workspaces/{workspace_id}/design-map/blocker-coverage/undo/{undo_token}`: `wired` (UI one-click undo for assistant writes).

## Scope

In scope:
1. **Additive SQLite schema (`0045_blocker_coverage_map`, minimal coupling to legacy PK drafts)**:
   - Keep blocker coverage in its own workspace-scoped tables in `project_knowledge_schema.py` (no dependency on the legacy PK draft/reconciliation state machine, per directive `533c` Lane A item 8):
     - `design_blockers`: `id`, `workspace_id`, `title`, `description`, `test_article` (non-empty string, default `"prototype"`), `priority` (`'fundamental' | 'high' | 'normal'`), `status` (`'open' | 'settled_by_test'`), `linked_variable_id` (nullable FK to `design_variables`), `linked_requirement_id` (nullable FK to `requirements`), `kpi_category` (`'productivity' | 'resistance_durability' | 'cost' | 'other'`), `kpi_name`, `kpi_estimate_value` (nullable REAL), `kpi_estimate_min` (nullable REAL), `kpi_estimate_max` (nullable REAL), `kpi_estimate_unit`, `kpi_estimate_source`, `residual_doubt_kind` (`'none' | 'missing_data' | 'outside_validity' | 'unvalidated' | 'unmodeled_physics' | 'other'`), `residual_doubt_note`, `written_by` (`'user' | 'assistant'`), `lifecycle_state` (`'live' | 'retired'`), `created_at`, `updated_at`.
     - `blocker_coverage_links`: `id`, `workspace_id`, `blocker_id` (FK to `design_blockers`), `evidence_kind` (`'cfd_pipe_run' | 'dynamic_run' | 'steady_run' | 'quick_bounds' | 'literature_note'`), `component_id`, `draft_id`, `run_id`, `validation_case_ref`, `summary_note`, `written_by` (`'user' | 'assistant'`), `lifecycle_state` (`'live' | 'retired'`), `created_at`, `updated_at`. (`'fem_run'` is deferred until Spec 480 wires a workspace FEM run owner.)
     - `blocker_measurements`: `id`, `workspace_id`, `blocker_id` (FK to `design_blockers`), `sensor_or_channel`, `measurement_point`, `duration_note`, `rationale`, `discriminating_score` (nullable REAL), `discriminating_job_ids_json` (nullable TEXT), `written_by` (`'user' | 'assistant'`), `lifecycle_state` (`'live' | 'retired'`), `created_at`, `updated_at`.
     - `blocker_coverage_undo`: `undo_token` (PK), `workspace_id`, `entity_kind` (`'blocker' | 'coverage_link' | 'measurement'`), `entity_id`, `action_kind` (`'create' | 'update' | 'retire'`), `before_json`, `after_json`, `written_by`, `undone_at`, `created_at` (scoped to **assistant writes**; user CRUD uses direct `PATCH`/`DELETE` controls). **Parent-undo integrity rule**: undoing an assistant `create` of a `design_blockers` row retires (`lifecycle_state='retired'`) the blocker and any assistant-authored live children atomically in one transaction (never a hard `DELETE` that breaks FKs); if any user-authored live child link or measurement exists under that blocker, undo refuses with `409 Conflict` naming the user-authored children.
   - Update `CURRENT_SCHEMA_MIGRATION_ID` in `backend/app/core/schema.py` and the schema digest baseline in `backend/tests/test_migration_discipline.py`.

2. **Deterministic live evidence resolution & coverage rollup (`backend/app/modules/project_knowledge/blocker_coverage.py`)**:
   - Every read (`get_blocker_coverage_map(connection, workspace_id, test_article=None)`) resolves each live `blocker_coverage_links` row directly from its authoritative owner (never caching stale verdicts in the link row):
     - `cfd_pipe_run`: calls `case_runs.read_run(workspace_id, component_id, run_id)`. Extracts `state`, `quality.label`, `quality.coverage.status` (`known`/`unknown`), `quality.coverage.unmodeled`, and `case_manifest_digest`. Missing/unreadable run or `quality.label in {"unchecked", "not_usable"}` yields `reliability="missing_data"` or `"not_usable"`; `usable_with_warnings` yields `"partial"`; `usable` yields `"usable"`.
     - `quick_bounds`: calls `quick_bounds.limiting_scan(workspace_id, draft_id)`. Extracts binding constraint, utilisation, and any `missing` inputs. Missing draft or `missing` checks yields `"missing_data"`; computed checks without missing inputs yield `"partial"` (screening bound, not field simulation).
     - `dynamic_run`: calls `dynamic_jobs.read_manifest(workspace_id, draft_id, run_id)` and `dynamic_jobs.evaluate_dynamic_limit_checks(workspace_id, draft_id, run_id)`. Missing/failed/unpinned run yields `"missing_data"`; succeeded run with exceeded/missing limits yields `"partial"`; succeeded run with verified manifest yields `"usable"`.
     - `steady_run`: calls `draft.run_results(workspace_id, draft_id, run_id)` (or reads saved run record). Missing/failed run yields `"missing_data"`; converged run yields `"usable"` (or `"partial"` if warnings/missing findings exist).
     - `literature_note`: always `reliability="literature_only"` (cannot by itself mark a blocker `"covered"`).
   - **Write-time validation of `blocker_coverage_links`**: `POST /coverage-links` (and `jarvis_blocker_coverage_act` `link_evidence`) validates mandatory reference IDs per `evidence_kind` and returns `422` when missing: `cfd_pipe_run` requires `component_id` and `run_id`; `dynamic_run` and `steady_run` require `draft_id` and `run_id`; `quick_bounds` requires `draft_id`; `literature_note` requires non-empty `summary_note` or `validation_case_ref`.
   - **Coverage verdict per blocker** (deterministic, never `"ok"` when data is missing):
     - `"settled_by_test"` if `status == "settled_by_test"`.
     - `"missing_data"` if `residual_doubt_kind == "missing_data"` OR any linked run resolves to `"missing_data"`/`"not_usable"`.
     - `"uncovered"` if zero live evidence links exist (or only `literature_only` links).
     - `"partial"` if at least one simulation/calculation link exists, no link is missing/not_usable, and either `residual_doubt_kind != "none"`, a link is `"partial"`, or no `validation_case_ref` is recorded.
     - `"covered"` only when at least one `"usable"` simulation link exists, `validation_case_ref` is non-empty, and `residual_doubt_kind == "none"`.
   - **Deterministic ranking** ("least covered fundamental blocker first"):
     - Sort order: `(priority_rank[fundamental=0, high=1, normal=2], coverage_rank[uncovered=0, missing_data=1, partial=2, covered=3, settled_by_test=4], created_at, id)`.
     - Include a deterministic `recommended_next_action` per blocker (`"run_simulation"`, `"supply_missing_data"`, `"attach_validation_case"`, `"plan_physical_measurement"`, or `"settled"`) so both UI and assistant can answer "which blocker is least covered" and "what to simulate next" consistently.
   - **KPI estimates table (no heterogeneous numerical aggregation)**:
     - Render sorted per-blocker KPI rows grouped strictly by category order: `productivity` → `resistance_durability` → `cost` → `other` (within each category, sorted by blocker rank). Do not numerically aggregate across blockers with different quantities or units.
     - Append unlinked `known_kpis` from `kpi_preferences.current` (any free-form `kpi` string not matched case-insensitively by a live blocker's `kpi_name`) under category `other` with explicit `"missing"` estimate state (never `0` or `"ok"`).
     - Each row displays current estimate, `[min, max]` range, unit, provenance/source, dependent blocker/variable IDs, and explicit `"missing"` state when no finite estimate is present.
   - **Discriminating measurement suggestion**:
     - `suggest_measurements_from_dynamic(workspace_id, draft_id, job_ids, noise=None)` loads the 2–6 succeeded dynamic runs' series and calls `discriminating_experiment.rank(...)`. Returns ranked candidate measurements (`sensor_or_channel`, `measurement_point` from clock hour, `discriminating_score`, `rationale`) or the typed refusal from `discriminating_experiment.rank` (never fabricating rankings).

3. **REST API (`backend/app/modules/project_knowledge/routes.py`)**:
   - `GET /project-knowledge/workspaces/{workspace_id}/design-map/blocker-coverage` (optional query `test_article`).
   - CRUD endpoints for blockers (`POST`, `PATCH` including `lifecycle_state="retired"`), coverage links (`POST` with mandatory-ID validation, `DELETE`), measurements (`POST`, `PATCH`, `DELETE`, `POST .../suggest-from-dynamic`), and `POST .../blocker-coverage/undo/{undo_token}`.
   - Assistant mutations write atomically inside one SQLite transaction, record an undo token in `blocker_coverage_undo`, and return the updated record + `undo_token`.

4. **Assistant read & propose tools (`broker_mcp.py`, `knowledge_read_tool.py`, `thread_service.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py`)**:
   - Add `"blocker_coverage"` to `jarvis_knowledge_read` `view` enum and `_VIEW_GROUPS["general"]` (in `broker_mcp.py` and `knowledge_read_tool.py`), reusing the existing `query` parameter for optional `test_article` filtering (adding zero new properties to `_KNOWLEDGE_READ_TOOL` so `test_hermes_local_budget_368.py` stays well within budget). Returns ranked blockers (least covered first), live coverage verdicts, residual doubts, KPI rows, and proposed measurements.
   - Add `jarvis_blocker_coverage_act` to `broker_mcp.py::_TOOLS`, `supervisor.py`, `worker_shim.py`, and `tool_disclosure.py`, and admit it in `thread_service.py::_turn_tools(surface, question)` via a dedicated keyword rule (`words & {"blocker", "blockers", "blocco", "blocchi", "coverage", "copertura", "measurement", "measurements", "misura", "misure"}`) appended to `specialized` so it enters the `names[:7]` cap only on blocker-coverage turns without changing default surface tool lists (`len(names) <= 7` preserved in `test_hermes_local_budget_368.py`). Supports `create_blocker`, `update_blocker`, `retire_blocker`, `link_evidence`, `unlink_evidence`, `propose_measurement`, `update_measurement`, `remove_measurement`. Every assistant write saves immediately with `written_by="assistant"` and returns an `undo_token` (directive `533c` Lane A item 10 / `AGENTS.md` Never 7).

5. **Frontend UI (`frontend/src/components/fusion/DesignMapView.tsx`, `BlockerCoveragePanel.tsx`, `frontend/src/api/projectKnowledge.ts`)**:
   - Inside `DesignMapView.tsx` (Project Basis → Mappa), add a visible sub-view switch **`Mappa variabili` | `Copertura blocchi`** (`role="tablist"`).
   - `BlockerCoveragePanel.tsx` (new) renders:
     - Test-article filter (`Tutti`, `prototype`, `pilot`, `plant`, `component`, plus any custom article present).
     - Ranked blockers list (least covered fundamental first) with coverage badge (`Non coperto`, `Dati mancanti`, `Parziale`, `Coperto`, `Chiuso da prova`), `"scritto dall'assistente"` badge + one-click `Annulla` button when `written_by === "assistant"` and an active `undo_token` exists, live Spec 470/473 evidence cards, residual doubt reason, and `Aggiungi blocco` / `Modifica` / `Ritira` forms.
     - Evidence-linking controls (pick existing CFD pipe run, dynamic run, steady run, quick-bounds draft, or literature note + validation case ref).
     - KPI estimates table strictly ordered `Produttività` → `Resistenza / durabilità` → `Costo`, displaying `"manca"` whenever an estimate is absent.
     - Proposed measurements panel per blocker (add, edit, remove, and `"Suggerisci da run dinamici"` calling `suggest-from-dynamic`).
   - Regenerate `frontend/src/api/generated` and `docs/MODULES.md`.

Out of scope (binding non-goals):
- Reading, parsing, or fitting physical bench test measurements into models (stays in chat / later prototype-fitting work).
- Modifying Spec 470 (`run_quality.py`), Spec 473 (`quick_bounds.py`), or `discriminating_experiment.py` algorithms.
- Modifying the legacy `project_knowledge` draft/approval state machine or Spec 474's `design_variables` / `design_couplings` semantics.
- Seeding any private project blockers, organism names, or test-article specifics in the public repository.

## Files likely touched

- `backend/app/core/schema.py`, `backend/app/core/project_knowledge_schema.py`
- `backend/app/modules/project_knowledge/blocker_coverage.py` (new)
- `backend/app/modules/project_knowledge/routes.py`
- `backend/app/modules/agents/hermes/broker_mcp.py`, `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/supervisor.py`, `backend/app/modules/agents/hermes/worker_shim.py`, `backend/app/modules/agents/hermes/tool_disclosure.py`, `backend/app/modules/ai/thread_service.py`
- `backend/tests/test_migration_discipline.py`
- `backend/tests/test_blocker_coverage_479.py` (new)
- `backend/tests/test_hermes_local_budget_368.py`, `backend/tests/test_hermes_knowledge_read_343.py`
- `frontend/src/api/projectKnowledge.ts`, `frontend/src/api/generated` (regenerated)
- `frontend/src/components/fusion/DesignMapView.tsx`, `frontend/src/components/fusion/BlockerCoveragePanel.tsx` (new)
- `frontend/tests/479-blocker-coverage.mjs` (new, registered in `frontend/package.json`)
- `e2e/blocker_coverage_walk.mjs` (new)
- `docs/MODULES.md` (regenerated)

## Design constraints

- **No duplicated authority**: linked simulation reliability is always resolved live from `case_runs.read_run`, `quick_bounds.limiting_scan`, `dynamic_jobs.read_manifest` / `read_limit_checks`, or `draft.run_results`; never store a copy of Spec 470 coverage or Spec 473 bounds in `blocker_coverage_links`.
- **Missing data is never `"ok"`**: a missing/unreadable linked run, an `unchecked`/`not_usable` CFD run, a `quick_bounds` scan with missing inputs, or `residual_doubt_kind="missing_data"` MUST surface `"missing_data"` (Italian UI `"manca"` / `"Dati mancanti"`), never `"covered"` or `"ok"`.
- **Generic across projects and test articles**: `test_article` is a generic string (with common defaults `prototype`, `pilot`, `plant`, `component`); zero project-specific terms in schema, code, or tests.
- **Deterministic ranking**: blocker ranking ("least covered fundamental first") and KPI ordering (`productivity` → `resistance_durability` → `cost`) are pure deterministic functions.
- **Assistant writes are transparent and undoable**: every write via `jarvis_blocker_coverage_act` sets `written_by="assistant"`, records a transaction-atomic undo snapshot, and can be reverted in one click without breaking referential integrity.
- **7-tool surface cap preserved**: adding `blocker_coverage` to `jarvis_knowledge_read` and `jarvis_blocker_coverage_act` via tool discovery MUST NOT increase the default per-surface tool count above 7.

## Acceptance criteria

1. Additive migration `0045_blocker_coverage_map` creates `design_blockers`, `blocker_coverage_links`, `blocker_measurements`, and `blocker_coverage_undo` cleanly on fresh and migrated SQLite databases; `test_migration_discipline.py` passes.
2. Users can create, edit, filter by `test_article`, and retire blockers, link/unlink real simulation runs (`cfd_pipe_run`, `dynamic_run`, `steady_run`, `quick_bounds`, `literature_note`) with write-time validation of mandatory reference IDs, and add/edit/remove proposed measurements via both REST routes and `BlockerCoveragePanel.tsx`.
3. Live evidence resolution reads Spec 470 `run_quality` for linked `cfd_pipe_run`s, Spec 473 `limiting_scan` for linked `quick_bounds`, and pinned dynamic manifests/limit checks for `dynamic_run`s; any missing/unreadable run or `missing_data` residual doubt yields `coverage_level="missing_data"` and never `"covered"` or `"ok"`.
4. Blockers are deterministically ranked least-covered fundamental first, and KPI estimates are ordered `productivity` → `resistance_durability` → `cost` with explicit `"missing"` when absent.
5. `POST .../measurements/suggest-from-dynamic` calls `discriminating_experiment.rank` on 2–6 succeeded dynamic runs and returns ranked measurement proposals (or its typed refusal when runs are invalid/inseparable) without overwriting existing user measurements.
6. `jarvis_knowledge_read(view="blocker_coverage")` returns the ranked blockers, live reliability, residual doubts, KPI rows, and proposed measurements; `jarvis_blocker_coverage_act` is admitted by `_turn_tools` on blocker-coverage turns within the 7-tool cap and writes records tagged `written_by="assistant"` with working one-click undo (`POST .../undo/{undo_token}`), refusing parent-blocker undo (`409`) if user-authored children exist.
7. `scripts/gen_modules.py` reports zero new orphans, `scripts/generate_frontend_contracts.py --check` passes, and `test_hermes_local_budget_368.py` stays within the 7-tool cap.
8. Clean-profile AI browser walk (`e2e/blocker_coverage_walk.mjs`) from `/` via visible controls opens Project Basis → Mappa → Copertura blocchi, creates a fundamental blocker, links a real run + verifies missing-data honesty, checks KPI ordering, adds/edits/removes a proposed measurement, verifies assistant-written undo, with zero page errors and zero HTTP 5xx.

## Required tests

- `backend/tests/test_blocker_coverage_479.py`: migration + CRUD + retire + undo atomicity; live Spec 470 CFD coverage resolution (`usable`, `usable_with_warnings`, `not_usable`, missing run); live Spec 473 `quick_bounds` resolution (missing vs computed); dynamic run manifest/limit resolution; deterministic least-covered ranking; KPI ordering (`productivity` → `resistance_durability` → `cost`) with missing estimate honesty; `suggest-from-dynamic` reusing `discriminating_experiment.rank` (success + refusal); `jarvis_knowledge_read(view="blocker_coverage")` and `jarvis_blocker_coverage_act` + one-click undo.
- `frontend/tests/479-blocker-coverage.mjs`: static assertions for `DesignMapView` sub-tab switch (`Copertura blocchi`), `BlockerCoveragePanel`, KPI ordering, missing-data copy, `"scritto dall'assistente"` badge and undo control, and measurement suggestion button.

## Definition of done

Test gate green (`ruff`, `pytest`, `npm run build`, `generate_frontend_contracts.py --check`, `gen_modules.py`, `check_typecheck_ratchet.py`, `test_migration_discipline.py`), browser walk evidence attached, severe diff review GO (High risk: schema migration — requires two qualified reviews), STATUS row updated.
