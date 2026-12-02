# 410 — KPI-PREFERENCES-MEMORY-1

Status: merged
Depends on: 398

## Goal

A Design project remembers which KPIs the user cares about, in which direction (minimise or maximise) and with
which weight. The stored set has a numbered history: every change makes a new revision, any older revision can be
restored, and nothing is overwritten. The version comparison of spec 398 uses the stored set when the request gives
no objectives, and says so. The user can change the set in the "Confronta versioni" section, and the chat assistant
can change it through the existing governed workspace-action path, which applies it at once, shows one line in the
chat and offers undo.

## Why

Directive L20261127191802-5834, item 14 (KPI weights and preferences memory, updated from chat, restorable history,
one-line notice), and item 28, whose Pareto ranking is "with the maintainer's weights". Spec 398 takes the weights
only from each request, so they are retyped every time and the local model has to guess them. Stored weights make the
ranking the same in the panel and in chat, and turn "costs matter twice as much as productivity" into a durable,
reversible fact instead of a sentence lost in the thread.

### Reuse check (invariants 1 and 3)

- `workspaces/version_pareto.py` already defines the objective shape (`kpi`, `sense`, `weight`) and its validation;
  the stored set reuses that model, not a new one.
- `memory/service.py` keeps workspace-scoped assumption/parameter/decision records with a proposed → accepted →
  superseded lifecycle. It is not reused for storage: its records are free text with a promotion step, while a KPI
  set is one structured value that must apply immediately and be restorable by revision. Reusing it would need a
  fourth record kind, a structured payload column and a different lifecycle in every reader.
- `workspace_actions/service.py` is the governed path from chat to a write: typed request, provenance (`thread_id`,
  `interaction_id`), immediate or confirm tier, a stored outcome card shown in the chat, and undo. The chat path is a
  new `versions` surface there, with surface tools of the existing kind.
- `design_component_feature_history` is a revision-counter pattern for one row per component; the KPI set needs every
  revision kept, so it gets its own append-only table.
- External: no library is needed for an append-only revision list of a small JSON value.

## Code facts checked at `077acb4f`

- `backend/app/modules/workspaces/version_pareto.py::rank_versions` ranks versions from a list of objective dicts.
- `backend/app/modules/workspaces/version_pareto.py::ParetoRequest` is the route body with `version_ids` and
  `objectives`.
- `backend/app/modules/workspaces/version_pareto.py::pareto_for_project` collects KPIs for a project and ranks them.
- `backend/app/modules/workspaces/design_versions.py::post_design_version_pareto` and
  `backend/app/modules/workspaces/design_versions.py::get_design_version_pareto_kpis` are the Pareto routes.
- `backend/app/modules/workspace_actions/models.py::ActionRequest` validates `surface` (`process`, `bluecad`,
  `studio`) against its actions in `ActionRequest.actions_match_surface`.
- `backend/app/modules/workspace_actions/models.py::ActionOrigin` carries `kind`, `thread_id`, `interaction_id`.
- `backend/app/modules/workspace_actions/service.py::submit` dispatches by surface, refuses local actions without an
  `interaction_id` and deduplicates identical local calls with `find_local_duplicate`.
- `backend/app/modules/workspace_actions/service.py::apply`, `backend/app/modules/workspace_actions/service.py::undo`
  and `backend/app/modules/workspace_actions/service.py::_store` are the apply, undo and persistence points.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_handle_design_versions` is the read-view pattern.
- `backend/app/core/schema.py::CURRENT_SCHEMA_MIGRATION_ID` is `0040_consult_feedback` at this commit.
- `frontend/src/pages/DesignProject.tsx::DesignProject` renders the "Versions" fold with "Confronta versioni".

## Scope

In scope:
- **Storage.** Additive migration (new `CURRENT_SCHEMA_MIGRATION_ID`, digest/baseline in
  `backend/tests/test_migration_discipline.py` per `docs/MIGRATIONS.md`): table `design_kpi_preferences` with
  `project_id` (FK `workspaces.id`), `revision` (integer ≥ 1, unique per project), `objectives_json` (canonical JSON
  of the validated objective list), `digest`, `origin` (`user` or `chat`), `note` (≤ 200 chars, nullable),
  `restored_from_revision` (nullable), `action_id` (nullable, the workspace action that wrote it), `created_at`.
  Append-only: no UPDATE or DELETE of rows in this slice.
- **Service** (new `backend/app/modules/workspaces/kpi_preferences.py`):
  - `current(project_id)`: latest revision or None.
  - `history(project_id, limit)`: revisions newest first (at most 50), each with a one-line change summary computed
    against its predecessor ("weight of annualized_cost 1 → 2; added productivity (maximise)").
  - `save(project_id, objectives, origin, note, action_id=None)`: validates with the spec 398 objective rules (1–8
    objectives, known sense, weights ≥ 0 and not all zero, no duplicate KPI names); identical to the current set is
    a no-op that returns the current revision.
  - `restore(project_id, revision)`: appends a new revision equal to the old one with `restored_from_revision`.
  - The project must be a Design project (has rows in `design_project_versions`); a version's data workspace id
    resolves to its project. Unknown project is 404.
- **Routes** under the design-versions router: `GET .../design-versions/kpi-preferences` (current + history),
  `PUT .../design-versions/kpi-preferences` (body: objectives, note), `POST .../kpi-preferences/restore`
  (body: revision). Contracts regenerated.
- **Pareto.** `ParetoRequest.objectives` becomes optional. When absent or empty, the stored current set is used and
  the response carries `weights_source: {"kind": "stored", "revision": N}`; with explicit objectives it is
  `{"kind": "request"}`; with neither, the existing plain refusal (422) names the missing preferences. The message
  says "Best by your saved weights (rev N)" or "Best by the weights in this request". Stored KPIs absent from every
  version are reported as missing, as today.
- **Chat path.** New workspace-action surface `versions` with one action op `set_kpi_preferences`
  (`objectives`, optional `note`). `base_revision` is the current preference revision as a string, or `none` when
  nothing is stored; a mismatch is `stale`, as for other surfaces. Local origin is `immediate` tier: the outcome
  card's summary is the one-line change summary ("Pesi KPI aggiornati (rev 3): weight of annualized_cost 1 → 2"),
  `undo_available` is true, and undo appends a revision restoring the previous one (refused as `stale` when a later
  revision exists). Relay origin is `confirm` tier, as for BLUECAD. Hermes gets `jarvis_versions_read` (the
  current set and the available KPIs) and `jarvis_versions_act` (capabilities `jarvis.versions_read` /
  `jarvis.versions_act`), dispatched by the existing `_workspace_action_tool`, granted like the other surface tools
  only when the chat's page context is the Design project page (`surface="versions"`, `route_id="design-versions"`);
  the grant, not the model, names the surface and the project.
- **Hermes read.** `jarvis_knowledge_read(view="kpi_preferences")` returns current and the last 10 revisions, and
  `version_pareto` without objectives uses the stored set, so the local model never invents weights.
- **Frontend.** In "Confronta versioni": the KPI rows start from the stored set when it exists; a line
  "Pesi salvati: rev N (origine, data)"; a "Salva come preferenze" button (PUT); a collapsed "Cronologia pesi" list
  with each revision's change line and a "Ripristina" button. The existing chat action card renders the new surface
  with its summary and undo, with no new card type.

Out of scope (binding non-goals):
- Global (cross-project) default weights, preferences other than KPI objectives, learning weights from behaviour,
  extracting weights from chat text by code (the model proposes the typed action; code validates and applies).
- Pruning old revisions, robustness across scenario envelopes (PARK of spec 398), unit conversion, any simulation.

## Files likely touched

- `backend/app/core/schema.py` (or the owning `*_schema.py`), `backend/tests/test_migration_discipline.py`
- `backend/app/modules/workspaces/kpi_preferences.py` (new), `backend/app/modules/workspaces/version_pareto.py`,
  `backend/app/modules/workspaces/design_versions.py`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`,
  `backend/app/modules/agents/hermes/supervisor.py`, `backend/app/modules/agents/hermes/worker_shim.py` (tool lists),
  `backend/app/modules/ai/jarvis_context_models.py` (one route pair), `backend/tests/test_jarvis_context.py`
- `backend/tests/test_kpi_preferences.py` (new), existing Pareto and workspace-action tests where shapes change
- `frontend/src/pages/DesignProject.tsx`, `frontend/src/api/designProject.ts`, `frontend/src/api/generated`, the
  chat action-card component if it switches on surface, a static test under `frontend/tests/`
- the design-version e2e walk under `e2e/`

## Design constraints

- Deterministic, offline, no model call in any new code path. Same stored rows give byte-identical JSON.
- Append-only history; restore and undo create new revisions. No row is updated or deleted.
- Model output stays a typed proposal validated by code; the immediate tier follows the existing local-action policy
  (provenance required, duplicate calls collapse, undo available). Nothing is applied from free text.
- Reads of Pareto stay read-only (spec 398 criterion 6 still holds for `POST .../pareto`).
- No paths or secrets in responses; `note` passes the existing secret-like check and is refused otherwise.
- The `versions` surface leaves Process, BLUECAD and Studio action behaviour and their tests unchanged.

## Acceptance criteria

1. Saving a set creates revision 1; saving a different set creates revision 2; saving the same set again creates
   nothing and returns revision 2; history lists both with change lines.
2. Restoring revision 1 creates revision 3 equal to revision 1 with `restored_from_revision = 1`.
3. Invalid sets (no objectives, more than 8, unknown sense, negative or all-zero weights, duplicate KPI) are 422 with
   a plain reason and create no row.
4. `POST .../pareto` without objectives uses the stored set and reports `weights_source.kind = "stored"` with the
   revision; with objectives it reports `"request"`; with neither it is a 422 naming the missing preferences. The
   result equals a request carrying the stored objectives explicitly.
5. A local-origin `versions`/`set_kpi_preferences` action with a matching base revision is applied immediately,
   writes one revision with `origin = "chat"` and the `action_id`, and its summary is the one-line change; undo
   appends a revision equal to the previous one; undo after a later revision is refused as stale. A stale
   `base_revision` is refused without writing. Relay origin produces a confirm-tier proposal that writes nothing
   until Apply.
6. `jarvis_knowledge_read(view="kpi_preferences")` returns the same current set as the GET route; `version_pareto`
   without objectives returns the same front as the route.
7. The migration passes the migration-discipline test with an updated digest; existing Pareto, workspace-action and
   migration tests stay green.
8. In the browser, from a clean profile at `/`: open a Design project with two versions holding results, choose two
   KPIs, press "Salva come preferenze", reload the page and see the same rows and "rev 1"; change a weight, save,
   open "Cronologia pesi", press "Ripristina" on rev 1 and see rev 3.

## Required tests

- `backend/tests/test_kpi_preferences.py`: service and route tests for criteria 1–4 on a temporary data root with a
  Design project created through the design-versions API; workspace-action tests for criterion 5 with a fake local
  origin (thread and interaction rows created through existing helpers); Hermes view test for criterion 6.
- Migration discipline update for criterion 7.
- Frontend static test for "Salva come preferenze", "Cronologia pesi" and "Ripristina".
- UI walk for criterion 8 with evidence attached to the PR.

## Definition of done

Test gate green (see `AGENTS.md`), High-risk evidence (migration): coordinator severe review plus an independent
second-session full diff review, the migration exercised on a copy of a data root, browser walk evidence attached,
STATUS row moved to `merged` with the PR link, global default weights recorded as a PARK item in
`docs/FUTURE_IMPROVEMENTS.md`.
