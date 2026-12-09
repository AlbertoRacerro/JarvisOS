# 478 — Generic CFD geometry and checked meshing: first slice

Status: draft
Depends on: none
Related plan: 477 (the pending direction check governs this slice)

## Goal and boundary

Enable a user to preserve an explicitly defined fluid enclosure and internal solid bodies from attached CAD through a named, checked OpenFOAM mesh, inspect failures and edit settings to rerun. This first slice delivers serial `blockMesh` → `surfaceFeatureExtract` → `snappyHexMesh` → `checkMesh` for one connected, closed 3D fluid region with named inlet, outlet, wall and internal-body surfaces. It delivers mesh evidence, not a generic flow solver or a claim that arbitrary CAD has been validated. Spec 477 and its existing direction question remain pending; this draft and its planned registry row grant no implementation authority.

## Why and removes or replaces

A compound display export and a pipe-only fluid contract do not establish which surfaces enclose fluid or exclude solids. This slice replaces the pipe-only admission assumption for the new mesh path with explicit, inspectable region and patch mapping; it must not silently replace unsupported geometry with a pipe. It retains the existing smooth-pipe path and historical evidence, rather than deleting it or creating another result store. It does not revive cancelled 462/463 or the unmerged 460 refusal.

## What the engineer will see

1. In Design → CAD scegli il volume fluido e i corpi interni, poi assegni i nomi alle superfici.
2. In Design → CFD modifichi le impostazioni della mesh, avvii il controllo e correggi eventuali errori.
3. Nei risultati vedi mesh, impostazioni, log e geometria usata; una modifica successiva rende il risultato precedente non aggiornato.

These lines describe this slice within the single pending direction question in 477; they are not a new question or permission to build.

## Verified code facts at `1c4be7c2`

- `backend/app/modules/bluecad/export.py::build_artifacts` assembles parts and writes a manifest; `backend/app/modules/bluecad/export.py::_export_shapes` exports a compound STEP and STL, while `backend/app/modules/bluecad/export.py::_manifest` records part metadata, scene bindings and artifact hashes. These facts do not establish CFD patch identities in the STL.
- `backend/app/modules/bluecad/export.py::export_imported_step` exports a STEP shape as a single STL and other display artifacts; it does not establish fluid/solid roles.
- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` accepts exactly one unconnected `tube_run`, converts its bore dimensions from mm to m and creates inlet, outlet and wall names.
- `backend/app/modules/workspaces/design_components.py::_current_fluid_domain` reads the attached candidate's GeometrySpec; `backend/app/modules/workspaces/design_components.py::record_study_template` requires its derived domain to equal the saved contract. `backend/app/modules/workspaces/design_components.py::start_component_cfd_run` loads that saved contract without comparing the current attachment before queuing.
- `backend/app/modules/bluecad/cfd_pipe/mesh_execution.py::prepare_checked_mesh` resolves pinned blockMesh and checkMesh, checks matching version pins, executes them in order and refuses failed or unparsable checks. `backend/app/modules/bluecad/cfd_pipe/case_execution.py::execute_pipe_case` connects mesh preparation to the pipe solver.
- `backend/app/modules/bluecad/registry.py::resolve_tool` and `backend/app/modules/bluecad/registry.py::run_tool` own tool resolution and execution; `backend/app/modules/workspaces/design_components.py::component_cfd_toolchain` reports only the three current pipe tools. `backend/app/modules/workspaces/design_components.py::component_study_contract_schema` exposes the pipe schema; `frontend/src/pages/StudyTemplatesPanel.tsx::StudyTemplatesPanel` renders its editor.
- `backend/tests/test_216_mesh_execution.py::test_checked_mesh_runs_pinned_tools_in_order` and `backend/tests/test_216_mesh_execution.py::test_different_tool_pins_refuse_before_case_write` cover the current sequence and pin mismatch. `backend/tests/test_216_component_study_templates.py::test_stale_revision_regime_mismatch_and_geometry_mismatch_are_refused` covers template recording, not a subsequent geometry change at run start.

Inference: preserving CFD surface identities requires a new explicit mapping/export contract and cannot be inferred safely from the current compound STL or its visual scene bindings. Whether every desired CAD source can supply stable face identities must be proven during implementation; unresolved mappings are repairable errors, never guessed roles.

## Scope and acceptance

1. In Design, select an attached supported CAD candidate, identify one closed fluid enclosure and zero or more enclosed solid bodies, and explicitly assign named, unique inlet, outlet and wall surfaces. Preserve body, surface, units, transforms and names in a reproducible triangulated export and manifest. Multiple solid bodies are supported; disconnected fluid regions, intersecting/ambiguous bodies, non-manifold or open boundaries and missing or overlapping patch assignments are reported with actionable locations or identities before meshing. Imported CAD is supported only when its required identities can be mapped explicitly; no promise of automatic repair or recognition.
2. Display surface check results, including closure, orientation, intersections and units, and allow correction in CAD or mapping and retry. A successful export has independently checkable source and surface digests. Pin the geometry, mapping, generated dictionaries, tool versions and resulting mesh digest to each immutable run. A changed attachment, mapping or relevant setting visibly marks affected studies and results stale; a run must use its pinned snapshot, and a new run cannot silently use an old snapshot. Historical pipe runs remain readable with their original coverage.
3. Generate a background mesh, feature edges and snapped mesh; run `checkMesh` with topology and geometry checks. Preserve patches and body boundaries, enforce declared cell/time/resource limits and cancellation, and report tool exit, failure, quality metrics and logs. A failed, cancelled, missing-tool, invalid-surface, excessive-cell or failed-quality run is not accepted and never invokes downstream solving. A user can edit settings and rerun from the failure or result. No PATH fallback or implicit alternative mesher; tools are separately installed, pinned and resolved through the existing registry.
4. Design exposes the supported settings below to the user and AI through the same contract; a run shows effective values and per-setting source (default, local model, chat or user), exact generated files, versions, errors and logs. Model suggestions remain proposals. Show bounds and units, and reject unsafe or unsupported values before execution. No arbitrary executable, shell fragment or unvalidated file path is accepted as a setting.
5. Mesh quality is distinct from physics validation. The result states the covered geometry and omissions, and does not authorize a Process field. A checked mesh alone is not a validated flow result. The public cases below and an AI browser walk from a clean profile at `/` through visible Design controls are required before the implementation is presented for review.

## Native settings inventory

For the installed, pinned OpenFOAM distribution/version, the implementation must publish the exact supported keyword names, defaults, types, units, bounds and generated dictionary location in the editor and run record. The following is the bounded supported inventory; every item is editable by the user wherever it is selectable by AI. Version-specific aliases must be verified against that version before acceptance.

| Tool | Editable supported native settings | Not yet supported and reason |
| --- | --- | --- |
| `blockMesh` | background bounds and vertices, block cell counts and grading, boundary patch names/types, coordinate scale | arbitrary multi-block topology and curved edges: first slice uses one enclosing hex block |
| `surfaceFeatureExtract` | input named surfaces, extraction method and included angle, feature output selection | other extraction methods and advanced intersection options: not needed for this slice's explicit edges |
| `snappyHexMesh` | castellated/snap/layer switches; surface and feature refinement levels, feature distance, location in fluid, max local/global cells and refinement controls; snap iterations/tolerance and explicit feature snapping; layer count, expansion and thickness controls; mesh-quality limits | arbitrary searchable geometry, rotating/AMI interfaces, multiple fluid regions, parallel decomposition and advanced refinements: separate geometry and execution contracts needed |
| `checkMesh` | geometry/topology checks and explicit quality thresholds used for acceptance | alternate write formats and arbitrary command flags: no acceptance need |

All other native keywords and CLI flags are unsupported, visibly identified as such and unavailable to AI in this slice; fixed generated values are shown with their source. Inventory must be expanded to individual native keys and tested against the chosen version before `ready`, rather than treating these families as an exhaustive version-independent dictionary. `surfaceCheck` or equivalent deterministic surface inspection, if used, must likewise list its supported native controls and pinned version before acceptance. No hidden AI-selectable setting is allowed.

## Analytic geometry checks and real-tool proof

These are predeclared mesh verification cases, not published validation cases or experimental flow validation. Use independently generated analytic CAD and measure the exported surface and actual OpenFOAM mesh; record inputs, scripts, tool versions, exact settings, logs and measurements. Acceptance bands below are engineering thresholds for this slice, not claims made by the cited sources.

- **Closed box:** 1 m cube with six planar named faces. Analytic volume 1 m³ and each face 1 m². Require correct named patches, one connected fluid region, no unassigned boundary, `checkMesh` pass, volume within 0.1% and each face area within 0.1%. This tests export, scaling and boundaries. OpenFOAM's primary [blockMesh user guide](https://www.openfoam.com/documentation/user-guide/4-mesh-generation-and-conversion/4.3-mesh-generation-with-the-blockmesh-utility) describes the native block and boundary definitions.
- **Box with internal cylinder:** 1 m cube less a through-height-free solid cylinder of radius 0.1 m and length 0.5 m, fully enclosed and aligned to an axis. Analytic fluid volume `1 - 0.005π` m³; cylinder lateral area `0.1π` m², end area total `0.02π` m². Require all external patches and internal wall retained, no cells inside the solid, fluid volume within 1%, internal surface area within 2%, and `checkMesh` pass. Demonstrate at two successively finer declared surface/mesh resolutions that absolute volume error does not increase; retain both measurements. OpenFOAM's primary [snappyHexMesh guide](https://www.openfoam.com/documentation/user-guide/4-mesh-generation-and-conversion/4.4-mesh-generation-with-the-snappyhexmesh-utility) specifies the background, feature extraction and surface meshing workflow. The analytic dimensions and bands are this spec's independent manufactured case, not a benchmark claimed by that guide.

Run both with the actual installed pinned OpenFOAM tools in an isolated data root, including a deliberately broken surface and a tool failure, and retain evidence and the real versions. Record measured values and failures rather than inventing a pass. Before using any mesh for a future solver, 477 additionally requires a published physical reference, a predeclared comparison band and the requested run even when that comparison fails; these geometry checks do not satisfy that requirement.

The published geometry case for `surfaceFeatureExtract` and `snappyHexMesh` is the 3D sphere benchmark in section 2.3 of Henry von Wahl et al., [*Numerical benchmarking of fluid-rigid body interactions* (2019)](https://pure.mpg.de/pubman/item/item_3167721_9/component/file_3212400/ams_3167721.pdf). Its channel is `[0, 2.5] × [0, 0.41] × [0, 0.41]` m; the sphere has center `(0.5, 0.2, 0.18)` m and radius `0.05` m. The previously considered 3D cylinder spans a boundary and conflicts with this slice's fully enclosed body scope.

Predeclare and measure these mesh-stage observables: named inlet, outlet, wall and sphere-interface patches; one connected fluid region excluding the sphere, with no unassigned boundary or cells inside the sphere; channel bounds within 0.001 m of each specified coordinate; sphere center and radius each within 0.001 m; fluid volume `2.5 × 0.41² - 4π × 0.05³ / 3 ≈ 0.4197264` m³ within 0.1%; sphere-interface area `4π × 0.05² ≈ 0.0314159` m² within 2%; and a `checkMesh` pass. These are engineering acceptance thresholds, not published mesh values. Record the source, geometry, settings, tool versions, logs and observed results from the actual pinned tools; do not infer a pass. `blockMesh` and `checkMesh` are supporting tools, exercised independently by the analytic checks above. The paper publishes geometry and flow reference quantities, not `snappyHexMesh` mesh values: this stage compares geometry and mesh only, and a future solver stage must separately compare physical observables with the publication. Neither `checkMesh` nor geometric agreement establishes physical validity.

## Explicit follow-ons under 477

- `createBaffles`: named internal faces and paired patches, with a public benchmark and topology/patch proof.
- `extrudeMesh`: 2D and axisymmetric screening, wedge/empty boundaries and dimensionality proof.
- `setFields`, `setExprFields`, `topoSet`: editable initial fields and cell/face zones, with value and membership checks.
- `gmshToFoam`: separately installed pinned Gmsh and converter, physical-group mapping and mesh comparison; no automatic fallback.
- `mapFields`: coarse-to-fine continuation with source and target digests, mapping options, conservation/error checks and coverage.
- Multiple fluid/solid regions and conjugate interfaces, general imported geometry, solver integration, validation-first overnight sequencing and Process qualification require their own accepted contracts. Each follow-on enumerates its native editable/deferred controls, public case, acceptance bands, offline tests and real tool proof. No directed capability is declared delivered by this first slice.

## Required tests and completion evidence

Offline fake-tool tests cover named multi-body export and units, deterministic hashes, invalid/open/intersecting surfaces, patch mapping, registry pin/hash/version failures, command order and generated settings, resource/cancellation and malformed/failed checks, stale snapshot at save and run, immutable run evidence, source attribution and rerun. Retain existing smooth-pipe regression tests and test that failure cannot reach the solver or Process. UI tests cover setting visibility, error repair, stale state and logs. Migration discipline applies if persisted schema changes. The implementation must pass relevant lint and tests, exact-head CI and severe diff review; UI evidence includes the required browser walk. Real OpenFOAM proof above is separate from fake tests. Before acceptance, resolve the pending 477 direction, verify the version-specific inventory and public cases, and complete the process-required adversarial spec review. No OpenFOAM execution is claimed by this draft.
