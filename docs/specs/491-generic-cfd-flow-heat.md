# 491 — Generic Turbulent Flow and Heat Transfer on Checked CAD Meshes

Status: draft
Depends on: none
Per il maintainer: simulazione di flusso turbolento e scambio termico su qualsiasi geometria CAD con mesh verificata, controllabile da schermo e chat.

## Goal

Enable the engineer and the assistant to run steady single-phase laminar or turbulent flow—isothermal (`simpleFoam`) or with Boussinesq heat transfer (`buoyantBoussinesqSimpleFoam`)—on any checked Spec 478 surface-conforming mesh (`kind="mesh"`, `status="meshed"`), with editable native OpenFOAM v2412 settings, source attribution, live residuals and logs, Spec 470 physical coverage, stale-mesh/stale-geometry marking, Design → CFD UI controls, AI tool access, and real OpenFOAM v2412 public-case validation.

## Why

Spec 478 (merged) delivers named-region `snappyHexMesh` meshing for a user-authored fluid enclosure and enclosed internal solid, but solving on those meshes is not yet wired; only the smooth circular pipe path (`PipeStudyContract` + `simpleFoam`) solves today, and it models neither internal bodies nor heat transfer. Directive `L20261220080156-42df` item 4a (and `533c` Lane B item 1) places 477 Stage 2 (turbulent single-phase flow with heat on user geometry, validated on public cases) first in the physics block ahead of the remaining C1–C9 cases so that candidate prototype geometries with internal inserts and thermal exchange can be compared inside Jarvis.

## Removes or replaces

Nothing is deleted. The existing smooth-pipe path (`case_execution.py`, `solver_execution.py`, `PipeStudyContract`, `CfdRunsPanel.tsx`) stays intact for smooth-bore regression and reduced-model publication. Historical pipe and mesh runs retain their original scope and records.

## What you will see

1. In Design → CFD, scegli una mesh verificata dalla geometria attuale, imposta flusso turbolento e scambio termico con tutti i parametri nativi visibili e modificabili, e avvia la simulazione vedendo residui e log dal vivo.
2. Nei risultati vedi caduta di pressione, bilancio di massa, sforzo a parete, y+, temperature, flusso termico, bilancio energetico, copertura fisica e se la geometria o la mesh sono cambiate; puoi modificare un parametro e rilanciare subito.
3. Dalla chat l'assistente legge la configurazione e i risultati, propone o applica modifiche tracciate come "chat" (annullabili) e può avviare o fermare la simulazione.

## Code facts checked at `6cbe0f1d`

- `backend/app/modules/bluecad/cfd_pipe/snappy_execution.py::run_snappy_mesh` produces a `SnappyMeshExecution` with `FINAL_TIME = 2`, `POLYMESH_FILES = ("points", "faces", "owner", "neighbour", "boundary")`, `patch_faces`, and `polymesh_sha256` digests for the checked mesh.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_mesh_run` and `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_run` share the single-active-run `_lock`, `_executor`, `events.jsonl` streaming (`_Events`), cooperative `request_stop`, and `recover_interrupted` restart handling under `design_cfd_runs/<component_id>/<run_id>/`.
- `backend/app/modules/bluecad/cfd_pipe/solver_execution.py::execute_solver` runs pinned `openfoam_simplefoam` (serial, or MPI via `openfoam_decomposepar`, `openfoam_mpiexec`, `openfoam_reconstructpar` with `mpi_solver_args`) only against a smooth-pipe `PipeStudyContract` and `MeshExecution`.
- `backend/app/modules/bluecad/cfd_pipe/run_coverage.py::UNMODELLED` declares `heat_transfer`, `internal_bodies`, and `bends_joints` unconditionally unmodelled for smooth-pipe runs.
- `backend/app/modules/workspaces/design_mesh.py::record_mesh_setup` persists Spec 478 mesh setups in `design_component_mesh_setups` and bumps `design_components.revision`; `backend/app/modules/workspaces/design_mesh.py::start_component_mesh_run` refuses stale setups and marks runs stale via `_with_staleness`.
- `backend/app/modules/bluecad/registry.py::resolve_tool` and `backend/app/modules/bluecad/registry.py::run_tool` resolve pinned GPL-3.0 OpenFOAM binaries from `configs/bluecad_tools.yaml` overlaid by the operator registry, setting `WM_PROJECT_DIR`, `FOAM_CONFIG_ETC`, and `WM_PROJECT_VERSION` under `RunLimits`.
- `backend/app/modules/agents/hermes/broker_mcp.py` exposes `jarvis_bluecad_read` and `jarvis_bluecad_act` to ordinary assistant turns via `backend/app/modules/agents/hermes/supervisor.py` and `backend/app/modules/agents/hermes/worker_shim.py`.

## Capability map entries touched

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py`: `wired` (consumed by `design_generic_cfd.py` routes and `jarvis_bluecad_read`/`act`).
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py`: `wired` (consumed by `case_runs.py::start_generic_flow_run`).
- `backend/app/modules/workspaces/design_generic_cfd.py`: `wired` (mounted on the Design components router; consumed by `CfdGenericFlowPanel.tsx` and `jarvis_bluecad_read`/`act`).
- `GET /api/v1/projects/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-schema`: `wired` (UI + `jarvis_bluecad_read`).
- `GET /api/v1/projects/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-setup`: `wired` (UI + `jarvis_bluecad_read`).
- `PUT /api/v1/projects/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-setup`: `wired` (UI + `jarvis_bluecad_act` with Undo).
- `POST /api/v1/projects/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs`: `wired` (UI + `jarvis_bluecad_act`).
- `GET /api/v1/projects/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs`: `wired` (UI + `jarvis_bluecad_read`).
- `GET /api/v1/projects/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs/{run_id}`: `wired` (UI + `jarvis_bluecad_read`).
- `GET /api/v1/projects/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs/{run_id}/events`: `wired` (UI live residual/log stream).
- `POST /api/v1/projects/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs/{run_id}/stop`: `wired` (UI + `jarvis_bluecad_act`).

## Scope

In scope:
- Register `openfoam_buoyantboussinesqsimplefoam` (`version_pin: "v2412"`, GPL-3.0-or-later, boundary C, `enabled: false` by default) in `configs/bluecad_tools.yaml`.
- Typed native OpenFOAM v2412 settings contract (`generic_flow_settings.py`) with per-field source attribution (`default`, `local_model`, `chat`, `user`), native bounds, and explicit deferred-settings list:
  - **Solver mode:** `solver_mode` in `{"simpleFoam", "buoyantBoussinesqSimpleFoam"}`.
  - **Turbulence (`constant/turbulenceProperties`):** `simulationType` in `{"laminar", "RAS"}`; when `"RAS"`, `RASModel` in `{"kOmegaSST", "kEpsilon"}`, `inlet_turbulence_intensity` in `[0.001, 0.5]`, `inlet_mixing_length_m` (`> 0`).
  - **Fluid (`constant/transportProperties` & reference scalars):** `nu` (m²/s, `> 0`), `rho_ref` (kg/m³, `> 0`), `cp_j_kg_k` (J/(kg·K), `> 0`); when `buoyantBoussinesqSimpleFoam`: `beta` (1/K, `>= 0`), `TRef` (K, `> 0`), `Pr` (`> 0`), `Prt` (`> 0`), and `gravity_m_s2` (3-vector in `constant/g`, default `[0.0, 0.0, -9.81]`).
  - **Boundary conditions on the checked Spec 478 named patches (`inlet`, `outlet`, `wall`, `solid`):**
    - `inlet`: `inlet_spec` in `{"volumetric_flow_rate", "mean_velocity"}` with positive value (`volumetric_flow_rate_m3_s` or `inlet_velocity_m_s`), plus `inlet_temperature_k` (`> 0`) when thermal.
    - `outlet`: `outlet_pressure_pa` (finite, default `0.0`); `inletOutlet` on `U` and `T`.
    - `wall` and `solid` (each configured independently): no-slip `U`, wall functions (`nutkWallFunction`, `kqRWallFunction`, `omegaWallFunction`/`epsilonWallFunction`, and `alphatJayatillekeWallFunction` when thermal + RAS), and thermal BC mode in `{"adiabatic", "fixed_temperature", "fixed_heat_flux"}` with `temperature_k > 0` or finite `heat_flux_w_m2` (converted to `fixedGradient` via `k_fluid = rho_ref * cp_j_kg_k * nu / Pr`).
  - **Numerics (`system/controlDict`, `system/fvSchemes`, `system/fvSolution`):** `endTime` (integer `>= 1`), `writeInterval` (integer `>= 1`), `nNonOrthogonalCorrectors` (integer `>= 0`), `convection_scheme` in `{"bounded Gauss upwind", "bounded Gauss linearUpwind grad(U)"}`, `relax_p` in `(0, 1]`, `relax_U` in `(0, 1]`, `relax_T` in `(0, 1]`, `relax_turb` in `(0, 1]`, `residual_target` in `[1e-10, 1e-1]`.
  - **Run limits & resources:** `wall_seconds`, `memory_mb`, `disk_mb` (reusing `mesh_limits.py` host-ceiling admission) and `processors` (`1..MAX_PROCESSORS` via existing MPI `decomposePar`/`mpiexec`/`reconstructPar`).
- **Deferred native settings (explicitly disallowed for both user and AI in this slice, with reasons):**
  - Transient solvers (`pimpleFoam`, `buoyantPimpleFoam`), LES/DES, MRF/SRF rotation, porous zones (`fvOptions`), non-Newtonian viscosity, compressible `buoyantSimpleFoam`, conjugate solid-region heat transfer (`chtMultiRegionSimpleFoam`), radiation (`fvDOM`), wall roughness (`nutkRoughWallFunction`), and arbitrary multi-body (>1 enclosed solid) meshes: each requires its own boundary/validation contract in later 477 slices.
- **Mesh verification & execution (`generic_flow_execution.py`):**
  - Consumes a specific `meshed` Spec 478 mesh run (`mesh_run_id`). Before launch, verifies `2/polyMesh` files on disk against the mesh run's recorded `polymesh_sha256` and confirms the mesh run's `geometry_digest` matches the component's current attached candidate; refuses fail-closed on any mismatch, missing file, or stale mesh.
  - Copies `2/polyMesh` to `constant/polyMesh` of a fresh solver case directory, writes `0/*`, `constant/*`, `system/*` including OpenFOAM `functionObjects` (`surfaceFieldValue` for area-averaged pressure and mass-flow-weighted temperature on `inlet`/`outlet`, `wallShearStress`, `yPlus`, `forces` on `solid`, and `wallHeatFlux` when thermal).
  - Runs the pinned solver under shared `run_limits` and cooperative `cancel`, streaming logs and residuals to `events.jsonl`, and parses final-time post-processing outputs into structured observables (`pressure_drop_pa`, `mass_flow_in_kg_s`, `mass_flow_out_kg_s`, `mass_imbalance_rel`, `solid_drag_force_n`, `max_wall_shear_pa`, `mean_y_plus`, and when thermal: `inlet_temp_k`, `outlet_temp_k`, `wall_heat_rate_w`, `solid_heat_rate_w`, `energy_imbalance_rel`).
  - Produces a Spec 470 physical coverage manifest for the generic flow run: `solved_domain` names the checked mesh run and enclosed solid; `modelled_physics` lists steady single-phase flow, turbulence model, internal body, and (when active) Boussinesq heat transfer; `unmodelled_physics` honestly retains `compressibility`, `multiphase_gas`, `free_surface`, `wall_roughness`, `transient_effects`, `non_newtonian_rheology`, `radiation`, and (when isothermal) `heat_transfer`.
- **Persistence, API & AI tools:**
  - Additive SQLite table `design_component_generic_cfd_setups` (with `CURRENT_SCHEMA_MIGRATION_ID` bump and `test_migration_discipline.py` baseline update).
  - `kind="generic_flow"` runs stored alongside pipe and mesh runs in `case_runs.py` (sharing lock, events, stop, restart recovery), marked `stale` whenever attached geometry, mesh setup, or mesh run diverges.
  - Extend `jarvis_bluecad_read` (`view="generic_cfd"`) and `jarvis_bluecad_act` (`action` in `{"set_generic_cfd_setup", "start_generic_cfd_run", "stop_generic_cfd_run"}` with `"chat"` source attribution and one-click Undo on setup writes).
- **UI & Browser walk:**
  - `frontend/src/pages/CfdGenericFlowPanel.tsx` mounted in Design → CFD showing schema-driven editable native controls, source badges, mesh-run selector, Run/Stop, live residuals and logs, observables table, Spec 470 coverage manifest, stale indicator, and one-click "Edit & Rerun".
  - Clean-profile AI browser walk `e2e/generic_cfd_flow_heat_walk.mjs` starting at `/`.
- **Predeclared public validation cases (executed on installed OpenFOAM v2412 before closure):**
  1. **Isothermal internal-body flow (`simpleFoam`):** 3D sphere in channel from Henry von Wahl et al. (2019), channel `[0, 2.5] × [0, 0.41] × [0, 0.41]` m, sphere center `(0.5, 0.2, 0.18)` m, radius `0.05` m, laminar `Re = 20` on the Spec 478 checked mesh. Verify mass conservation `|m_in + m_out| / m_in <= 0.01`, residual convergence, and record measured drag coefficient `C_D` and `Δp` beside the published reference values (honest mismatch reporting if coarse mesh differs).
  2. **Turbulent flow with heat transfer (`buoyantBoussinesqSimpleFoam`):** Steady turbulent water flow (`kOmegaSST`, `Re ≈ 15,000`, `Pr ≈ 6.9`, `T_in = 293.15 K`, fixed wall heat flux or fixed wall temperature `T_wall = 313.15 K`) on a Spec 478 checked mesh (enclosure + internal solid). Verify mass conservation `<= 0.01`, global energy balance `|m_dot * cp * (T_out - T_in) - (Q_wall + Q_solid)| / max(|Q_wall + Q_solid|, 1e-9) <= 0.05`, bounded outlet temperature (`T_in < T_out < T_wall` for heating), finite `y+` and `wallShearStress`, and report Nusselt number beside Gnielinski (1976).

Out of scope (binding non-goals):
- Multiphase Euler–Euler airlift (477 Stage 3), free-surface `interFoam`/`interIsoFoam`, particle trajectories / `Γ` light integration (477 Stage 4), CFD → Process reduced-model publication from arbitrary meshes, and the night convergence ladder (separate 477 slices).
- Modifying or deleting the existing smooth-pipe CFD path or its reduced-model publisher.

## Files likely touched

- `configs/bluecad_tools.yaml`
- `backend/app/core/schema.py` and `backend/app/modules/workspaces/workspaces_schema.py` (or existing design components schema owner)
- `backend/tests/test_migration_discipline.py`
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py` (new)
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py` (new)
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py`
- `backend/app/modules/workspaces/design_generic_cfd.py` (new)
- `backend/app/modules/workspaces/design_components.py` (router mount / helper reuse)
- `backend/app/modules/agents/hermes/broker_mcp.py`, `supervisor.py`, `worker_shim.py` (extend `jarvis_bluecad_read`/`act`)
- `frontend/src/api/generated/*` (regenerated via `scripts/generate_frontend_contracts.py`)
- `frontend/src/pages/CfdGenericFlowPanel.tsx` (new) and Design CFD container component
- `frontend/tests/*` and `frontend/package.json`
- `e2e/generic_cfd_flow_heat_walk.mjs` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Design constraints

- **Zero hidden AI settings (`AGENTS.md` External engineering tools):** user UI and `jarvis_bluecad_act` validate against the exact same `generic_flow_settings.py` contract; every deferred OpenFOAM setting is rejected for both.
- **Fail-closed mesh integrity:** a solver run never starts on an unverified, refused, stale, or digest-mismatched mesh; tampering with `2/polyMesh` after meshing causes an explicit refusal.
- **No synthetic outputs (`AGENTS.md` Never #8):** if OpenFOAM fails, diverges, hits a run limit, or lacks a post-processing file, the run records its failure/unmeasured reason honestly and never substitutes an analytical estimate.
- **License boundary:** `buoyantBoussinesqSimpleFoam` and `simpleFoam` remain separately installed GPL-3.0 subprocess binaries resolved via `bluecad/registry.py` with absolute path and SHA-256 verification.
- **Risk: High** (additive SQLite migration + external solver execution). Implementation may land as risk-ordered PRs (1: settings contract, execution, offline tests & real OpenFOAM v2412 public-case proof; 2: SQLite schema, routes, AI tool wiring; 3: UI panel + clean-profile browser walk), keeping `491` in `in_review` until all closure rules pass.

## Acceptance criteria

1. `configs/bluecad_tools.yaml` declares `openfoam_buoyantboussinesqsimplefoam` (`v2412`, GPL-3.0-or-later, boundary C, `enabled: false`).
2. `generic_flow_settings.py` validates every in-scope native setting with finite bounds, source attribution (`default`/`local_model`/`chat`/`user`), and rejects deferred keys; schema endpoint returns the full machine-readable contract.
3. `generic_flow_execution.py` verifies `polymesh_sha256` before launch, generates valid OpenFOAM v2412 dictionaries for both `simpleFoam` and `buoyantBoussinesqSimpleFoam`, streams logs/residuals, parses observables, and emits a Spec 470 coverage manifest reflecting modelled vs unmodelled physics.
4. Saving a generic CFD setup persists in SQLite (`design_component_generic_cfd_setups`), bumps component revision, supports Undo for `"chat"` writes, and marks setups/runs stale when attached geometry or mesh changes.
5. `jarvis_bluecad_read` (`view="generic_cfd"`) and `jarvis_bluecad_act` (`set_generic_cfd_setup`, `start_generic_cfd_run`, `stop_generic_cfd_run`) work in an ordinary assistant turn with `"chat"` source attribution.
6. Design → CFD UI renders all native settings with sources, mesh selector, live residuals/logs, observables, Spec 470 coverage, stale badge, and edit-and-rerun; `e2e/generic_cfd_flow_heat_walk.mjs` passes from a clean browser profile at `/`.
7. Both predeclared public validation cases (von Wahl 2019 sphere in channel with `simpleFoam`; turbulent heated flow with `buoyantBoussinesqSimpleFoam`) execute on the installed OpenFOAM v2412 binaries in an isolated data root with retained evidence, passing mass and energy conservation criteria.
8. `docs/MODULES.md` capability map shows all new backend routes and modules as `wired` (zero new orphans).

## Required tests

- Offline unit tests for `generic_flow_settings.py` (bounds, thermal/isothermal cross-validation, deferred-key refusal, source attribution, digest determinism).
- Offline fake-tool tests for `generic_flow_execution.py` (mesh digest tampering refusal, `simpleFoam` and `buoyantBoussinesqSimpleFoam` dictionary generation, `functionObjects` parsing, residual convergence, wall/cancel limit handling, Spec 470 coverage).
- Offline API + SQLite migration tests for `design_generic_cfd.py` (setup CRUD, stale detection on geometry/mesh change, run start/events/stop, restart recovery, migration discipline baseline).
- Offline Hermes tool tests verifying `jarvis_bluecad_read` and `jarvis_bluecad_act` generic CFD actions and Undo in an ordinary turn.
- Frontend `.mjs` tests added to `frontend/package.json` build chain + clean-profile Playwright walk `e2e/generic_cfd_flow_heat_walk.mjs`.
- Separate real-OpenFOAM v2412 validation run evidence for both public cases (never run in CI offline suite).

## Definition of done

Test gate green (`AGENTS.md`), exact-head CI green, independent high-risk full-diff review passed, clean-profile browser walk passed, real OpenFOAM v2412 public-case validation evidence recorded, `docs/MODULES.md` and `docs/specs/STATUS.md` reconciled.
