# 405 — FMEA-REGULATION-LINKS-1

Status: in_review
Depends on: none

## Goal

Deterministic per-component FMEA failure-mode checklists and regulation-impact lookup: surface known engineering failure modes whenever a Design component is inspected or changed, link components and materials to governing `standard_regulation` requirements, and given a regulation or proposed new rule, find every affected component and decision in the active Design version.

## Why

Directive L20261127191802-5834, item 31 (failure-mode and regulation links per component type: known failure modes per component surface as a checklist when a component is introduced or changed; materials and components link to the regulations that govern them, so a new rule finds every affected part and decision). This is the first slice: a generic built-in engineering FMEA catalog over standard component types, deterministic matching against existing `design_components`, `requirements` (`basis_kind="standard_regulation"`), `decisions` and `flowsheet_edges`, plus Hermes read views and a collapsed inspector section on the Design screen. Pack-supplied domain FMEA catalogs and persistent FMEA sign-off records are PARKed as later slices.

### Reuse check (invariants 1 and 3)

- Inside Jarvis:
  - `backend/app/modules/modeling/models.py::RequirementBasisKind` already defines `"standard_regulation"` for regulatory requirements stored in `requirements`, and `DecisionRead` stores project decisions in `decisions`.
  - `backend/app/modules/workspaces/design_components.py` owns version-scoped `design_components` (with `source_draft_id`, `source_unit_id`, `geometry_candidate_id`) under `/workspaces/{project_id}/design-versions/{version_id}/components`.
  - `backend/app/modules/flowsheet/models.py` and `backend/app/modules/flowsheet/freshness.py` already store and traverse `flowsheet_edges` between `requirement`, `decision`, and `bluecad_candidate` nodes (`preview_change_impact_from_connection` returns `affected_decisions`).
  - `backend/app/modules/agents/hermes/knowledge_read_tool.py` (`jarvis_knowledge_read`) already exposes read-only engineering views (`change_impact`, `design_versions`, `version_diff`, `version_pareto`, etc.).
  - `frontend/src/pages/DesignProject.tsx` already renders the component Inspector (`#design-pane-inspector`) when a component is selected.
  - No module owns per-component FMEA failure-mode checklists or regulation-to-component/decision impact lookup.
- External: standard FMEA failure-mode checklists for generic chemical/mechanical component types (pipe, pump, vessel, heat exchanger, valve, joint/fitting, sensor, structure) are small, static, textbook tables (~40 rows). Adding a third-party reliability/FMEA package would add a dependency without providing Jarvis workspace/flowsheet/regulation linking. No dependency is added.

## Code facts checked at `1c55f7ed`

- `backend/app/modules/modeling/models.py::RequirementBasisKind` includes `"standard_regulation"`;
  `backend/app/modules/modeling/models.py::DecisionRead` carries `status` and `basis_lifecycle_state`.
- `backend/app/core/schema.py` defines the `design_components`, `design_component_units`, `design_component_geometry`
  and `requirements` tables (`workspace_id`, `basis_kind`, `status`, `statement`, `rationale`, `notes`).
- `backend/app/modules/workspaces/design_components.py::router` has prefix
  `/workspaces/{project_id}/design-versions/{version_id}/components`.
- `backend/app/modules/workspaces/design_versions.py::router` has prefix `/workspaces/{project_id}/design-versions`.
- `backend/app/modules/flowsheet/freshness.py::preview_change_impact_from_connection` collects `affected_decisions` from
  `flowsheet_edges`; `backend/app/modules/flowsheet/service.py::build_flowsheet_graph_from_connection` builds the graph.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` and
  `backend/app/modules/agents/hermes/knowledge_read_tool.py::_VIEW_ALLOWED_KEYS` register read-only views.
- `frontend/src/pages/DesignProject.tsx` renders `#design-pane-inspector` with component details and folds for the
  selected `ComponentRead`.

## Scope

In scope:
- New pure + SQLite read-only module `backend/app/modules/engineering/fmea_regulations.py`:
  - Canonical generic engineering component types: `pipe`, `pump`, `vessel`, `heat_exchanger`, `valve`, `joint`, `sensor`, `structure`, plus `general` fallback.
  - Deterministic built-in FMEA failure-mode catalog (`FMEA_CATALOG`): at least 3 textbook failure modes per canonical component type (each with stable `failure_mode_id`, `component_type`, `mode`, `mechanism`, `effect`, `detection`, `mitigation_check`, `severity`: `"high" | "medium" | "low"`). Generic engineering content only; no private project terms.
  - Deterministic component-type classifier `classify_component_types(name, unit_type=None, explicit_type=None)`:
    - Uses `explicit_type` if provided (validating against known types, raising `ValueError` on unknown type).
    - Otherwise combines process `unit_type` mapping (`PhotobioreactorT1`/`PipeSegment` → `pipe`, `Pump` → `pump`, `HeatExchanger` → `heat_exchanger`, `Valve` → `valve`, `Mixer`/`Splitter` → `joint`, `Vessel`/`Tank`/`Reactor` → `vessel`) with case-insensitive word-boundary keyword matching (English + Italian engineering terms) on the component `name`.
    - Falls back to `("general",)` when nothing matches (honest fallback, never silently guessing a specific equipment type).
  - `component_fmea_and_regulations(conn, project_id, version_id, component_id, *, component_type=None, material=None)`:
    - Loads the component from `design_components` (and optional `design_component_units` / `design_component_geometry` + process unit type if present). Raises lookup error if missing.
    - Returns `detected_types`, `fmea_checklist` (deduplicated modes for `detected_types`), and `governing_regulations`: non-retired `requirements` with `basis_kind = "standard_regulation"` in the version's `data_workspace_id` (and `project_id` if distinct) matched deterministically by:
      1. `flowsheet_edges` path linking `requirement:<id>` to `bluecad_candidate:<geometry_candidate_id>` (`match_reason="flowsheet_edge"`),
      2. word-boundary match of component name (`match_reason="component_name"`),
      3. word-boundary match of detected component type keywords (`match_reason="component_type"`), or
      4. word-boundary match of optional `material` parameter (`match_reason="material_match"`).
  - `regulation_impact(conn, project_id, version_id, *, requirement_id=None, rule_text=None, component_types=None, materials=None)`:
    - Requires at least one of `requirement_id` or non-empty `rule_text` (or `component_types`/`materials`).
    - When `requirement_id` is provided, loads the requirement (must exist in the version/project workspace) and uses its `statement + rationale + notes` as the rule text, plus checks `flowsheet_edges` via `preview_change_impact_from_connection` (if the node is in the graph) for directly linked decisions and candidates.
    - Infers matched component types from `component_types` + keyword matching on the rule text, and matches `materials` (if given) plus word-boundary tokens against all components in the version and all active `decisions` in the workspace.
    - Returns `rule_summary`, `requirement_id`, `matched_component_types`, `matched_materials`, `affected_components` (each with `component_id`, `component_name`, `detected_types`, `match_reasons`), and `affected_decisions` (each with `decision_id`, `title`, `status`, `match_reasons`).
- Routes (read-only):
  - `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/fmea` (optional query params `component_type`, `material`) on `design_components.py`.
  - `POST /workspaces/{project_id}/design-versions/{version_id}/regulation-impact` on `design_versions.py`.
- Hermes read tool (`backend/app/modules/agents/hermes/knowledge_read_tool.py` + `broker_mcp.py`):
  - Add views `fmea_checklist` (params `workspace_id`, `version_id`, `node_ref="component:<id>"`) and `regulation_impact` (params `workspace_id`, `version_id`, optional `node_ref="requirement:<id>"`, optional `query` as rule text). The views reuse the existing `node_ref` and `query` parameters instead of adding new ones, because the spec 368 local first-step size guard leaves no room for more properties; explicit type and material filters stay on the HTTP routes.
- Frontend:
  - API helpers in `frontend/src/api/designProject.ts`.
  - Collapsed `<details className="design-project__fold">` titled `"FMEA e normative"` in `frontend/src/pages/DesignProject.tsx` inside `#design-pane-inspector` when a component is selected:
    - Lazily loads `GET .../components/{component_id}/fmea` on open (and refreshes when the selected component changes while open).
    - Shows detected component type(s), FMEA checklist items (mode, effect, mitigation check, severity), and linked governing regulations (or `"Nessuna normativa collegata"`).
    - Includes a compact `"Impatto nuova norma"` form (text input + `"Verifica impatto"` button) calling `POST .../regulation-impact` and displaying affected components and affected decisions.
  - Static frontend test `frontend/tests/405-fmea-regulation-links.mjs` added to the `build` chain in `frontend/package.json`.
- Browser walk: extend `e2e/design_discovery_walk.mjs` (or add a focused step in `e2e/design_version_pareto_walk.mjs` where a Design component is created/selected) to open `"FMEA e normative"` on a component, verify FMEA failure modes render, run `"Impatto nuova norma"`, and confirm zero console/page/HTTP errors.
- Update `backend/app/modules/engineering/module.toml` entrypoints, regenerate `docs/MODULES.md` and `frontend/src/api/generated` if contracts change, and add a PARK item in `docs/FUTURE_IMPROVEMENTS.md` for non-goals.

Out of scope (binding non-goals):
- Schema migration for persistent FMEA review sign-offs, RPN scoring tables, or explicit component-material foreign keys: PARK in `docs/FUTURE_IMPROVEMENTS.md`.
- Pack-supplied domain-specific FMEA catalogs and regulatory libraries (e.g. specific EU directives or material-contact standards): PARK in `docs/FUTURE_IMPROVEMENTS.md`.
- No AI/model calls, no GPU work, no new Python/npm dependency.

## Files likely touched

- `backend/app/modules/engineering/fmea_regulations.py` (new), `backend/app/modules/engineering/module.toml`
- `backend/app/modules/workspaces/design_components.py`, `backend/app/modules/workspaces/design_versions.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/tests/test_fmea_regulation_links_405.py` (new)
- `frontend/src/api/designProject.ts`, `frontend/src/pages/DesignProject.tsx`
- `frontend/tests/405-fmea-regulation-links.mjs` (new), `frontend/package.json`
- `e2e/design_version_pareto_walk.mjs` (or `e2e/design_discovery_walk.mjs`)
- `docs/FUTURE_IMPROVEMENTS.md`, `docs/MODULES.md` (regenerated), `frontend/src/api/generated` (regenerated)

## Design constraints

- Strictly read-only, deterministic, offline, zero schema migrations, zero external dependencies.
- Public core contains only generic textbook engineering failure modes; zero private project names, organisms, parts or proprietary rules.
- Honest fallback: unrecognized component names map to `general` rather than silently guessing a specific equipment type; missing regulations report empty list rather than fabricated rules.

## Acceptance criteria

1. `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/fmea` returns the deterministic FMEA checklist for a `pump` component (including cavitation / seal leak / dry-run modes) and for a `pipe` component (including corrosion / pressure-drop fouling / joint leak), and falls back to `general` for an unrecognized name while rejecting an invalid explicit `component_type` with 422/400.
2. When a `standard_regulation` requirement exists in the workspace mentioning a component type, component name, or material (or linked via `flowsheet_edges` to the component's geometry candidate), `GET .../fmea` returns it under `governing_regulations` with the exact `match_reasons`; retired requirements are excluded.
3. `POST /workspaces/{project_id}/design-versions/{version_id}/regulation-impact` with either a `requirement_id` or a proposed `rule_text` returns every matching component in `affected_components` and every linked or matching active decision in `affected_decisions` with `match_reasons`; retired decisions are excluded.
4. `jarvis_knowledge_read` supports `view="fmea_checklist"` and `view="regulation_impact"` and returns deterministic structured results matching the HTTP endpoints.
5. Clean-profile browser walk reaches Design from `/` via visible controls, selects a component, opens `"FMEA e normative"`, verifies FMEA checklist items are displayed, runs `"Impatto nuova norma"`, and completes with zero console/page/HTTP errors.

## Risk

Medium (new read-only engineering module, workspace read routes, Hermes read views, and collapsed inspector UI fold; no schema migration, no security, egress or supervisor change). Requires CI green on the exact head, one coordinator severe diff review, and a passing exact-head clean-profile browser walk.
