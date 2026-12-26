# 510 — Engineering Datasheets

Status: ready
Depends on: none
Per il maintainer: Raccogli in una scheda stampabile i dati e le verifiche di un componente o di una versione del progetto.

## Goal

Complete the alpha Project Governance pillar with a deterministic, read-only engineering datasheet for a selected Design component or Design version. It compiles the live engineering record, its governance and available calculated evidence into one view and export, without inventing values or implying that incomplete evidence is validated.

## Why

Requirements with margins (#707) and HOLD, freeze, change impact and validation level (#713) already make decisions visible in Design. An engineer needs the same information alongside parameters and results in a portable, traceable sheet, with missing and obsolete evidence plainly identified.

## Removes or replaces

Nothing. The sheet reads existing owners; it does not replace their screens, records or decisions.

## What you will see

Apri Design e scegli una versione o un componente.
In Governance apri la scheda tecnica e controlla dati, verifiche e avvisi.
Stampala dal browser oppure scaricala in Markdown o JSON.

## Code facts checked at `e9e942471aea27fb00fdd4d3bfe352577099ae1c`

- `backend/app/modules/workspaces/design_governance.py::DesignGovernanceRead` carries project holds, automatic holds, freeze, change impact, validation level and unreadable sources.
- `backend/app/modules/workspaces/design_governance.py::_snapshot_numbers` freezes calculated numbers; the snapshot is not a complete parameter or provenance archive.
- `backend/app/modules/workspaces/design_governance.py::_compute_validation_level` derives a version-level level and reasons/blockers from existing evidence.
- `backend/app/modules/workspaces/design_requirements.py::collect_numbers` reads selected latest process, pipe CFD, generic CFD, FEM and cost numbers and names unreadable sources.
- `backend/app/modules/workspaces/design_requirements.py::RequirementCheck` records limit, margin, verdict, available component link, timestamp and staleness; `backend/app/modules/workspaces/design_requirements.py::judge` computes remaining margin.
- `backend/app/modules/workspaces/design_components.py::ComponentRead` identifies a component, its Process link, geometry and attached models; it is not itself a complete parameter list.
- `backend/app/modules/workspaces/design_components.py::component_reduced_models` returns pinned reduced-model status, segments and obsolescence reasons.
- `backend/app/modules/workspaces/design_components.py::list_component_cfd_runs` reads component pipe CFD runs.
- `backend/app/modules/workspaces/design_generic_cfd.py::list_component_generic_cfd_runs` adds current staleness and reasons to generic CFD runs.
- `frontend/src/components/design/DesignGovernance.tsx::DesignGovernance` opens the governance panel; `frontend/src/pages/DesignProject.tsx::DesignProject` mounts it and tracks the selected component.

## Capability map entries touched

- `backend/app/modules/workspaces`: wired, with the read-only datasheet aggregation and Design view.
- `GET /workspaces/{project_id}/design-versions/{version_id}/datasheet`: wired to Design; optional component selection is scoped to the version.
- `jarvis_design_datasheet_read`: wired, read-only Hermes capability over the same aggregation.

## Scope

In scope:

- A live version sheet covering its components and version-wide evidence, and a component sheet containing evidence with a demonstrable component link plus clearly labelled project/version governance context.
- Live component parameters from their authoritative Process and attached geometry/model sources, with source identity and available units; linked requirements and margins; open manual and derived automatic HOLDs; frozen numbers and current change impact; validation level and reasons/blockers; latest available Process, pipe CFD, generic CFD and structural/FEM results, and reduced-model status and available values.
- A single discoverable button in the existing Design governance/project surface, a readable print view and structured Markdown and JSON downloads, and the named read-only Hermes tool.

Out of scope (binding non-goals):

- AI generation, inferred engineering values, new calculations or solver runs, approval, mutation, or changing requirement, freeze or validation rules.
- A binary PDF generator or dependency: browser print provides PDF where supported; Markdown and JSON are clean portable exports.
- Historical snapshot creation, new solver integrations, and treating this sheet as a certification or an immutable release record.

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing.

- `backend/app/modules/workspaces/design_governance.py`
- `backend/app/modules/workspaces/design_requirements.py`
- `backend/app/modules/workspaces/design_components.py`
- `backend/app/modules/workspaces/design_generic_cfd.py`
- `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/app/modules/agents/hermes/generic_cfd_tool.py`
- `frontend/src/components/design/DesignGovernance.tsx`
- `frontend/src/pages/DesignProject.tsx`
- `frontend/tests/`
- `e2e/`

## Design constraints

- One server-owned typed aggregation is shared by HTTP, exports and Hermes. Read only through existing owners and their authorization and workspace boundaries; reject a component from another project/version. Do not write, run a provider, solver or calculation, or change source state. The view and exports represent the same captured response; label its read time and scope. Refresh explicitly for a new capture. Preserve source errors as visible unavailable information, never empty success.
- For each value carry its source kind, exact available project/version/component and workspace identity, source record/run/revision or digest, timestamp, original value and unit, plus stale and convergence state and reasons when known. Do not invent missing provenance, units or convergence: distinguish unknown from false and show `manca il dato`. Distinguish unreadable from absent. Preserve non-converged and stale values with conspicuous flags; never promote them to current or validated. Do not silently substitute an older successful result for a newer failed run: identify the latest run and its status separately from the latest available calculated result, with both identities and timestamps. Define stable ordering and tie-breaking by timestamp then identity, including missing timestamps, and test it.
- Reuse the requirement owner's verdict, conversion and margin, and the governance owner's freeze, change impact and validation results without recomputing or upgrading them. Project-wide manual HOLDs, automatic HOLDs, validation and freeze are labelled as such on component sheets; never imply component-specific validation. Freeze contains only what was actually frozen; missing historical parameters and provenance are `manca il dato`, not reconstructed from live state.
- Link evidence by authoritative identity, not name alone. Where a Process or FEM result, requirement or frozen number cannot be reliably associated with a component, keep it in labelled version-wide/unattributed evidence, never silently assign it to a component. A component sheet must surface that relevant association may be unavailable. A version sheet includes every component and unattributed evidence. Preserve duplicate component names without conflation.
- Expose the values actually available from each owner, including source-specific run IDs, contracts/digests and reduced-model validity/obsolescence when available. Do not assume `DesignNumber` alone contains exact run provenance or that all source types expose every field. Missing sections and missing required fields visibly say `manca il dato`; empty HOLD lists are explicitly distinguished from unreadable governance.
- Markdown and JSON retain equivalent scope, values, units, provenance, flags, missing/unreadable states and governance context. Escape Markdown content and render untrusted text safely. JSON uses structured null/status fields rather than invented numeric values. Print layout includes all sections and warnings, with no clipped content. The Hermes tool accepts project/version and optional component identity and returns the same structured record without write authority.

## Acceptance criteria

1. From Design's visible governance control, a user opens a version sheet or the selected component's sheet, sees its identity and read time, and can refresh, print, and download Markdown and JSON. Empty and error states are understandable.
2. The sheet includes live available parameters, linked requirements with limits, configured and remaining margins and verdicts, open manual and automatic HOLDs, frozen numbers and change-impact details, validation level with reasons/blockers, and latest available Process, pipe CFD, generic CFD, structural/FEM and reduced-model evidence. Scope and attribution follow the constraints above.
3. Each evidence item retains available exact provenance, units, timestamps, staleness and convergence, including unknown and unreadable states. Missing data is explicitly displayed as `manca il dato`; no missing value becomes zero or an inferred result. A newer failed run is visible alongside any older result.
4. View, print, Markdown, JSON and `jarvis_design_datasheet_read` agree on the captured data and flags. Invalid or cross-scope identities fail; reads do not mutate sources. The tool is discoverable on the normal Hermes read path and obeys existing access and disclosure policy.
5. The result requires no PDF generator dependency and does not change calculation, governance or validation decisions.

## Required tests

- Offline backend tests with isolated generic fixtures cover version and component scope, duplicate names and ambiguous links, live parameters, each result family and reduced model, exact source identities, units and margins, open/automatic HOLDs, freeze/change impact and validation; missing, corrupt/unreadable, stale, non-converged and unknown states; failed newest run versus older result, deterministic ordering, foreign IDs and no mutation. Verify HTTP and Hermes return the same data and Hermes is read-only.
- Frontend `.mjs` tests cover the entry point, scope choice, missing/error and warning presentation, print and both exports, safe rendering and parity of structured content. Add any new test file to the frontend build chain.
- A clean-profile browser walk begins at `/` using visible controls, enters Design, opens both version and selected-component sheets, exercises print and both downloads, and checks representative provenance, missing/stale warnings and exported content using isolated generic data. Attach its evidence directory before maintainer review.
- Run relevant backend tests and lint, frontend build and the repository gates in `AGENTS.md`; satisfy medium-risk exact-head CI and severe diff review and the UI walk requirement.

## Definition of done

Acceptance criteria and required tests pass, evidence is attached, and the registry is updated according to the spec lifecycle.
