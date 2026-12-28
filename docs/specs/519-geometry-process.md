# 519 — Typed geometry to Process transfer

Depends on: none
Per il maintainer: Porta in Processo misure geometriche del fluido verificabili, con origine e aggiornamento visibili.

## Goal

Transfer explicitly defined, validated fluid-geometry quantities from derived geometry into compatible Process unit parameters, with the same inspectable workflow for a person and an AI. A generic contract describes the quantities and their basis; it does not pretend that every geometry or Process unit has the same physical meaning.

## Why

Geometry can determine Process inputs, but a solid, a fluid domain and a flow path are different things. A typed, provenance-bound transfer makes reuse possible without silently substituting solid volume, total surface, or a tube approximation for fluid properties.

## Removes or replaces

Nothing is removed: existing Process-to-CAD generation and CFD-observable bindings serve different directions and purposes. Reuse their revision, quantity, provenance and currency patterns rather than duplicating their authority.

## What you will see

In Studio generi una geometria e ne controlli le misure del fluido e la loro origine.
In Processo scegli un'unità compatibile, verifichi le misure proposte e le applichi.
Se geometria o input cambiano, vedi il collegamento scaduto e puoi aggiornarlo esplicitamente.

## Code facts checked at `157322ff`

- `backend/app/modules/studio/geometry.py::geometry_contract` declares geometry inputs, while `backend/app/modules/studio_runtime/worker.py::_geometry` records shape volume and bounding box, not fluid-domain measures.
- `backend/app/modules/runner/input_contracts.py::build_binding_preview` checks calculation inputs; `backend/app/modules/runner/service.py::_studio_geometry_output` registers generated geometry facts and artifacts.
- `backend/app/modules/engineering/process_cad_handoff.py::envelope_to_geometry_spec` maps a Process study envelope to geometry; `backend/app/modules/workspaces/design_components.py::deepen_component_geometry` likewise builds geometry from Process dimensions.
- `backend/app/modules/process_stack/cfd_binding.py::bind` and `backend/app/modules/process_stack/cfd_binding.py::currency` provide a separate Process-side source binding and currency pattern.

## Capability map entries touched

- `studio`: wired geometry generation and explicit fluid-measure evidence.
- `process_stack`: wired typed geometry binding, validation, currency and compatible consumer parameters.
- `jarvis_process_read` and `jarvis_process_act`: wired discovery, inspection and explicit transfer using the same server checks.

## Scope

In scope:
- A generic typed transfer of fluid cross-sectional area, wetted wall surface area, fluid volume and flow-path length from a derived geometry generation to compatible Process inputs. A supported source must supply a defensible explicit fluid-domain and measurement basis; missing measures remain missing.
- At least one real Studio-generated fluid geometry and one existing Process unit with semantically compatible native inputs, including a real end-to-end consumer proof. Show all four measures even when the chosen unit consumes only a subset; do not invent native parameters or claim unused measures affect a calculation.
- Explicit selection, review, apply, provenance, stale handling and refresh on screen and through the existing AI tools.

Out of scope (binding non-goals):
- New solver, automatic inference of fluid voids from arbitrary solids, universal topology interpretation, scientific qualification of authored models, and automatic rebinding or execution.
- Changing Process-to-CAD handoffs or treating CFD observables as geometry measurements. No paid provider is required for tests.

## Files likely touched

- `backend/app/modules/studio/geometry.py`, `backend/app/modules/studio_runtime/worker.py`, `backend/app/modules/runner/service.py`
- `backend/app/modules/process_stack/`, `backend/app/modules/agents/hermes/`, `frontend/src/pages/Studio.tsx`, `frontend/src/components/process/`
- Corresponding offline tests and an `e2e/` browser walk.

## Design constraints

- A measure carries quantity kind, finite value, unit, source generation/version and artifact identity, input digest, geometry identity, method, selected domain and measurement basis. Section is the fluid area at an explicitly identified cross-section, with plane/location and flow direction; length is a stated path/centreline length between identified endpoints, not a bounding-box extent. Volume is the selected fluid domain volume. Wetted area is the three-dimensional area of solid wall in contact with that fluid domain under the declared full-wetting assumption, excluding inlet/outlet caps and free surfaces; it is not wetted perimeter, total solid surface, or area/volume. Identify included boundaries and assumptions. If those meanings cannot be established, report unavailable rather than infer them.
- Follow [Autodesk's flow-volume distinction](https://help.autodesk.com/cloudhelp/2026/ENU/SimCFD-UsersGuide/files/GUID-B4AA920F-5D35-4AF8-8ACA-CA3158C205FA.htm) and [COMSOL's distinction between flow area and wetted perimeter](https://doc.comsol.com/6.4/doc/com.comsol.help.pipe/pipe_ug_fluidflow.05.42.html). Neither establishes arbitrary flow-path length or authorizes using a hydraulic diameter as a substitute for area.
- Reuse existing quantity/unit validation and Process revision checks. Convert compatible dimensions deterministically with recorded original and resulting units; reject incompatible units, nonfinite or physically invalid values and ambiguous semantic mappings. Never convert by name alone. Explicitly identify supported geometry types and destination parameter meanings; unknown types, incomplete domain or unsupported mappings produce an actionable refusal without mutation. Do not equate circular equivalent diameter with an arbitrary section.
- Bind to the exact source generation and digest of all inputs affecting measures, including source/contract version, geometry inputs, domain and measurement selections. Recheck source identity and digest and target draft revision atomically at apply; after changes, display stale/missing/inactive reason and block consuming the stale binding in steady and dynamic execution until an explicit refresh or unlink. Preserve old evidence, never silently update. Use existing source tracking, Process ownership and revision conflict behavior; AI output remains a proposal until the existing authorized action applies it.
- Both UI and AI expose available quantities, units, method, assumptions, source, destination, freshness and refusal reasons. No hidden AI-only setting. Applying a mapping is explicit and must not run a solver.

## Acceptance criteria

1. A published Studio geometry is generated and its selected fluid domain produces all four typed measures with reproducible basis, values, units and provenance; a solid-only or unknown geometry is clearly unavailable unless its fluid domain and measures are explicitly supported and validated.
2. From a clean browser profile at `/`, visible controls reach Studio generation and a compatible Process unit, review and apply the mapping, and show the actual unit parameters and source. A subsequent Process calculation consumes the mapped compatible parameters and displays the resulting effect; measures without compatible parameters are shown as unconsumed.
3. An ordinary AI path discovers the same source, destination, values and restrictions through `jarvis_process_read`, explicitly requests the transfer through `jarvis_process_act`, and reads the resulting Process state; it cannot bypass server validation or trigger a solve implicitly.
4. Changing any measurement-affecting input or selection makes the binding stale; applying an old digest or target revision is refused without partial mutation. Stale or missing sources are visible and cannot be consumed; explicit refresh and unlink work. Unknown geometry types, incompatible units and semantic mismatches fail visibly and leave the draft unchanged.
5. Independent proof uses a public, analytically checkable fluid domain with declared dimensions and precomputed expected section, wetted wall area, volume and path length, separately derived from the implementation, including a non-circular or inserted case where supported. Verify unit conversion and boundary exclusions, and independently demonstrate the consumed Process parameter affects the real consumer; test expectations must not be generated by the implementation under test.

## Required tests

- Offline contract and integration tests for all four measures, units, invalid/nonfinite values, unavailable and unknown geometry, incomplete/ambiguous domains and mappings, stale input digest, revision races, refresh/unlink, and both steady and dynamic stale guards.
- Offline fake-provider AI read/action tests and a clean-profile browser walk from `/` through Studio and Process, with visible evidence of applied values, consumer behavior and staleness. Run a real supported geometry generation and real Process consumer in the walk; do not substitute mocks for this proof.
- Independent analytical fixture and comparison as criterion 5, plus regression tests for existing reverse handoffs and CFD bindings.

## Definition of done

Acceptance criteria and relevant tests and lint pass; the browser walk evidence is attached to the implementation review. The coordinator integrates the registry and completes review and status changes under `docs/PROCESS.md`.
