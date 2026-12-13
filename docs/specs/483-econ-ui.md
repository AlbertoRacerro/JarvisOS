# 483 — ECON-UI-1: Costi view and AI read/write tools on the 393 economics backend

Status: ready
Depends on: —

## Goal

Connect the existing deterministic techno-economic analysis backend (`backend/app/modules/economics`, Spec 393) to:
1. A **"Costi"** stage in the Design workspace (`DesignProject.tsx` → `DesignEconomicsPanel.tsx`), bound to the active Design version's `data_workspace_id`, so engineers can edit assumptions, CAPEX items (including linking to the version's Design components), and OPEX items, run stateless dry-run evaluations (`POST /evaluate`), save changes (`PUT`), and inspect annualized costs, completeness/missing-cost alerts, and ranked hotspots.
2. Governed Hermes AI tools (`jarvis_economics_read` and `jarvis_economics_act`) within the 7-tool surface cap, with `"scritto dall'assistente"` provenance and one-click undo (`POST /workspaces/{workspace_id}/economics/undo/{undo_token}`).

This clears the Spec 480 `economics` `[backend_only]` entries (maintainer answer Q1 in `L20261210152929-a9d3`) and lays the exact per-version UI foundation that `ECON-PROFILES-1` (V0 prototype vs V1 target should-cost) extends next.

## Why

Maintainer directives `L20261210100849-533c` (Lane A item 9) and `L20261210152929-a9d3` (Q1) require wiring the existing Spec 393 economics backend (`GET`, `PUT`, `POST /evaluate`) to both the UI and AI tools rather than leaving it unreachable. Putting **Costi** as a Design stage keyed on `active.data_workspace_id` means each Design version already holds its own economics model without introducing a second profile concept.

## Removes or replaces

Removes the temporary `[backend_only]` entries in `backend/app/modules/economics/module.toml` once all three routes (`GET /workspaces/{workspace_id}/economics`, `PUT /workspaces/{workspace_id}/economics`, `POST /workspaces/{workspace_id}/economics/evaluate`) and `routes.py` have both frontend and AI-tool consumers. Replaces no existing screen or backend owner.

## What you will see

- In **Design → Costi**, vedo il modello economico della versione attiva del progetto: ipotesi economiche (valuta, vita utile, metodo di ammortamento lineare o CRF, tasso di sconto, contingenza %, manutenzione periodica %, ore/anno), tabella CAPEX (con collegamento opzionale ai componenti Design della versione), tabella OPEX (costo annuo diretto o tariffa × consumo annuo), valutazione di prova (*Simula senza salvare*) e salvataggio (*Salva*).
- Sotto i controlli vedo subito il riepilogo deterministico: CAPEX totale (acquistato, installato, con contingenza), CAPEX annualizzato, OPEX annuo per sottocategoria, costo annuo totale, gli hotspot ordinati e gli avvisi espliciti per ogni voce o componente senza costo (mai nascosti o mostrati come completo).
- Quando l'assistente modifica il modello tramite `jarvis_economics_act`, la schermata mostra il badge **"scritto dall'assistente"** con il pulsante **Annulla** in un clic per ripristinare la versione precedente del modello.

## Code facts checked at `b7ca0b42`

- `backend/app/modules/economics/routes.py` exposes `GET /workspaces/{workspace_id}/economics`, `PUT /workspaces/{workspace_id}/economics`, and `POST /workspaces/{workspace_id}/economics/evaluate`, returning `WorkspaceEconomicsResponse` and `EconomicsEvaluation`.
- `backend/app/modules/economics/models.py` defines `EconomicsAssumptions`, `CapexItem` (`category`, `quantity`, `unit_cost`, `installation_factor`, `lifetime_years`, `component_id`, `notes`), `OpexItem` (`subcategory`, `annual_cost`, `unit_rate`, `annual_usage`, `unit_label`, `notes`), `EconomicsModelInput`, `EconomicsEvaluation` (`is_complete`, `missing_items`, `capex_hotspots`, `opex_hotspots`, `opex_subcategory_hotspots`, `annualized_hotspots`, `hotspot_summary`, `headline`), and `WorkspaceEconomicsResponse`.
- `backend/app/modules/economics/service.py` stores the model atomically at `build_paths().economics_model_file(workspace_id)` (`model.json`), checks workspace existence via `ensure_workspace_exists`, and resolves Design components via `list_workspace_design_components` (checking `design_project_versions.data_workspace_id` first, then `project_id` + `active = 1`).
- `backend/app/modules/economics/module.toml` currently lists all three routes and `routes.py` under `[backend_only]` (`pending maintainer decision (480)`).
- `frontend/src/pages/designView.ts` defines `STAGES`, `STAGE_SLUG`, `STAGE_NODE`, `readDesignView`, and `designViewHref`.
- `frontend/src/app/designTargets.ts` defines `DESIGN_TARGETS`, `DesignStageName`, and `DESIGN_STAGE_POSTCONDITIONS`.
- `frontend/src/pages/DesignProject.tsx` renders the Design stage bar (`STAGES.map(...)`) and stage-specific panels (`DesignOpticsPanel`, `DesignDynamicPanel`, `DesignMotionPanel`), passing `workspaceId={active.data_workspace_id}`.
- `backend/app/modules/agents/hermes/tool_disclosure.py::TOOL_AREAS` (`"costs_versions"`) already exists for cost/version tools (`jarvis_versions_read`, `jarvis_versions_act`, `jarvis_decide`).
- `backend/app/modules/agents/hermes/broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, and `backend/app/modules/ai/thread_service.py::_install_surface_grants`, `backend/app/modules/ai/thread_service.py::_turn_tools`, `backend/app/modules/ai/thread_service.py::_TOOL_ACTIVITY` own Hermes tool schemas, allowlists, surface grants, capability dispatch, and the 7-tool per-turn surface cap (`backend/tests/test_hermes_local_budget_368.py`, `backend/tests/test_hermes_runtime.py`).

## Design

### 1. Backend extensions (additive, no SQLite migration)

Keep all economics storage in the existing per-workspace file directory (`build_paths().economics_model_file(workspace_id).parent`), requiring no SQLite schema migration:

- **Active-version workspace resolution** (`backend/app/modules/economics/service.py::resolve_economics_workspace_id(connection, workspace_id)`):
  - If `workspace_id` matches a `design_project_versions.data_workspace_id`, return `workspace_id`.
  - Else if `workspace_id` matches a `design_project_versions.project_id` with `active = 1`, return that active version's `data_workspace_id`.
  - Else return `workspace_id`.
  - Used by Hermes tools (`jarvis_economics_read`, `jarvis_economics_act`) so chat and `DesignProject` (`active.data_workspace_id`) always target the same Design version.
- **Provenance and atomic single-step assistant undo** (`backend/app/modules/economics/service.py` & `models.py`):
  - Persist `written_by: Literal["user", "assistant"] = "user"` inside `model.json` (defaulting to `"user"` when absent in legacy `model.json` files) so `GET /workspaces/{workspace_id}/economics` preserves `"scritto dall'assistente"` and `undo_token` across page reloads.
  - Extend `WorkspaceEconomicsResponse` with optional additive fields (all default `None` / `"user"` for backward compatibility with existing `model.json` files):
    - `written_by: Literal["user", "assistant"] = "user"`
    - `undo_token: str | None = None` (non-null only when `written_by == "assistant"` and an undo snapshot exists)
  - Store the undo snapshot in a sibling file `economics_undo.json` next to `model.json` (atomic temp-file + `os.replace`) containing `{undo_token, created_at, previous_exists, previous_payload}`.
  - When a user saves via `PUT /workspaces/{workspace_id}/economics`, set `written_by = "user"` in `model.json` and clear any pending assistant undo snapshot (`undo_token = None`).
  - When the assistant writes via `jarvis_economics_act`, persist the previous file state to `economics_undo.json` with a fresh `undo_token` (UUID4 hex), save the new `model.json` with `written_by = "assistant"`, and log an audit event (`EconomicsModelUpdated` with `actor="assistant"`).
  - Add route `POST /workspaces/{workspace_id}/economics/undo/{undo_token}` (`response_model=WorkspaceEconomicsResponse`):
    - Verifies `undo_token` matches `economics_undo.json` (returns `404` if no undo snapshot or token mismatch / already consumed).
    - Atomically restores `previous_payload` (or removes `model.json` if `previous_exists` is false), removes `economics_undo.json`, logs `EconomicsModelUndone`, and returns the restored `WorkspaceEconomicsResponse`.
- **Clear `module.toml` `[backend_only]`**:
  - Remove `[backend_only]` from `backend/app/modules/economics/module.toml` so `scripts/gen_modules.py` records all 4 economics routes (`GET`, `PUT`, `POST /evaluate`, `POST /undo/{undo_token}`) and `routes.py` as wired.

### 2. Frontend: Design → Costi (`DesignEconomicsPanel.tsx`)

- **Stage wiring**:
  - Add `"Costi"` to `STAGES` in `frontend/src/pages/designView.ts` with `STAGE_SLUG["Costi"] = "costs"` and `STAGE_NODE["Costi"] = "Parameters"`.
  - Add `"design.stage.costs"` (`role: "button", name: "Costi"`) and `"design.panel.costs"` (`role: "region", name: "Costi"`) to `DESIGN_TARGETS`, `DesignStageName`, and `DESIGN_STAGE_POSTCONDITIONS` in `frontend/src/app/designTargets.ts` (bringing `"Costi"` under `e2e/design_discovery_walk.mjs` target coverage).
  - Update `STAGE_TARGET`, `stageHelp`, and the stage panel switch in `frontend/src/pages/DesignProject.tsx` to include `"Costi"` and mount `DesignEconomicsPanel`, passing `workspaceId={active.data_workspace_id}` and `components={components}` (the active version's Design components for the optional `component_id` link dropdown).
  - Update `frontend/tests/229-design-process-unification.mjs` (`stages` list) so its `deepEqual` assertions against `STAGES` and `DESIGN_STAGE_POSTCONDITIONS` include `"Costi"`.
- **Typed API client (`frontend/src/api/economics.ts`)**:
  - `getWorkspaceEconomics(workspaceId)` → `GET /workspaces/{workspace_id}/economics`
  - `putWorkspaceEconomics(workspaceId, payload)` → `PUT /workspaces/{workspace_id}/economics`
  - `evaluateWorkspaceEconomics(workspaceId, payload)` → `POST /workspaces/{workspace_id}/economics/evaluate`
  - `undoWorkspaceEconomics(workspaceId, undoToken)` → `POST /workspaces/{workspace_id}/economics/undo/{undo_token}`
- **`frontend/src/pages/DesignEconomicsPanel.tsx`**:
  - Loads `getWorkspaceEconomics(workspaceId)` on mount / version switch (`key={active.id}`).
  - **Assistant provenance banner**: when `response.written_by === "assistant"`, displays the `"scritto dall'assistente"` badge and a one-click `"Annulla"` button wired to `undoWorkspaceEconomics`, refreshing the form and evaluation on click.
  - **Assumptions form**: currency, `default_lifetime_years`, `depreciation_method` (`straight_line` | `crf`), `discount_rate`, `contingency_pct`, `periodic_maintenance_pct`, `operating_hours_per_year`.
  - **CAPEX table**: add, edit, and delete rows (`name`, `category`, `quantity`, `unit_cost` nullable, `installation_factor`, `lifetime_years` nullable, optional `component_id` select from version components, `notes`).
  - **OPEX table**: add, edit, and delete rows (`name`, `subcategory`, `annual_cost` nullable OR `unit_rate` + `annual_usage` + `unit_label`, `notes`).
  - **Actions**:
    - `"Simula senza salvare"` calls `POST /evaluate` and updates the displayed evaluation preview with a clear `"Anteprima non salvata"` indicator without modifying saved state.
    - `"Salva"` calls `PUT` and persists the model, updating saved timestamp and evaluation.
  - **Deterministic evaluation results**:
    - Headline banner + completeness status (`Completo` vs `Incompleto — N voci mancanti`).
    - Explicit missing-items list (`evaluation.missing_items`) showing every uncosted CAPEX/OPEX item or uncosted Design component (never hidden or marked complete).
    - Summary KPIs: purchased CAPEX, installed CAPEX, contingency, CAPEX with contingency, annualized CAPEX, periodic maintenance, total annual OPEX, total annualized cost.
    - OPEX by subcategory table and ranked cost hotspots (`annualized_hotspots`, `capex_hotspots`, `opex_hotspots`, `hotspot_summary`).

### 3. Hermes AI tools (within 7-tool cap)

- **Tools in `backend/app/modules/agents/hermes/broker_mcp.py`**:
  - Keep both tool schemas compatible with `compact_tool_schemas` (no `maxLength` or `additionalProperties` after compaction, verified by `backend/tests/test_hermes_local_budget_368.py`), and update the expected `tools/list` names in `backend/tests/test_hermes_runtime.py::test_mcp_protocol_discloses_only_broker_tool`.
  - `jarvis_economics_read`: reads the active version's economics model and deterministic evaluation (`get_workspace_economics_response` after `resolve_economics_workspace_id`). Optional `include_components: bool = True` returns the version's Design components so the assistant can link `component_id`s accurately.
  - `jarvis_economics_act`: applies structured deterministic mutations (`op`):
    - `evaluate`: stateless dry-run evaluation of a proposed patch/model without saving.
    - `set_assumptions`: updates specified fields of `assumptions` and saves (`written_by="assistant"`, creates undo snapshot).
    - `upsert_capex_item` / `remove_capex_item`: adds or updates (by `id`) or removes a CAPEX item and saves.
    - `upsert_opex_item` / `remove_opex_item`: adds or updates (by `id`) or removes an OPEX item and saves.
    - `replace_model`: replaces the full `EconomicsModelInput` and saves.
    - Returns `{workspace_id, written_by, undo_token, model, evaluation}` (or `{workspace_id, dry_run: true, evaluation}` for `evaluate`).
- **Governance & registration**:
  - Add `"jarvis.economics_read"` (`action_class="READ"`) and `"jarvis.economics_act"` (`action_class="PROPOSE"`) descriptors, allowlist entries, and dispatch in `backend/app/modules/agents/hermes/supervisor.py`, `worker_shim.py`, and `provenance.py`.
  - In `backend/app/modules/ai/thread_service.py`:
    - Issue `jarvis.economics_read` and `jarvis.economics_act` grants in `_install_surface_grants` across all surfaces (including `"none"`, alongside `jarvis.calc_run`) so `supervisor.py::dispatch_tool` always finds a live `grant_id` whenever `_turn_tools` admits them.
    - Add `"jarvis_economics_read"` and `"jarvis_economics_act"` labels to `_TOOL_ACTIVITY`.
    - In `_turn_tools`: check economics keywords (`{"cost", "costs", "costo", "costi", "capex", "opex", "tea", "economics", "economico", "budget", "hotspot", "hotspots", "depreciation", "ammortamento", "price", "prices", "prezzo", "prezzi"}`) **before** `retrieval` and at the front of `specialized` (ahead of `patent_read`, `repo_read`, `paper_search`), so economics questions (including ones mentioning "saved project cost record" or "retrieve workspace budget") reliably admit `["economics_read", "economics_act"]` without being shadowed by `retrieval` or truncated by `names[:7]`, while preserving `len(names) <= 7` across all surfaces (`test_hermes_local_budget_368.py`).
  - Add `"jarvis_economics_read"` and `"jarvis_economics_act"` to `TOOL_AREAS["costs_versions"]["tools"]` in `backend/app/modules/agents/hermes/tool_disclosure.py`.

## Invariants

- **Deterministic math stays in `economics/service.py`**: the frontend and AI tools never compute CAPEX/OPEX/annualized totals or hotspots locally; they always render or report `EconomicsEvaluation` from the backend.
- **Missing costs are never masked**: `is_complete=False` and `missing_items` are always surfaced prominently when any item lacks a cost or any Design component is uncosted.
- **No SQLite migration**: undo state (`economics_undo.json`) and `written_by` live in/alongside `model.json` via atomic temp-file replacement; existing `model.json` files load cleanly with defaults (`written_by="user"`, `undo_token=None`).
- **Assistant writes are transparent and undoable**: every mutating `jarvis_economics_act` call sets `written_by="assistant"` and returns a valid `undo_token` that restores the exact prior state in one click.
- **7-tool cap preserved**: default turns on every surface still expose at most 7 tools (`test_hermes_local_budget_368.py` passes).
- **Generic across projects**: zero private project names, organism names, or domain-specific cost fixtures anywhere in code, tests, or docs.

## Acceptance criteria

1. `GET`, `PUT`, `POST /evaluate`, and `POST /undo/{undo_token}` work end-to-end; `backend/app/modules/economics/module.toml` has no `[backend_only]` entries and `scripts/gen_modules.py` reports all economics routes and `routes.py` as wired with zero new orphans.
2. In Design → **Costi**, a user can edit assumptions, add/edit/remove CAPEX items (optionally linked to a Design component) and OPEX items (both direct annual cost and rate × usage), preview via *Simula senza salvare* without persisting, and persist via *Salva*, seeing live totals, hotspots, and explicit missing-cost warnings.
3. Switching Design versions loads the selected version's own economics model (`active.data_workspace_id`), and `resolve_economics_workspace_id` ensures `jarvis_economics_read` / `jarvis_economics_act` target the same active version workspace.
4. `jarvis_economics_read` returns the active version's model, evaluation, and Design components; `jarvis_economics_act` supports `evaluate`, `set_assumptions`, `upsert_capex_item`, `remove_capex_item`, `upsert_opex_item`, `remove_opex_item`, and `replace_model`, tags writes `written_by="assistant"`, and `POST .../undo/{undo_token}` restores the exact prior state (and returns `404` on invalid/reused token).
5. `_turn_tools` admits `jarvis_economics_read` and `jarvis_economics_act` on cost-related questions while keeping `len(names) <= 7` on all surfaces (`test_hermes_local_budget_368.py` passes).
6. Clean-profile AI browser walk (`e2e/econ_ui_walk.mjs`) from `/` via visible controls opens Design → Costi, adds a CAPEX item (initially without unit cost to verify incomplete warning, then with unit cost) and an OPEX item, runs *Simula senza salvare*, saves, verifies totals and hotspots, triggers an offline deterministic assistant write (invoking the backend `jarvis_economics_act` handler directly against the same data root without a live LLM), reloads Design → Costi to verify the `"scritto dall'assistente"` badge persists from `model.json`, and clicks one-click *Annulla* undo to verify exact restoration, with zero page errors and zero HTTP 5xx.

## Required tests

- `backend/tests/test_econ_ui_483.py`: `resolve_economics_workspace_id` (direct data workspace, project active version, standalone); `written_by` + `undo_token` persistence across reload (assistant write → undo restores exact previous state or empty model → second undo returns 404 → user `PUT` clears assistant undo); `jarvis_economics_read` and `jarvis_economics_act` (`evaluate` dry-run without mutation, `set_assumptions`, `upsert/remove` CAPEX & OPEX, `replace_model`); `_install_surface_grants` + `_turn_tools` economics precedence over `retrieval`/other specialized tools and 7-tool cap.
- Existing tests updated: `backend/tests/test_hermes_runtime.py` (`test_mcp_protocol_discloses_only_broker_tool`) and `frontend/tests/229-design-process-unification.mjs` (`stages` list includes `"Costi"`).
- `frontend/tests/483-econ-ui.mjs`: static assertions for `"Costi"` stage in `designView.ts` / `designTargets.ts` / `DesignProject.tsx`, `DesignEconomicsPanel.tsx` controls (`Simula senza salvare`, `Salva`, missing-cost rendering, `"scritto dall'assistente"` badge, one-click undo), and `frontend/src/api/economics.ts` route paths.
- `e2e/econ_ui_walk.mjs`: clean-profile browser walk covering the full Costi workflow and assistant undo.

## Definition of done

Test gate green (`ruff`, `pytest`, `npm run build`, `generate_frontend_contracts.py --check`, `gen_modules.py`, `check_typecheck_ratchet.py`, `test_hermes_local_budget_368.py`), browser walk evidence attached, severe diff review GO (Medium risk: no SQLite migration), STATUS row updated.
