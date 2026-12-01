# 407 — FLOWSHEET-SEGMENT-PROFILES-1

Status: in_review
Depends on: none

## Goal

Deterministic flow-path segment profiles (gas/O2 build-up, pH, temperature, and pressure) linked to ordered flowsheet segments for any persisted Process draft run, reporting the worst point for each quantity as `"segment N of the flowsheet"` (`"Segmento N del flowsheet"` in Italian UI), exposed via a read-only process-draft endpoint, a zero-new-property Hermes `jarvis_knowledge_read` view (`flowsheet_profiles`), and a collapsed `"Profili lungo il flowsheet"` section in `RunResults.tsx`.

## Why

Directive L20261127191802-5834, item 16 (profiles along the process linked to flowsheet segments: gas build-up, pH, temperature and pressure along the flow path; the worst point is reported as `"segment N of the flowsheet"`). This lets both the engineer and Hermes locate where oxygen/gas accumulates, pH drifts, temperature peaks, or pressure drops along a multi-segment flowsheet instead of scanning unordered stream tables. Axial sub-discretization inside a single continuous tube unit is PARKed as a later slice.

### Reuse check (invariants 1 and 3)

- Inside Jarvis:
  - `backend/app/modules/process_stack/results_view.py::build` already assembles every stream's `role`, `from`, `to`, `temperature`, `pressure`, `vapor_fraction`, and `culture` quantities (`dissolved_o2`, `ph`, `dic`, `biomass`, etc.) and every unit's `inlets`/`outlets`/`quantities`.
  - `backend/app/modules/process_stack/draft.py::run_results` and `backend/app/modules/process_stack/draft.py::get_run` already load a persisted run and its exact `draft_revision` document.
  - `backend/app/modules/process_stack/draft_routes.py::run_results` already serves `GET /workspaces/{workspace_id}/process-drafts/{draft_id}/runs/{run_id}/results`.
  - `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` and `_VIEW_ALLOWED_KEYS` already expose read-only engineering views reusing `workspace_id`, `draft_id`, and `job_id`.
  - `frontend/src/components/process/RunResults.tsx::ResultsWorkspace` already renders persisted run results and supports clickable tag navigation (`onSelectTag`).
  - No module orders flowsheet streams into numbered flow-path segments or computes worst-segment diagnostics for gas build-up, pH, temperature, and pressure.
- External: topological ordering of a small flowsheet graph (<= 200 streams/units) with deterministic recycle-edge breaking and min/max extremum extraction is ~120 lines of pure Python. Adding a graph/process library would violate Never #10. Zero new dependencies.

## Code facts checked at `b10d2402`

- `backend/app/modules/process_stack/results_view.py::build` produces `streams` (each with `role`, `from`, `to`,
  `temperature`, `pressure`, `vapor_fraction`, `culture`), `units`, `boundary`, `balances`, `findings`, and `kpis`.
- `backend/app/modules/process_stack/draft.py::get_run` and `backend/app/modules/process_stack/draft.py::run_results`
  load a persisted process run and its `draft_revision` document.
- `backend/app/modules/process_stack/draft_routes.py::run_results` serves
  `GET /workspaces/{workspace_id}/process-drafts/{draft_id}/runs/{run_id}/results`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS`,
  `backend/app/modules/agents/hermes/knowledge_read_tool.py::_VIEW_ALLOWED_KEYS`, and
  `backend/app/modules/agents/hermes/knowledge_read_tool.py::dispatch_knowledge_read_tool` register and dispatch
  read-only Hermes views without expanding the local MCP schema beyond spec 368 limits.
- `frontend/src/components/process/RunResults.tsx::ResultsWorkspace` renders the `Summary`, `Boundary`, `Streams`,
  and `Balances & findings` tabs for a `ResultsView` with `onSelectTag`.

## Scope

In scope:
- New pure read-only module `backend/app/modules/process_stack/segment_profiles.py`:
  - `order_flowsheet_segments(document, streams)`:
    - Deterministically orders material streams along the flow path starting from `feed` streams (`from is None`), advancing through downstream units via BFS/topological traversal with deterministic tie-breaking by `stream_tag`.
    - Handles recycle loops safely without infinite loops by tracking visited streams/units and breaking recycle edges at `Recycle` units (or lowest-indegree remaining stream when a closed loop has no external feed), assigning each stream a 1-based `segment_index` (`1..N`) and `segment_label` (`"segment N of the flowsheet"`).
  - `build_segment_profiles(run, document)`:
    - Calls `results_view.build(run, document)` so outcome, converged/last_iterate/not_solved status, units, and stream quantities come from the single canonical owner.
    - For each ordered segment (`segment_index`, `segment_label`, `stream_tag`, `role`, `from_unit`, `to_unit`), extracts numeric values (when present and finite; otherwise `None` with honest status/reason):
      - `gas_buildup`: dissolved O2 (`culture.dissolved_o2` or `culture.o2` or `culture.oxygen`) if present, else `vapor_fraction` (`basis: "dissolved_o2" | "vapor_fraction" | "unavailable"`), with `value` and `unit`.
      - `ph`: `culture.ph` if present, else `unavailable`.
      - `temperature`: stream `temperature` (`value`, `unit`).
      - `pressure`: stream `pressure` (`value`, `unit`).
    - Computes deterministic `worst_points` for each of the four properties (`gas_buildup`, `ph`, `temperature`, `pressure`):
      - `gas_buildup`: highest value along the flow path (`criterion = "maximum"`).
      - `ph`: largest absolute deviation from `7.0` (`criterion = "max_deviation_from_neutral"`), also reporting `min_ph` and `max_ph`.
      - `temperature`: highest temperature along the flow path (`criterion = "maximum"`), also reporting `min_value` and `max_value`.
      - `pressure`: lowest pressure along the flow path (`criterion = "minimum"`), also reporting `delta_from_inlet` when segment 1 has a pressure in the same unit.
      - Each available worst point includes `segment_index`, `segment_label` (`"segment N of the flowsheet"`), `stream_tag`, `from_unit`, `to_unit`, `value`, `unit`, and a concise `summary` string (e.g. `"Highest gas_buildup at segment 3 of the flowsheet (S3, PBR2 -> SEP1): 24.5 mg/L"`). When a property was not computed on any segment, reports `status = "unavailable"` with honest reason (never fabricating values).
    - Returns `FlowsheetProfileResponse` with `run_id`, `draft_revision`, `results_label` (`current` / `last_iterate` / `not_solved`), `segment_count`, `has_recycle`, `segments`, `worst_points`, and `summary_lines`.
  - Helper `run_profiles(workspace_id, draft_id, run_id)` reusing `draft.get_run` + `draft.load_revision`.
- Read-only HTTP route on `backend/app/modules/process_stack/draft_routes.py`:
  - `GET /workspaces/{workspace_id}/process-drafts/{draft_id}/runs/{run_id}/profiles` returning `build_segment_profiles` (404 on unknown workspace/draft/run).
- Hermes read tool (`backend/app/modules/agents/hermes/knowledge_read_tool.py` + `broker_mcp.py`):
  - Add view `"flowsheet_profiles"` to `_ALLOWED_VIEWS`, `_VIEW_ALLOWED_KEYS` (`{"view", "workspace_id", "draft_id", "job_id"}`, where `job_id` holds `run_id`), and `_KNOWLEDGE_READ_TOOL` enum in `broker_mcp.py` — **zero new MCP schema properties** (preserving spec 368 local first-step budget).
  - Returns the deterministic `FlowsheetProfileResponse` (bounded and scrubbed).
- Frontend:
  - Add TypeScript types and `getRunProfiles` helper in `frontend/src/api/processDraft.ts` (if needed) plus a pure client-side helper or profile table rendered inside a collapsed `<details className="results-profiles">` section titled `"Profili lungo il flowsheet"` in `frontend/src/components/process/RunResults.tsx` (below the tab content when `view` has streams, keeping all four existing `TABS` literal strings untouched):
    - Shows the worst-point badges (`"Segmento N del flowsheet"`) for gas/O2 build-up, pH, temperature, and pressure (or `"non calcolato"` when unavailable), and an ordered segment table (`Segmento`, `Corrente`, `Da → A`, `Gas / O2`, `pH`, `T`, `P`) with clickable stream/unit buttons wired to `onSelectTag`.
  - Add static frontend test `frontend/tests/407-flowsheet-segment-profiles.mjs` and add it to the `build` chain in `frontend/package.json`.
- Update `backend/app/modules/process_stack/module.toml` entrypoints, regenerate `docs/MODULES.md`, and add a PARK item in `docs/FUTURE_IMPROVEMENTS.md` for intra-unit axial discretization.

Out of scope (binding non-goals):
- Axial sub-discretization inside a single continuous reactor/pipe unit: PARK in `docs/FUTURE_IMPROVEMENTS.md`.
- Interactive 2D profile charts or canvas overlays on the flowsheet diagram: PARK in `docs/FUTURE_IMPROVEMENTS.md`.
- Schema migrations, AI/model calls, GPU work, or new Python/npm dependencies.

## Files likely touched

- `backend/app/modules/process_stack/segment_profiles.py` (new), `backend/app/modules/process_stack/module.toml`
- `backend/app/modules/process_stack/draft_routes.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/tests/test_flowsheet_segment_profiles_407.py` (new), `backend/tests/test_hermes_knowledge_read_343.py`
- `frontend/src/api/processDraft.ts`, `frontend/src/components/process/RunResults.tsx`
- `frontend/tests/407-flowsheet-segment-profiles.mjs` (new), `frontend/package.json`
- `docs/FUTURE_IMPROVEMENTS.md`, `docs/MODULES.md` (regenerated)

## Design constraints

- Strictly read-only, deterministic, offline, zero schema migrations, zero external dependencies.
- Zero new properties added to the `jarvis_knowledge_read` MCP input schema (reuse `workspace_id`, `draft_id`, `job_id` so spec 368 local first-step token budget stays intact).
- Closed recycle loops must terminate deterministically without infinite traversal, and uncomputed properties (e.g. missing pH or dissolved O2) must report `unavailable` rather than fabricating zeros.
- Existing `ResultsWorkspace` tab labels (`Summary`, `Boundary`, `Streams`, `Balances & findings`) stay unchanged so existing frontend tests and walks remain green.

## Acceptance criteria

1. `GET /workspaces/{workspace_id}/process-drafts/{draft_id}/runs/{run_id}/profiles` orders a multi-unit serial flowsheet from feed to product (`segment 1`, `segment 2`, ..., `segment N`) and reports the exact worst segment for `gas_buildup` (maximum O2 / vapor fraction), `ph` (largest deviation from 7.0), `temperature` (maximum), and `pressure` (minimum) with `"segment N of the flowsheet"` in `segment_label` and `summary`.
2. A flowsheet with a closed recycle loop (`Recycle` unit or cycle with no feed) terminates deterministically with `has_recycle=True`, assigns every material stream a unique `segment_index`, and never loops.
3. When a run did not compute pH or dissolved O2 (or was `not_solved`), `worst_points` marks those properties `unavailable` with an honest reason instead of fabricating `0`.
4. `jarvis_knowledge_read(view="flowsheet_profiles", workspace_id=..., draft_id=..., job_id=run_id)` returns the deterministic segment profiles matching the HTTP route without adding any new property to the `jarvis_knowledge_read` MCP schema.
5. `RunResults.tsx` renders the collapsed `"Profili lungo il flowsheet"` section with `"Segmento N del flowsheet"` worst points and clickable segment links, passing static frontend tests and a clean-profile browser walk with zero console/page/HTTP errors.

## Risk

Medium (new read-only process profile module, draft read route, Hermes read view reusing existing schema properties, and collapsed UI section in `RunResults.tsx`; no schema migration, no security, egress or supervisor change). Requires CI green on the exact head, one coordinator severe diff review, and a passing exact-head clean-profile browser walk.
