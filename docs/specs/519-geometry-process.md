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
Se la versione pubblicata cambia o un input collegato non è più valido, vedi il collegamento scaduto e puoi aggiornarlo esplicitamente.

## Code facts checked at `abbaad1d`

- `backend/app/modules/studio/geometry.py::GeometryCreate` accepts inputs but no fluid-domain declaration. `backend/app/modules/studio_runtime/worker.py::main` executes authored source and `_geometry` in one process; its facts and STEP export are untrusted. `_geometry` can return `ports`, but `backend/app/modules/runner/service.py::_studio_geometry_output` rejects any facts beyond its five fixed keys.
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::check_region` verifies a declared fluid region and computes its volume; `backend/app/modules/bluecad/export.py` computes `kernel_face_area_m2` for assigned patches. Reuse the applicable measurement and face-assignment logic, with source-free verification of Studio STEP bytes.
- `backend/app/modules/runner/input_contracts.py::build_binding_preview` checks calculation inputs; `backend/app/modules/bluecad/studio_references.py::_generation` verifies published Studio source, contract, inputs and artifact hashes, while `_present` marks newer published versions and unusable linked inputs.
- `backend/app/modules/engineering/process_cad_handoff.py::envelope_to_geometry_spec` maps a Process study envelope to geometry; `backend/app/modules/workspaces/design_components.py::deepen_component_geometry` likewise builds geometry from Process dimensions.
- `backend/app/modules/process_stack/draft_models.py::UNIT_REGISTRY` declares `Pipe.length` and `Pipe.inner_diameter`. `backend/app/modules/process_stack/pipe_unit.py::evaluate` uses length in `_friction` and circular area from diameter. `HoldupTank.liquid_volume` is dynamic-only and depends on a photobioreactor model card.
- `backend/app/modules/process_stack/cfd_binding.py::bind` and `backend/app/modules/process_stack/cfd_binding.py::currency` provide a separate Process-side source binding and currency pattern; the existing edit, duplicate, solve, view and fingerprint guards currently cover `cfd_bindings` only.

## Capability map entries touched

- `studio`: wired geometry generation and explicit fluid-measure evidence.
- `process_stack`: wired typed geometry binding, validation, currency and compatible consumer parameters.
- `jarvis_process_read` and `jarvis_process_act`: wired discovery, inspection and explicit transfer using the same server checks.

## Scope

In scope:
- A generic typed transfer of fluid cross-sectional area, wetted wall surface area, fluid volume and flow-path length from a derived geometry generation to compatible Process inputs. A supported source must supply a defensible explicit fluid-domain and measurement basis; missing measures remain missing.
- At least one real Studio-generated straight circular fluid bore and the existing `Pipe.length` consumer, including a real end-to-end steady calculation. Show all four measures, while marking section, wetted area and volume unconsumed by `Pipe`. A shape-independent volume transfer to `HoldupTank.liquid_volume` is a later mapping unless its dynamic model-card requirements and real consumer proof are also met.
- Explicit selection, review, apply, provenance, stale handling and refresh on screen and through the existing AI tools.

Out of scope (binding non-goals):
- New solver, automatic inference of fluid voids from arbitrary solids, universal topology interpretation, scientific qualification of authored models, and automatic rebinding or execution.
- Changing Process-to-CAD handoffs or treating CFD observables as geometry measurements. No paid provider is required for tests.

## Files likely touched

- `backend/app/modules/studio/geometry.py`, `backend/app/modules/studio_runtime/worker.py`, `backend/app/modules/runner/service.py`, host-owned STEP verification and measurement code (reusing `backend/app/modules/bluecad/cfd_pipe/region_mapping.py` and `backend/app/modules/bluecad/export.py` where applicable)
- `backend/app/modules/process_stack/` (including `draft_models.py`, `draft.py`, `groups.py`, `dynamic_engine.py`, `dynamic_jobs.py`, `draft_compiler.py`, `mixed.py` and binding service), `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`, `backend/app/modules/agents/hermes/broker_mcp.py`, `frontend/src/pages/Studio.tsx`, `frontend/src/components/process/`
- Corresponding offline tests and an `e2e/` browser walk.

## Design constraints

- For v1, the user explicitly declares the generated single closed solid to be the fluid domain and selects its inlet and outlet faces; all remaining faces are walls. Reject multiple solids, invalid/open domains, ambiguous faces or incomplete assignments. The host verifies the hash-pinned STEP in a separate process that never executes authored source, then measures its topology and geometry. Worker-reported facts and ports are hints only; an artifact hash proves byte identity, not agreement with reported facts. Admit optional worker fact keys such as `ports` through a validated, versioned schema rather than a fixed five-key equality check.
- A host-verified measure carries quantity kind, finite value, unit, source workspace/run/version and STEP hash, input and selection digest, geometry identity, method, selected domain, face identities and measurement basis. Section is the selected inlet/outlet fluid face area with plane/location and flow direction; volume is the fluid solid volume. Wetted area is the three-dimensional area of selected walls under the declared full-wetting assumption, excluding inlet/outlet caps and free surfaces; it is not wetted perimeter, total solid surface, or area/volume. Path length is available only when the host verifies a straight, constant circular bore between the selected end faces; otherwise report it unavailable, never as a bounding-box extent. Record build123d millimetres and conversions to metres explicitly (`mm × 10⁻³`, `mm² × 10⁻⁶`, `mm³ × 10⁻⁹`).
- Follow [Autodesk's flow-volume distinction](https://help.autodesk.com/cloudhelp/2026/ENU/SimCFD-UsersGuide/files/GUID-B4AA920F-5D35-4AF8-8ACA-CA3158C205FA.htm) and [COMSOL's distinction between flow area and wetted perimeter](https://doc.comsol.com/6.4/doc/com.comsol.help.pipe/pipe_ug_fluidflow.05.42.html). Neither establishes arbitrary flow-path length or authorizes using a hydraulic diameter as a substitute for area.
- Reuse existing quantity/unit validation and Process revision checks. Convert compatible dimensions deterministically with recorded original and resulting units; Process accepts `m2` and `m3` for area and volume. Reject incompatible units, nonfinite or physically invalid values and ambiguous semantic mappings. Never convert by name alone. For `Pipe.length`, require the verified straight constant circular bore, `parallel_pipes = 1`, and the unit's `inner_diameter` to agree with the verified section area `π·inner_diameter²/4` within a documented numerical tolerance. Refuse a mismatch or changed diameter/mode before consumption; never substitute an equivalent diameter for an arbitrary section. Unknown types, incomplete domains and unsupported mappings refuse without mutation.
- Bind to the exact source workspace, published generation and digest of source/contract version, geometry inputs, STEP bytes, domain and face selections, and measurement method. Reuse Studio reference integrity and linked-input checks. A newer published version of the same model, unusable linked input, changed or missing pinned artifact/selection, or incompatible destination state makes the binding stale, missing or inactive with a reason. A new run with different inputs offers an explicit rebind but does not silently stale the pinned run; an unpublished source edit does not affect a published pin. On design-version fork, drop geometry bindings **and their linked parameter values** from the copied Process draft and require an explicit rebind in the new workspace; preserve provenance in the source draft.
- At apply, reverify source identity/digest and destination compatibility, then check the target revision under the draft lock before writing the binding and value together; draft files and source database do not share an atomic transaction. Recompute one shared binding currency decision on every read and solve, including steady and dynamic prepare, result currency/views and fingerprints. Guard `SetUnitParams`/AI `set_value` against overwriting a bound parameter; duplication removes both link and value. Keep the dedicated set-binding operation outside public `DraftOp`, as with `SetCfdBinding`. Preserve old evidence and require explicit refresh or unlink; no automatic rebinding.
- Both UI and AI expose available quantities, units, method, assumptions, source, destination, freshness and refusal reasons. Add the action to the Process workspace action model/service and `jarvis_process_act` schema, using the same server checks as the UI. Local-model actions apply immediately; relay actions wait for a user click. Applying a mapping is explicit and must not run a solver.

## Acceptance criteria

1. A published Studio straight circular fluid bore is generated and its declared fluid domain produces all four host-verified typed measures from the hash-pinned STEP, with reproducible basis, values, units and provenance. Forged worker facts cannot affect the accepted measures. A solid-only, non-circular or unknown geometry has only the measures its declared domain and host verification support; unsupported length is visibly unavailable.
2. From a clean browser profile at `/`, visible controls reach Studio generation and a compatible Process unit, review and apply the mapping, and show the actual unit parameters and source. A subsequent Process calculation consumes the mapped compatible parameters and displays the resulting effect; measures without compatible parameters are shown as unconsumed.
3. An ordinary AI path discovers the same source, destination, values and restrictions through `jarvis_process_read`, explicitly requests the transfer through `jarvis_process_act`, and reads the resulting Process state; it cannot bypass server validation or trigger a solve implicitly.
4. The defined source, selection and destination currency conditions produce visible reasons and block stale or inactive consumption. A newer run offers rebind; a newer publication stales the binding. Applying an old source digest or target revision refuses without partial mutation. Explicit refresh and unlink work; a fork has no inherited bound value. Unknown geometry types, incompatible units and semantic mismatches fail visibly and leave the draft unchanged.
5. Independent proof uses a public, analytically checkable straight circular fluid bore with declared dimensions and precomputed expected section, wetted wall area, volume and path length, separately derived from the implementation. A non-circular fixture proves supported measurement and unavailable path length, not `Pipe` consumption. Verify mm-to-SI conversion, cap exclusion and `Pipe.inner_diameter` agreement; demonstrate that changing the mapped length changes the real `Pipe` friction result with positive flow in a Process run on an opt-in DWSIM runtime environment. `Pipe` does not prove dynamic consumption; test its dynamic stale gate separately if a binding can enter that mode.

## Required tests

- Offline contract and integration tests for all four measures, units, invalid/nonfinite values, unavailable and unknown geometry, incomplete/ambiguous domains and mappings, forged worker facts versus host STEP measurements, optional `ports` and future admitted fact keys surviving runner registration, published-version and linked-input staleness, newer-run rebind behavior, revision races, fork behavior, refresh/unlink, edit/duplicate guards, and steady/dynamic solve, result and fingerprint currency.
- Offline fake-provider AI read/action tests and a clean-profile browser walk from `/` through Studio and Process, with visible evidence of applied values, consumer behavior and staleness. Run a real supported geometry generation and real Process consumer in the walk; do not substitute mocks for this proof.
- Independent analytical fixture and comparison as criterion 5, plus regression tests for existing reverse handoffs and CFD bindings.

## Definition of done

Acceptance criteria and relevant tests and lint pass; the browser walk evidence is attached to the implementation review. The coordinator integrates the registry and completes review and status changes under `docs/PROCESS.md`.
