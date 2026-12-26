# 509 — Generic CFD 3D field display on user geometry

Status: ready
Depends on: 491, 506
Per il maintainer: mostra in tre dimensioni i campi di pressione, velocità, temperatura e sforzo alla parete direttamente sulla tua geometria calcolata.

## Goal

Display 3D surface and cutting-plane fields (`p`/`p_rgh`, `U`/`|U|`, `T`, `wallShearStress`, `yPlus`) from finished Spec 491/506 generic CFD runs directly on the user's arbitrary CAD geometry in exact mesh coordinates (metres, with the deterministic CAD Z-up ↔ glTF Y-up transform), reusing the legacy ASCII VTK parser and Three.js `SpaceCanvas` renderer without any quarter-pipe symmetry, axis-alignment, or tube-proportion assumptions.

## Why

Spec 233 (`fields-3d`) and `SpaceCanvas` currently render 3D fields only for smooth quarter-pipe runs (`SYMMETRY`, `wall`/`symmetry_y`/`symmetry_z`/`section_25..75`, `placeField`, `openedTube`). Generic CFD runs (Specs 491 and 506) on arbitrary single-body or two-body user geometry already solve 3D fields, wall shear stress, `yPlus`, and temperature, but have no 3D field export or viewport display. Reusing the existing VTK reader and Three.js canvas without pipe assumptions closes this gap for Spec 477 without waiting for a panel redesign.

## Removes or replaces

Nothing. Existing smooth-pipe 2D/3D field endpoints (`cfd-runs/{run_id}/fields`, `fields-3d`), `openedTube`, and Spec 504 particle tracks/light history keep their own scope and contracts unchanged.

## What you will see

1. In Design → CFD → Physics configuri l'esportazione 3D e gli eventuali piani di taglio (coordinate e normale in metri), salvi e avvii il calcolo o riesegui solo il post-processo su una prova già finita.
2. In Design → CFD → Results vedi il campo scelto in tre dimensioni allineato esattamente alla geometria reale, con unità, legenda, provenienza della prova e avvisi se è obsoleta o non a convergenza.
3. Passa sopra o clicca sulla superficie per leggere il valore esatto e le coordinate CAD `(x, y, z)` in metri, cambia campo o piano di taglio visibile e verifica eventuali effetti fisici non modellati.

## Code facts checked at `c3f3c7ca`

- `backend/app/modules/bluecad/cfd_pipe/field_export.py::parse_legacy_vtk` parses ASCII legacy VTK `POLYDATA` (`POINTS`, `POLYGONS`, `POINT_DATA`) and rejects binary, `.vtp`, non-finite values, or mismatched counts, but hardcodes `_ARRAYS = {"p": 1, "U": 3}`.
- `backend/app/modules/bluecad/cfd_pipe/field_export.py::read_field_surfaces_3d` hardcodes the six quarter-pipe surfaces (`wall`, `symmetry_y`, `symmetry_z`, `section_25`, `section_50`, `section_75`), `p` and `U` only, `MAX_FILE_BYTES` (32 MiB), `MAX_CELLS` (40 000), `MAX_POINTS` (80 000), and `REFLECTION_OPERATORS`.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_run_fields_3d` refuses any run whose `symmetry` record is not `SYMMETRY` (quarter-domain pipe).
- `backend/app/modules/bluecad/cfd_pipe/casegen.py::FIELD_3D_FUNCTION` writes an OpenFOAM `surfaces` function object (`libsampling.so`, `surfaceFormat vtk`, `formatOptions { vtk { legacy true; format ascii; } }`, `interpolationScheme cellPoint`, `interpolate true`).
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::generic_flow_dictionaries` writes `system/controlDict` for `simpleFoam` and `buoyantBoussinesqSimpleFoam` with `wall_shear_stress`, `wall_y_plus`, and `grad_T`, but no `surfaces` function object; `execute_generic_flow` runs `openfoam_reconstructpar` when `processors > 1` before reading observables.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::SETTING_FIELDS` defines typed, source-attributed native OpenFOAM v2412 settings (`default`, `local_model`, `chat`, `user`) for `SOLVER_MODES` and computes solver `setup_digest`.
- `backend/app/modules/bluecad/export.py::_export_shapes` exports `model.glb` via `build123d.export_gltf`, converting CAD Z-up millimetres to glTF Y-up metres (`(x, y, z)_CAD → (x, z, -y)_glTF`, confirmed in `frontend/src/components/BluecadGlbViewer.tsx`), whereas OpenFOAM `polyMesh` and `surfaces` VTK remain in CAD Z-up metres (`backend/app/modules/bluecad/cfd_pipe/mesh_location.py` and `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py`).
- `backend/app/modules/workspaces/design_generic_cfd.py::_with_run_staleness` computes `stale` and `stale_reasons` (`geometry_missing`, `geometry_changed`, `mesh_setup_missing`, `mesh_setup_changed`, `mesh_run_missing`, `mesh_run_stale`, `setup_changed`) on read.
- `frontend/src/pages/DesignProject.tsx` currently fetches only smooth-pipe `cfdRuns` (`/cfd-runs`) for `DesignPartView.tsx` on `Design → CFD → Results`, while `CfdGenericFlowPanel.tsx` loads `/generic-cfd-runs` on `Physics`.
- `frontend/src/pages/cfdField3d.ts::validField3d` rejects any payload without `symmetry.domain === "quarter"`, `symmetry.axis === "x"`, and `provenance === "computed"`.
- `frontend/src/components/space3d/space3dLogic.ts::placeField` aligns the field along `longestAxis(geometry)` using `fieldBounds`, `openedTube` mirrors across `y=0`/`z=0`, and `sectionScale` stretches thin axes.
- `frontend/src/components/space3d/SpaceCanvas.tsx` renders GLB CAD via `GLTFLoader` and field triangles via `THREE.BufferGeometry` with `vertexColors` (`values.length === points.length`) and `Raycaster` barycentric probing.
- Installed OpenFOAM v2412 (`etc/caseDicts/postProcessing/visualization/surfaces.cfg`, `surfaces`, `tutorials/incompressible/simpleFoam/motorBike/system/cuttingPlane`, `tutorials/incompressible/pimpleFoam/RAS/propeller/system/surfaces`) confirms native `type surfaces; libs ("libsampling.so"); surfaceFormat vtk; interpolationScheme cellPoint; writeControl writeTime;` with `patch` (`patches (...)`, `interpolate true`) and `cuttingPlane` (`planeType pointAndNormal`, `pointAndNormalDict { basePoint ...; normalVector ...; }`, `interpolate true`).

## Capability map entries touched

- `backend/app/modules/bluecad` — generic CFD 3D `surfaces` export (flow + wall function objects) and bounded VTK reader (`wired`).
- `backend/app/modules/workspaces` — `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs/{run_id}/fields-3d`, post-process settings persistence, and post-process re-sample endpoint (`wired`).
- `backend/app/modules/agents` — existing `jarvis_generic_cfd_read`/`act` exposes editable 3D post-process settings (`surfaces_enabled`, `cutting_planes`) and 3D field availability (`wired`).

## Scope

In scope:
- **Native OpenFOAM v2412 `surfaces` export for steady generic CFD (`simpleFoam` and `buoyantBoussinesqSimpleFoam`)**:
  - Emit two separate `surfaces` function objects (`libsampling.so`, `surfaceFormat vtk`, `formatOptions { vtk { legacy true; format ascii; } }`, `interpolationScheme cellPoint`, `interpolate true`) in `system/controlDict` and runnable on a finished reconstructed case via `openfoam_postprocess`:
    1. `generic_fields_3d_flow`: exports flow fields (`p`, `U` for `simpleFoam`; `p_rgh`, `U`, `T` for `buoyantBoussinesqSimpleFoam`) on all mapped `RegionMapping` patches (`enclosure_wall`, optional `solid_wall`, `inlet`, `outlet`) plus up to 6 user-configured `cuttingPlane` sections (`plane_<name>`, forbidding name collisions with mapped patches).
    2. `generic_fields_3d_wall`: exports wall-only fields (`wallShearStress`, and `yPlus` only when `simulationType == "RAS"`) strictly on wall patches (`enclosure_wall`, optional `solid_wall`), never on `cuttingPlane`, `inlet`, or `outlet`.
  - **Separate post-process settings record** (excluded from solver `setup_digest` so adding or moving a cutting plane never invalidates solver provenance or marks the solved flow stale, matching Spec 504's separation):
    - Editable native settings with domain checks, units, dictionary target, and per-field source attribution (`default`, `local_model`, `chat`, `user`), visible and editable in both `CfdGenericFlowPanel.tsx` and `jarvis_generic_cfd_read`/`act`:
      - `surfaces_enabled` (`bool`, default `true`)
      - `cutting_planes` (list of up to 6 `{name, point_m: [x, y, z], normal: [nx, ny, nz]}` with non-zero normal and `[A-Za-z][A-Za-z0-9_]*` name prefixed `plane_` in OpenFOAM)
    - Native settings not yet editable (with reasons):
      - `interpolationScheme`: fixed to `cellPoint` (`interpolate true`) because `SpaceCanvas` vertex-color rendering and barycentric pointer probing require `POINT_DATA` (`values.length === points.length`).
      - `surfaceFormat` / `formatOptions`: fixed to ASCII legacy VTK (`legacy true; format ascii;`) because `parse_legacy_vtk` is strict text-only.
      - Per-surface `fields` and `patches` subsetting: all active-solver fields are exported on all mapped patches (split across `generic_fields_3d_flow` and `generic_fields_3d_wall`) and visibility is toggled client-side in the 3D viewer to eliminate partial-export failure modes.
    - Store a dedicated `postprocess_setup_digest` on the post-process settings and on the 3D export record.
  - **Post-process re-sampling on finished reconstructed runs**:
    - Allow re-sampling on an already finished, reconstructed generic CFD run via `openfoam_postprocess` without re-running the solver, recording tool runs and logs.
    - Clean `postProcessing/generic_fields_3d_flow` and `postProcessing/generic_fields_3d_wall` before running `openfoam_postprocess` so removed cutting planes never leave stale `.vtk` files on disk.
- **Exact coordinates, units, provenance, and bounded payloads**:
  - Parameterize `parse_legacy_vtk` with expected field widths (`p`: 1, `p_rgh`: 1, `U`: 3, `T`: 1, `wallShearStress`: 3, `yPlus`: 1), `POINT_DATA` only.
  - Validate that the parsed VTK surface names match the exact configured set (fail closed `unavailable` on missing or unexpected files).
  - Return surfaces in **exact CAD/OpenFOAM Z-up world coordinates (metres)** with no `reflection_operators` and no axis-realignment, explicitly tagged `coordinate_frame: "cad_z_up_m"`.
  - Keep OpenFOAM's native units in the backend payload (`p`/`p_rgh` and `wallShearStress` in `m2/s2`, `U` in `m/s`, `T` in `K`, `yPlus` dimensionless) alongside `rho_ref_kg_m3` in run metadata; convert `m2/s2 → Pa` (`* rho_ref_kg_m3`) in one shared frontend helper with explicit `rho_ref` attribution.
  - Include full run provenance: `run_id`, `solver_mode`, `final_time`, `mesh_run_id`, `candidate_digest`, `mesh_setup_digest`, `setup_digest`, `postprocess_setup_digest`, `tool_versions`, `source_files`, `residual_converged`, `user_stopped_kept`, `stale`, `stale_reasons`, and Spec 470 `coverage` summary (including `unmodelled` physics).
  - Enforce hard payload bounds (`MAX_FILE_BYTES`, `MAX_POINTS`, `MAX_CELLS` per-surface and combined): return `status: "too_large"` naming the offending surface(s) and counts so the user can reduce cutting planes or mesh size instead of truncating or crashing WebGL.
- **Stale, partial, and non-converged states**:
  - Check `solver_mode` first: `twoPhaseEulerFoam` runs return `status: "unavailable"` with an explicit unsupported-solver reason.
  - Non-finished runs (`queued`, `running`, `failed`, `stopped`, `interrupted`, `refused`), missing/unreconstructed exports, or missing/unexpected surfaces/fields return `status: "unavailable"` with a clear reason (fail closed).
  - Stale runs (`_with_run_staleness`) or mismatched `postprocess_setup_digest` return `stale: true` and `stale_reasons`; the UI shows a prominent stale warning and never presents an old field as matching current CAD or current cutting-plane settings.
  - Non-converged runs (`residual_converged === false` or `user_stopped_kept === true`) display `"Non a convergenza: valori dell'ultima iterazione"` alongside the field.
- **3D renderer & Results wiring (no panel redesign)**:
  - Wire `DesignProject.tsx` and `DesignPartView.tsx` so `Design → CFD → Results` loads `generic-cfd-runs` (and `rho_ref` from `GenericCfdRun.settings`) when the component has generic CFD runs, without redesigning the panel layout.
  - Render generic CFD surfaces in `SpaceCanvas.tsx` using the deterministic `CAD Z-up → glTF Y-up` transform `(x, y, z)_CAD → (x, z, -y)_glTF` (`-90°` around X) so the field aligns 1:1 with `model.glb`, using a flat `Float32Array` for vertex colors, and invert the transform `(x, y, z)_glTF → (x, -z, y)_CAD` on pointer hover/click so `(x, y, z)` readouts remain in CAD/OpenFOAM Z-up metres.
  - Never apply `placeField`, `openedTube`, `fieldBounds`, `REFLECTION_OPERATORS`, `axialProfile`, or silent `sectionScale` to generic CFD runs.
  - Show field selector (`p`/`p_rgh`, `|U|`, `T`, `wallShearStress`, `yPlus` filtered to exported fields), surface/cutting-plane visibility toggles, colour legend with exact units, and pointer hover/click readout showing exact value, units, surface name, and `(x, y, z)` in metres.

Out of scope (binding non-goals):
- `twoPhaseEulerFoam` (`alpha.air`, `U.water`, `U.air`, `p_rgh`) 3D surface export and transient time-step scrubbing (deferred to a follow-up slice).
- `CELL_DATA` / `interpolationScheme cell` support.
- Volumetric ray-marching / 3D cell-cloud rendering, iso-surface extraction UI, and streamline/light-history tracks (already Spec 504).
- Unsupported physics: compressibility, radiation, conjugate solid-region conduction, non-Newtonian rheology, wall roughness, and transient vortex shedding (listed via Spec 470 coverage beside the 3D view).
- Redesigning `DesignProject.tsx`, `FluidDock.tsx`, or `CfdGenericFlowPanel.tsx` layouts (belongs to 1caf #3 unified Fluid module).

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/field_export.py`
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py`
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py`
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py`
- `backend/app/modules/workspaces/design_generic_cfd.py`
- `backend/app/modules/agents/hermes/generic_cfd_tool.py`
- `frontend/src/api/designProject.ts`
- `frontend/src/pages/cfdField3d.ts`
- `frontend/src/pages/DesignProject.tsx`
- `frontend/src/pages/DesignPartView.tsx`
- `frontend/src/pages/CfdGenericFlowPanel.tsx`
- `frontend/src/components/space3d/space3dLogic.ts`
- `frontend/src/components/space3d/SpaceCanvas.tsx`

## Design constraints

- Never apply `placeField`, `openedTube`, `fieldBounds`, `REFLECTION_OPERATORS`, `axialProfile`, or silent `sectionScale` to generic CFD runs.
- Always apply the exact `CAD Z-up ↔ glTF Y-up` frame transform (`(x, y, z)_CAD ↔ (x, z, -y)_glTF`) between OpenFOAM VTK coordinates and `model.glb`, and report pointer probe coordinates in CAD Z-up metres.
- Keep `surfaces_enabled` and `cutting_planes` out of solver `setup_digest` (separate `postprocess_setup_digest`) so post-process re-sampling never mutates or invalidates solver provenance.
- Never export `wallShearStress` or `yPlus` on `cuttingPlane`, `inlet`, or `outlet` (and never `yPlus` in `laminar` mode).
- Clean `postProcessing/generic_fields_3d_*` before re-sampling and fail closed (`unavailable`) on any missing or unexpected surface/field; never truncate payloads (`too_large` instead).
- Smooth-pipe `fields-3d` (`read_run_fields_3d`) and its tests (`test_233_cfd_field_3d.py`) must remain intact.

## Acceptance criteria

1. **Settings & provenance**: Separate post-process settings (`surfaces_enabled`, `cutting_planes` with max 6, `postprocess_setup_digest`) expose bounds, units, and `default`/`local_model`/`chat`/`user` source attribution without altering solver `setup_digest`; `CfdGenericFlowPanel.tsx` and `jarvis_generic_cfd_read`/`act` edit and display them.
2. **Real OpenFOAM v2412 output parity**: On a real solved generic CFD case (arbitrary non-pipe geometry, e.g. bend or enclosure with internal body), the backend `fields-3d` payload (`points`, `polygons`, field arrays, `min`/`max`, units) matches the native OpenFOAM v2412 `generic_fields_3d_flow` and `generic_fields_3d_wall` ASCII legacy VTK outputs to floating-point precision, with wall-only fields restricted to wall patches.
3. **Exact alignment & units**: Surfaces render aligned 1:1 with `model.glb` via the CAD Z-up → glTF Y-up transform, and pointer probing returns exact CAD Z-up `(x, y, z)` metres; backend serves native units + `rho_ref_kg_m3` and frontend converts `p`/`p_rgh`/`wallShearStress` to `Pa` via one shared helper (`U`/`|U|` `m/s`, `T` `K`, `yPlus` dimensionless).
4. **Bounded & fail-closed**: Exceeding `MAX_FILE_BYTES`, `MAX_POINTS`, or `MAX_CELLS` returns `too_large` naming the offending surface(s); unfinished runs, missing/unexpected surfaces or fields, binary/XML VTK, or `twoPhaseEulerFoam` return `unavailable` with an explicit reason.
5. **Stale & non-converged visibility**: Changed CAD/mesh/solver setup or post-process settings marks the 3D field `stale: true` with `stale_reasons` and shows a visible stale banner; non-converged (`residual_converged: false` or `user_stopped_kept: true`) runs show the non-converged warning; Spec 470 unmodelled physics remain visible.
6. **Clean post-process rerun**: Changing `cutting_planes` on a finished reconstructed generic CFD run cleans old `postProcessing/generic_fields_3d_*` directories and re-samples via `openfoam_postprocess` without re-running the solver or altering solver `setup_digest`.
7. **Clean browser proof**: An `e2e/` browser walk from a clean profile at `/` using visible controls only demonstrates 3D field display in `Design → CFD → Results` aligned with `model.glb`, field/surface switching, exact CAD `(x, y, z)` + value probing, units, provenance, and stale-geometry warning on an arbitrary non-pipe user geometry.

## Required tests

- Backend offline unit/API tests (`backend/tests/test_509_generic_cfd_fields.py`):
  - Dual `surfaces` dictionary generation (`generic_fields_3d_flow` + `generic_fields_3d_wall`) for `simpleFoam` and `buoyantBoussinesqSimpleFoam` (single-body Spec 506 and two-body meshes, mapped patch names, `plane_<name>` cutting planes, wall-only field separation, `laminar` vs `RAS` `yPlus` gating).
  - Strict VTK parsing for generic surfaces (`p`, `p_rgh`, `U`, `T`, `wallShearStress`, `yPlus`), `too_large` caps naming offending surfaces, and fail-closed `unavailable` on missing/unexpected surfaces, non-finite values, or `twoPhaseEulerFoam`.
  - Separate `postprocess_setup_digest` invariance of solver `setup_digest`, stale cleanup before `openfoam_postprocess` re-sample, `stale_reasons`, and provenance fields with fake tool runner.
- Frontend `.mjs` unit tests (`frontend/tests/`):
  - Generic 3D field payload validator (no `quarter` symmetry requirement), CAD Z-up ↔ glTF Y-up round-trip coordinate transform, single-path `rho_ref` unit conversion, and stale/non-converged state handling.
- Real-solver verification & clean-profile `e2e/` browser walk on arbitrary non-pipe geometry (attached as evidence when implementing).

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, real OpenFOAM v2412 output comparison and clean-profile browser walk passed, spec status updated, summary written.
