# 509 — Generic CFD 3D field display on user geometry

Status: draft
Depends on: 491, 506
Per il maintainer: mostra in tre dimensioni i campi di pressione, velocità, temperatura e sforzo alla parete direttamente sulla tua geometria calcolata.

## Goal

Display 3D surface and cutting-plane fields (`p`/`p_rgh`, `U`/`|U|`, `T`, `wallShearStress`, `yPlus`) from finished Spec 491/506 generic CFD runs directly on the user's arbitrary CAD geometry in exact mesh coordinates (metres), reusing the legacy ASCII VTK parser and Three.js `SpaceCanvas` renderer without any quarter-pipe symmetry, axis-alignment, or tube-proportion assumptions.

## Why

Spec 233 (`fields-3d`) and `SpaceCanvas` currently render 3D fields only for smooth quarter-pipe runs (`SYMMETRY`, `wall`/`symmetry_y`/`symmetry_z`/`section_25..75`, `placeField`, `openedTube`). Generic CFD runs (Specs 491 and 506) on arbitrary single-body or two-body user geometry already solve 3D fields, wall shear stress, `yPlus`, and temperature, but have no 3D field export or viewport display. Reusing the existing VTK reader and Three.js canvas without pipe assumptions closes this gap for Spec 477 without waiting for a panel redesign.

## Removes or replaces

Nothing. Existing smooth-pipe 2D/3D field endpoints (`cfd-runs/{run_id}/fields`, `fields-3d`), `openedTube`, and Spec 504 particle tracks/light history keep their own scope and contracts unchanged.

## What you will see

1. In Design → CFD → Physics scegli quali campi, superfici mappate e piani di taglio esportare, salva e avvia o riesegui il post-processo.
2. In Design → CFD → Results vedi il campo scelto in tre dimensioni direttamente sulla geometria reale, con unità, legenda, provenienza della prova e avvisi se è obsoleta o non a convergenza.
3. Passa sopra o clicca sulla superficie per leggere il valore esatto e le coordinate in metri, cambia campo o piano di taglio e verifica eventuali effetti fisici non modellati.

## Code facts checked at `c3f3c7ca`

- `backend/app/modules/bluecad/cfd_pipe/field_export.py::parse_legacy_vtk` parses ASCII legacy VTK `POLYDATA` (`POINTS`, `POLYGONS`, `POINT_DATA`, `CELL_DATA`) and rejects binary, `.vtp`, non-finite values, or mismatched counts.
- `backend/app/modules/bluecad/cfd_pipe/field_export.py::read_field_surfaces_3d` hardcodes the six quarter-pipe surfaces (`wall`, `symmetry_y`, `symmetry_z`, `section_25`, `section_50`, `section_75`), `p` and `U` only, `MAX_FILE_BYTES` (32 MiB), `MAX_CELLS` (40 000), `MAX_POINTS` (80 000), and `REFLECTION_OPERATORS`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run_fields_3d` refuses any run whose `symmetry` record is not `SYMMETRY` (quarter-domain pipe).
- `backend/app/modules/bluecad/cfd_pipe/casegen.py::FIELD_3D_FUNCTION` writes an OpenFOAM `surfaces` function object (`libsampling.so`, `surfaceFormat vtk`, `formatOptions { vtk { legacy true; format ascii; } }`, `interpolationScheme cellPoint`, `interpolate true`).
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::generic_flow_dictionaries` writes `system/controlDict` for `simpleFoam` and `buoyantBoussinesqSimpleFoam` with `wall_shear_stress`, `wall_y_plus`, and `grad_T`, but no `surfaces` function object; `execute_generic_flow` runs `openfoam_reconstructpar` when `processors > 1` before reading observables.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::SETTING_FIELDS` defines typed, source-attributed native OpenFOAM v2412 settings (`default`, `local_model`, `chat`, `user`) for `SOLVER_MODES`.
- `backend/app/modules/bluecad/cfd_pipe/mesh_reading.py::read_polymesh` parses `constant/polyMesh` in metres (`region_mapping.py::metres_per_unit`).
- `backend/app/modules/workspaces/design_generic_cfd.py::_with_run_staleness` computes `stale` and `stale_reasons` (`geometry_missing`, `geometry_changed`, `mesh_setup_missing`, `mesh_setup_changed`, `mesh_run_missing`, `mesh_run_stale`) on read.
- `frontend/src/pages/cfdField3d.ts::validField3d` rejects any payload without `symmetry.domain === "quarter"`, `symmetry.axis === "x"`, and `provenance === "computed"`.
- `frontend/src/components/space3d/space3dLogic.ts::placeField` aligns the field along `longestAxis(geometry)` using `fieldBounds` (`max(x)`, `hypot(y, z)`), `openedTube` mirrors across `y=0`/`z=0`, and `sectionScale` stretches thin axes.
- `frontend/src/components/space3d/SpaceCanvas.tsx` renders GLB CAD via `GLTFLoader` and field triangles via `THREE.BufferGeometry` with `Raycaster` probing; `frontend/src/pages/DesignPartView.tsx` wires `SpaceCanvas` and `FluidDock` in Design → CFD → Results without requiring a panel redesign.
- Installed OpenFOAM v2412 (`etc/caseDicts/postProcessing/visualization/surfaces.cfg`, `surfaces`, `tutorials/incompressible/simpleFoam/motorBike/system/cuttingPlane`, `tutorials/incompressible/pimpleFoam/RAS/propeller/system/surfaces`) confirms native `type surfaces; libs ("libsampling.so"); surfaceFormat vtk; interpolationScheme cellPoint; writeControl writeTime;` with `patch` (`patches (...)`, `interpolate true`) and `cuttingPlane` (`planeType pointAndNormal`, `pointAndNormalDict { basePoint ...; normalVector ...; }`, `interpolate true`).

## Capability map entries touched

- `backend/app/modules/bluecad` — generic CFD 3D `surfaces` export and bounded VTK reader (`wired`).
- `backend/app/modules/workspaces` — `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs/{run_id}/fields-3d` and post-process re-sample endpoint (`wired`).
- `backend/app/modules/agents` — existing `jarvis_generic_cfd_read`/`act` exposes editable `surfaces` settings and 3D field availability (`wired`).

## Scope

In scope:
- **Native OpenFOAM v2412 `surfaces` export for steady generic CFD (`simpleFoam` and `buoyantBoussinesqSimpleFoam`)**:
  - Emit a `generic_fields_3d` `surfaces` function object (`libsampling.so`, `surfaceFormat vtk`, `formatOptions { vtk { legacy true; format ascii; } }`, `interpolationScheme cellPoint`, `interpolate true`) in `system/controlDict` and/or runnable on a finished reconstructed case via `openfoam_postprocess` (`postProcess -latestTime -func generic_fields_3d`).
  - Surface selection uses the run's actual mapped `RegionMapping` patches (`enclosure_wall`, optional `solid_wall` when an internal body exists, `inlet`, `outlet`) plus up to a bounded number (e.g. max 6) of user-editable `cuttingPlane` sections (`name`, `basePoint` in m, `normalVector`). No `symmetry_y`, `symmetry_z`, or pipe `x`-fraction assumptions.
  - Editable native settings in `generic_flow_settings.py`: `surfaces_enabled` (bool), `surface_interpolation_scheme` (`cellPoint` | `cell`), `surface_fields` (subset of solved fields for the active `solver_mode`), `surface_patches` (subset of mapped patch roles), and `cutting_planes` (list of `{name, point_m, normal}`), all with domain checks, units, dictionary target, and per-field source attribution (`default`, `local_model`, `chat`, `user`), editable in `CfdGenericFlowPanel.tsx` and `jarvis_generic_cfd_read`/`act`.
  - Allow post-processing re-sampling on an already finished, reconstructed generic CFD run when only `surfaces` settings change (calling `openfoam_postprocess` without re-running the solver), recording tool run and logs.
- **Exact coordinates, units, provenance, and bounded payloads**:
  - Parse ASCII legacy VTK `POLYDATA` reusing `parse_legacy_vtk` (extended only to accept the active solver's declared field names and optional `CELL_DATA` when `interpolationScheme` is `cell`, while keeping `point` association as default).
  - Return surfaces in **exact mesh/CAD world coordinates (metres)** with no `reflection_operators` and no axis-realignment.
  - Explicit units per field and solver mode:
    - `simpleFoam`: `p` in `m2/s2` (with `Pa` conversion using run's `rho_ref` `kg/m3` explicitly tagged as `p * rho_ref`), `U` / `|U|` in `m/s`, `wallShearStress` in `m2/s2` (and `Pa` via `rho_ref` when wall-only), `yPlus` dimensionless (wall patches only).
    - `buoyantBoussinesqSimpleFoam`: `p_rgh` in `m2/s2` (with `Pa` via `rho_ref`), `U` / `|U|` in `m/s`, `T` in `K`, `wallShearStress`, `yPlus`.
  - Include run provenance in the payload: `run_id`, `solver_mode`, `final_time`, `mesh_run_id`, `candidate_digest`, `mesh_setup_digest`, `setup_digest`, `tool_versions`, `source_files`, `residual_converged`, `stale`, `stale_reasons`, and Spec 470 `coverage` summary (including `unmodelled` physics list).
  - Enforce hard payload bounds (`MAX_FILE_BYTES`, `MAX_POINTS`, `MAX_CELLS`): return `status: "too_large"` with counts and reason instead of truncating or crashing WebGL.
- **Stale, partial, and non-converged states**:
  - Non-finished runs (`queued`, `running`, `failed`, `stopped`, `interrupted`, `refused`), missing/unreconstructed exports, or missing requested surfaces/fields return `status: "unavailable"` with a clear reason (fail closed, no partial surface silent omission).
  - Stale runs (`_with_run_staleness`) return `stale: true` and `stale_reasons`; the UI shows a prominent stale warning and never presents an old field as matching current CAD.
  - Converged check: if `residual_converged` is `false`, display `"Non a convergenza: valori dell'ultima iterazione"` alongside the field.
- **3D renderer reuse in existing UI (no panel redesign)**:
  - Extend `DesignPartView.tsx` / `SpaceCanvas.tsx` (and a generic-field branch in `space3dLogic.ts` / `cfdField3d.ts` or sibling helper) so generic CFD runs render directly in world coordinates over the `GLTFLoader` CAD part without `placeField`, `openedTube`, `axialProfile`, or silent `sectionScale` distortion.
  - Show field selector (`p`/`p_rgh`, `|U|`, `T`, `wallShearStress`, `yPlus` filtered to exported fields), surface/cutting-plane visibility toggles, colour legend with exact units, and pointer hover/click readout showing exact value, units, surface name, and `(x, y, z)` in metres.
  - Keep the existing Design → CFD → Results / Physics layout; do not depend on any panel or layout redesign.

Out of scope (binding non-goals):
- `twoPhaseEulerFoam` (`alpha.air`, `U.water`, `U.air`, `p_rgh`) 3D surface export and transient time-step scrubbing (deferred to a follow-up slice; `twoPhaseEulerFoam` runs report `unavailable` with an explicit unsupported-solver reason).
- Volumetric ray-marching / 3D cell-cloud rendering, iso-surface extraction UI, and streamline/light-history tracks (already Spec 504).
- Unsupported physics: compressibility, radiation, conjugate solid-region conduction, non-Newtonian rheology, wall roughness, and transient vortex shedding (clearly listed via Spec 470 coverage beside the 3D view).
- Redesigning `DesignProject.tsx`, `FluidDock.tsx`, or `CfdGenericFlowPanel.tsx` layouts.

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/field_export.py`
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py`
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py`
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py`
- `backend/app/modules/workspaces/design_generic_cfd.py`
- `backend/app/modules/agents/hermes/generic_cfd_tool.py`
- `frontend/src/api/designProject.ts`
- `frontend/src/pages/cfdField3d.ts`
- `frontend/src/pages/DesignPartView.tsx`
- `frontend/src/pages/CfdGenericFlowPanel.tsx`
- `frontend/src/components/space3d/space3dLogic.ts`
- `frontend/src/components/space3d/SpaceCanvas.tsx`

## Design constraints

- Never apply `placeField`, `openedTube`, `fieldBounds`, `REFLECTION_OPERATORS`, or `axialProfile` to generic CFD runs; world coordinates must match the CAD/polyMesh metre frame 1:1.
- Never silently stretch axes on arbitrary 3D geometry; any optional visual aid must be off by default and explicitly declared.
- Never invent, interpolate across missing patches, or return partial surface sets when a configured surface or field is missing; fail closed with `unavailable` or `too_large`.
- All new `surfaces` settings must go through `generic_flow_settings.py` with `default`/`local_model`/`chat`/`user` source attribution and be visible/editable in both UI and Hermes tools.
- Smooth-pipe `fields-3d` (`read_run_fields_3d`) and its tests (`test_233_cfd_field_3d.py`) must remain intact.

## Acceptance criteria

1. **Settings & provenance**: `generic_flow_settings.py` exposes editable native `surfaces` settings (`surfaces_enabled`, `surface_interpolation_scheme`, `surface_fields`, `surface_patches`, `cutting_planes`) with bounds, units, and source attribution; `CfdGenericFlowPanel.tsx` and `jarvis_generic_cfd_read`/`act` edit and display them.
2. **Real OpenFOAM v2412 output parity**: On a real solved generic CFD case (arbitrary non-pipe geometry, e.g. bend or enclosure with internal body), the backend `fields-3d` payload (`points`, `polygons`, field arrays, `min`/`max`, units) matches the native OpenFOAM v2412 `surfaces` ASCII legacy VTK output to floating-point precision, with zero pipe-symmetry assumptions.
3. **Coordinates & units**: Surfaces render in exact mesh world coordinates (metres) aligned with the `GLTFLoader` CAD part; `p`/`p_rgh` and `wallShearStress` report both native `m2/s2` and `rho_ref`-scaled `Pa` (when `rho_ref` is known), `U`/`|U|` in `m/s`, `T` in `K`, `yPlus` dimensionless.
4. **Bounded & fail-closed**: Exceeding `MAX_FILE_BYTES`, `MAX_POINTS`, or `MAX_CELLS` returns `too_large` without truncation; unfinished runs, missing surfaces/fields, binary/XML VTK, or unsupported `twoPhaseEulerFoam` return `unavailable` with an explicit reason.
5. **Stale & non-converged visibility**: Changed CAD/mesh/setup marks the 3D field `stale: true` with `stale_reasons` and shows a visible stale banner; non-converged steady runs show the non-converged warning; Spec 470 unmodelled physics remain visible.
6. **Post-process rerun**: Changing only `surfaces` settings on a finished reconstructed generic CFD run allows re-sampling via `openfoam_postprocess` without re-running the solver.
7. **Clean browser proof**: An `e2e/` browser walk from a clean profile at `/` using visible controls only demonstrates 3D field display, field/surface switching, exact `(x, y, z)` + value probing, units, provenance, and stale-geometry warning on an arbitrary non-pipe user geometry.

## Required tests

- Backend offline unit/API tests (`backend/tests/test_509_generic_cfd_fields.py`):
  - `surfaces` dictionary generation for `simpleFoam` and `buoyantBoussinesqSimpleFoam` (single-body Spec 506 and two-body meshes, mapped patch names, `cuttingPlane` dicts).
  - Strict VTK parsing for generic surfaces (`p`, `p_rgh`, `U`, `T`, `wallShearStress`, `yPlus`, `point` and `cell` association), unit scaling with `rho_ref`, `too_large` caps, and fail-closed `unavailable` on missing surfaces, non-finite values, or `twoPhaseEulerFoam`.
  - Staleness propagation (`stale_reasons`), provenance fields, and `openfoam_postprocess` re-sample path with fake tool runner.
- Frontend `.mjs` unit tests (`frontend/tests/`):
  - Generic 3D field payload validator (no `quarter` symmetry requirement), world-coordinate mesh/probe logic, unit formatting, and stale/non-converged state handling.
- Real-solver verification & clean-profile `e2e/` browser walk on arbitrary non-pipe geometry (attached as evidence when implementing).

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, real OpenFOAM v2412 output comparison and clean-profile browser walk passed, spec status updated, summary written.
