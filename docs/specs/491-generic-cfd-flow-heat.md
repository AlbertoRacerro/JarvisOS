# 491 — Generic Turbulent Flow and Heat Transfer on Checked CAD Meshes

Status: ready
Depends on: none
Per il maintainer: simulazione di flusso turbolento e scambio termico su qualsiasi geometria CAD con mesh verificata, controllabile da schermo e chat.

## Goal

Enable the engineer and the assistant to run steady single-phase laminar or turbulent flow—isothermal (`simpleFoam`) or with Boussinesq heat transfer (`buoyantBoussinesqSimpleFoam`)—on any checked Spec 478 surface-conforming mesh (`kind="mesh"`, `state="finished"`, `mesh.status="meshed"`), with editable native OpenFOAM v2412 settings, source attribution, live residuals and logs, Spec 470 physical coverage, stale-mesh/stale-geometry marking, Design → CFD → Physics UI controls, ordinary-turn AI tools, and real OpenFOAM v2412 public-case validation.

## Why

Spec 478 (merged) delivers named-region `snappyHexMesh` meshing for a user-authored fluid enclosure and enclosed internal solid, but solving on those meshes is not yet wired; only the smooth circular pipe path (`PipeStudyContract` + `simpleFoam`) solves today, and it models neither internal bodies nor heat transfer. Directive `L20261220080156-42df` item 4a (and `533c` Lane B item 1) places 477 Stage 2 (turbulent single-phase flow with heat on user geometry, validated on public cases) first in the physics block ahead of the remaining C1–C9 cases so that candidate prototype geometries with internal inserts and thermal exchange can be compared inside Jarvis.

## Removes or replaces

Nothing is deleted. The existing smooth-pipe path (`case_execution.py`, `solver_execution.py`, `PipeStudyContract`, `CfdRunsPanel.tsx`) stays intact for smooth-bore regression and reduced-model publication. Historical pipe and mesh runs retain their original scope and records.

## What you will see

1. In Design → CFD → Physics, scegli una mesh verificata dalla geometria attuale, imposta flusso turbolento e scambio termico con tutti i parametri nativi visibili e modificabili, e avvia la simulazione vedendo residui e log dal vivo.
2. Nei risultati vedi caduta di pressione, bilancio di massa, sforzo a parete, y+, temperature, flusso termico, bilancio energetico, copertura fisica e se la geometria o la mesh sono cambiate; puoi modificare un parametro e rilanciare subito.
3. Dalla chat (in qualsiasi turno ordinario) l'assistente legge la configurazione e i risultati, propone o applica modifiche tracciate come "chat" (annullabili con un clic) e può avviare o fermare la simulazione.

## Code facts checked at `d5f61f4d`

- `backend/app/modules/bluecad/cfd_pipe/snappy_execution.py::run_snappy_mesh` produces a `SnappyMeshExecution` with `FINAL_TIME = 2`, `POLYMESH_FILES = ("points", "faces", "owner", "neighbour", "boundary")`, `patch_faces`, and `polymesh_sha256` digests; `2/polyMesh/boundary` retains the 0-face `background` patch.
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::RegionMapping` defines the four roles `("inlet", "outlet", "enclosure_wall", "solid_wall")` with user-chosen OpenFOAM patch names in `setup["mapping"][role]["name"]`, and `native_candidate_solids` requires exactly two non-intersecting closed solids (enclosure + enclosed internal solid).
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_mesh_run` stores `candidate_digest`, `setup_digest`, `state == "finished"`, and `mesh.status == "meshed"` in `run.json`, sharing the single-active-run `_lock`, `_executor`, `events.jsonl` streaming (`_Events`), cooperative `request_stop`, and `recover_interrupted` restart handling under `design_cfd_runs/<component_id>/<run_id>/`.
- `backend/app/modules/bluecad/cfd_pipe/residuals.py::required_fields` currently hardcodes `("Ux", "Uy", "Uz", "p")`; `buoyantBoussinesqSimpleFoam` solves `p_rgh` and `T` instead of `p`.
- `backend/app/modules/bluecad/cfd_pipe/solver_execution.py::execute_solver` runs pinned `openfoam_simplefoam` (serial, or MPI via `openfoam_decomposepar`, `openfoam_mpiexec`, `openfoam_reconstructpar` with `mpi_solver_args`) only against a smooth-pipe `PipeStudyContract` and `MeshExecution`.
- `backend/app/modules/bluecad/cfd_pipe/run_coverage.py::UNMODELLED` declares `heat_transfer`, `internal_bodies`, and `bends_joints` unconditionally unmodelled for smooth-pipe runs.
- `backend/app/modules/workspaces/design_mesh.py` uses router prefix `/workspaces/{project_id}/design-versions/{version_id}/components` (mounted in `backend/app/main.py`), persists Spec 478 mesh setups in `design_component_mesh_setups` (owned by `backend/app/core/schema.py`), and checks staleness against both `candidate_digest` and `setup_digest` via `_mesh_run_context` and `_with_staleness`.
- `backend/app/modules/bluecad/registry.py::resolve_tool` and `run_tool` resolve pinned GPL-3.0 OpenFOAM binaries from `configs/bluecad_tools.yaml` overlaid by the operator registry (`e2e/cfd_operator_registry.py`), setting `WM_PROJECT_DIR`, `FOAM_CONFIG_ETC`, and `WM_PROJECT_VERSION` under `RunLimits`.
- `backend/app/modules/agents/hermes/economics_tool.py` and `records_tool.py` provide dedicated ordinary-turn Hermes tools (`broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py`, `provenance.py`) without requiring `surface == "bluecad"`.
- `frontend/src/pages/DesignProject.tsx` splits Design → CFD into `Physics`, `Mesh` (`CfdMeshPanel.tsx`), and `Results` (`CfdRunsPanel.tsx`).
- Verified against installed OpenFOAM v2412 (`buoyantBoussinesqSimpleFoam` and `simpleFoam`):
  - `wallHeatFlux` functionObject crashes `buoyantBoussinesqSimpleFoam` (`Unable to find compressible turbulence model in the database`); incompressible heat flux must be computed from `grad(T)` / boundary-face `T`, `alphat`, and `polyMesh`.
  - `fixedGradient` on `T` paired with `alphatJayatillekeWallFunction` injects excess turbulent thermal diffusivity (`>400%` energy error); `0/alphat` must be `fixedValue uniform 0` on `fixed_heat_flux`/`adiabatic` walls and `alphatJayatillekeWallFunction` (`Prt`) only on `fixed_temperature` walls under `RAS`. `0/alphat` must also be written in `laminar` mode because `buoyantBoussinesqSimpleFoam` unconditionally reads it.
  - `forces` requires `rho rhoInf; rhoInf <rho_ref>;` and `CofR (0 0 0);` (neither solver registers `rho`).
  - `p`, `p_rgh`, and `wallShearStress` are kinematic (`m²/s²`), requiring division/multiplication by `rho_ref` at the Pa boundary.
  - `kOmegaSST` requires `wallDist { method meshWave; }` in `system/fvSchemes`; 0-face `background` patch requires `zeroGradient` on solved fields.

## Capability map entries touched

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py`: `wired` (consumed by `design_generic_cfd.py` routes and `generic_cfd_tool.py`).
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py`: `wired` (consumed by `case_runs.py::start_generic_flow_run`).
- `backend/app/modules/workspaces/design_generic_cfd.py`: `wired` (mounted in `backend/app/main.py`; consumed by `CfdGenericFlowPanel.tsx` and `generic_cfd_tool.py`).
- `backend/app/modules/agents/hermes/generic_cfd_tool.py`: `wired` (dispatched from `supervisor.py` via `jarvis_generic_cfd_read` / `jarvis_generic_cfd_act`).
- `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-schema`: `wired` (UI + `jarvis_generic_cfd_read`).
- `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-setup`: `wired` (UI + `jarvis_generic_cfd_read`).
- `PUT /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-setup`: `wired` (UI + `jarvis_generic_cfd_act`).
- `POST /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-setup/undo/{undo_token}`: `wired` (UI Undo for `"chat"` writes).
- `POST /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs`: `wired` (UI + `jarvis_generic_cfd_act`).
- `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs`: `wired` (UI + `jarvis_generic_cfd_read`).
- `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs/{run_id}`: `wired` (UI + `jarvis_generic_cfd_read`).
- `GET /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs/{run_id}/events`: `wired` (UI live residual/log stream).
- `POST /workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-runs/{run_id}/stop`: `wired` (UI + `jarvis_generic_cfd_act`).

## Scope

In scope:
- Register `openfoam_buoyantboussinesqsimplefoam` (`version_pin: "v2412"`, GPL-3.0-or-later, boundary C, `enabled: false` by default) in `configs/bluecad_tools.yaml`, and add its binary entry to `e2e/cfd_operator_registry.py` for real-binary validation and walks.
- Typed native OpenFOAM v2412 settings contract (`generic_flow_settings.py`) with per-field source attribution (`default`, `local_model`, `chat`, `user`), native bounds, deterministic `setup_digest`, and explicit deferred-settings list:
  - **Solver mode:** `solver_mode` in `{"simpleFoam", "buoyantBoussinesqSimpleFoam"}`.
  - **Turbulence (`constant/turbulenceProperties`):** `simulationType` in `{"laminar", "RAS"}`; when `"RAS"`, `RASModel` in `{"kOmegaSST", "kEpsilon"}`, `inlet_turbulence_intensity` in `[0.001, 0.5]`, `inlet_mixing_length_m` (`> 0`).
  - **Fluid (`constant/transportProperties` & reference scalars):** `nu` (m²/s, `> 0`), `rho_ref` (kg/m³, `> 0`), `cp_j_kg_k` (J/(kg·K), `> 0`); when `buoyantBoussinesqSimpleFoam`: `beta` (1/K, `>= 0`), `TRef` (K, `> 0`), `Pr` (`> 0`), `Prt` (`> 0`), and `gravity_m_s2` (3-vector in `constant/g`, default `[0.0, 0.0, -9.81]`).
  - **Boundary conditions on the checked Spec 478 named patches** (resolved by `RegionMapping` role `inlet`, `outlet`, `enclosure_wall`, `solid_wall` → user-chosen patch name `setup["mapping"][role]["name"]`):
    - `inlet`: `inlet_spec` in `{"volumetric_flow_rate", "mean_velocity"}` with positive value (`volumetric_flow_rate_m3_s` via `flowRateInletVelocity`, or `inlet_velocity_m_s` via `surfaceNormalFixedValue` with `-inlet_velocity_m_s` so non-axis-aligned inlets work), plus `inlet_temperature_k` (`> 0`) when thermal; `fixedFluxPressure` (`rho rhok;` for `buoyantBoussinesqSimpleFoam`) or `zeroGradient` (`simpleFoam`).
    - `outlet`: `outlet_pressure_pa` (finite, default `0.0`), written as kinematic `outlet_pressure_pa / rho_ref` in `0/p` (`simpleFoam`) or `0/p_rgh` (`buoyantBoussinesqSimpleFoam`, with `0/p` as `calculated`); `inletOutlet` on `U` and `T`.
    - `enclosure_wall` and `solid_wall` (each configured independently): `noSlip` `U`, `fixedFluxPressure` on `p_rgh` (or `zeroGradient` on `p`), wall functions (`nutkWallFunction`, `kqRWallFunction`, `omegaWallFunction`/`epsilonWallFunction` under `RAS`), and thermal BC mode in `{"adiabatic", "fixed_temperature", "fixed_heat_flux"}` with `temperature_k > 0` or finite `heat_flux_w_m2` (converted to `fixedGradient` via `k_fluid = rho_ref * cp_j_kg_k * nu / Pr`).
    - **`0/alphat` rule (`buoyantBoussinesqSimpleFoam`, written for both `laminar` and `RAS`):** `alphatJayatillekeWallFunction` (`Prt`) **only** on `fixed_temperature` wall patches when `simulationType == "RAS"`; `fixedValue uniform 0` on `fixed_heat_flux` and `adiabatic` wall patches (and all walls under `laminar`); `calculated; value uniform 0;` on `inlet`, `outlet`, and `background`.
    - **`background` 0-face patch:** `zeroGradient` on all solved fields (`U`, `p`, `p_rgh`, `T`, `k`, `omega`, `epsilon`) and `calculated; value uniform 0;` on `nut`/`alphat`.
  - **Numerics (`system/controlDict`, `system/fvSchemes`, `system/fvSolution`, `system/decomposeParDict`):** `endTime` (integer `>= 1`), `writeInterval` (integer `>= 1`), `nNonOrthogonalCorrectors` (integer `>= 0`, placed inside `SIMPLE` in `system/fvSolution`), `convection_scheme` in `{"bounded Gauss upwind", "bounded Gauss linearUpwind grad(U)"}`, `wallDist { method meshWave; }` in `system/fvSchemes` when `RAS`, `relax_p` in `(0, 1]`, `relax_U` in `(0, 1]`, `relax_T` in `(0, 1]`, `relax_turb` in `(0, 1]`, `residual_target` in `[1e-10, 1e-1]`, with `fvSolution` targeting `p` for `simpleFoam` and `p_rgh` + `T` for `buoyantBoussinesqSimpleFoam`.
  - **Run limits & resources:** `wall_seconds`, `memory_mb`, `disk_mb` (reusing `mesh_limits.py` host-ceiling admission) and `processors` (`1..MAX_PROCESSORS`; when `processors > 1`, generate `system/decomposeParDict` with `method scotch` and run via existing MPI `decomposePar`/`mpiexec`/`reconstructPar`).
- **Deferred native settings (explicitly disallowed for both user and AI in this slice, with reasons):**
  - Transient solvers (`pimpleFoam`, `buoyantPimpleFoam`), LES/DES, MRF/SRF rotation, porous zones (`fvOptions`), non-Newtonian viscosity, compressible `buoyantSimpleFoam`, conjugate solid-region heat transfer (`chtMultiRegionSimpleFoam`), radiation (`fvDOM`), wall roughness (`nutkRoughWallFunction`), and arbitrary multi-body (>1 enclosed solid) meshes: each requires its own boundary/validation contract in later 477 slices.
- **Mesh verification & execution (`generic_flow_execution.py`):**
  - Consumes a specific Spec 478 mesh run (`mesh_run_id`) with `kind == "mesh"`, `state == "finished"`, and `mesh.status == "meshed"`. Before launch, verifies `2/polyMesh` files on disk against the mesh run's recorded `polymesh_sha256` and confirms both `candidate_digest` (matches current attached candidate) and `setup_digest` (matches current saved `design_component_mesh_setups.setup_digest`); refuses fail-closed on any mismatch, missing file, or stale mesh.
  - Copies `2/polyMesh` to `constant/polyMesh` of a fresh solver case directory, resolves user-chosen patch names from the mesh run's recorded `setup["mapping"]`, and writes `0/*`, `constant/*`, `system/*` including valid OpenFOAM v2412 `functionObjects`:
    - `surfaceFieldValue` on `inlet` and `outlet` for `phi` (mass/volumetric flow), area-averaged kinematic `p` (`simpleFoam`) or `p_rgh` (`buoyantBoussinesqSimpleFoam`), and `phi`-weighted `T` when thermal;
    - `wallShearStress` and `yPlus` on `enclosure_wall` and `solid_wall`;
    - `forces` on `solid_wall` with `rho rhoInf; rhoInf <rho_ref>;` and `CofR (0 0 0);`;
    - when thermal: `grad(T)` (or direct boundary-face normal gradient from final-time `T`, `alphat`, and `polyMesh`) integrated in Python over `enclosure_wall` and `solid_wall` faces as $Q_{\text{patch}} = \sum_f \rho_{\text{ref}} c_p (\nu/\mathrm{Pr} + \alpha_{t,f})\,\nabla T_f \cdot \mathbf{S}_f$ (never calling compressible `wallHeatFlux`).
  - Runs the pinned solver under shared `run_limits` and cooperative `cancel`, streams logs and residuals to `events.jsonl` (checking `("Ux", "Uy", "Uz", "p")` for `simpleFoam` and `("Ux", "Uy", "Uz", "p_rgh", "T")` for `buoyantBoussinesqSimpleFoam`), and parses final-time outputs into structured observables with kinematic-to-Pa conversion (`* rho_ref`):
    - `pressure_drop_pa` (static $\Delta p$ for `simpleFoam`; piezometric driving pressure $\Delta p_{\text{rgh}}$ for `buoyantBoussinesqSimpleFoam`, labelled explicitly), `mass_flow_in_kg_s`, `mass_flow_out_kg_s`, `mass_imbalance_rel`, `solid_drag_force_n`, `max_wall_shear_pa`, `mean_y_plus`, and when thermal: `inlet_temp_k`, `outlet_temp_k`, `wall_heat_rate_w`, `solid_heat_rate_w`, `energy_imbalance_rel`.
  - Produces a Spec 470 physical coverage manifest for the generic flow run: `solved_domain` names the checked mesh run and enclosed solid; `modelled_physics` lists steady single-phase flow, turbulence model, internal body, and (when active) Boussinesq heat transfer; `unmodelled_physics` honestly retains `compressibility`, `multiphase_gas`, `free_surface`, `wall_roughness`, `transient_effects`, `non_newtonian_rheology`, `radiation`, `conjugate_heat_transfer`, and (when isothermal) `heat_transfer`.
- **Persistence, API & AI tools:**
  - Additive SQLite tables `design_component_generic_cfd_setups` and `design_component_generic_cfd_undo` (in `backend/app/core/schema.py`, with `CURRENT_SCHEMA_MIGRATION_ID` bump and `test_migration_discipline.py` baseline update).
  - `kind="generic_flow"` runs stored alongside pipe and mesh runs in `case_runs.py` (sharing lock, events, stop, restart recovery, and registering completed/failed/stopped runs with `simulation_reports.register_run`), marked `stale` whenever attached geometry (`candidate_digest`), mesh setup (`mesh_setup_digest`), generic CFD setup (`setup_digest`), or mesh run diverges.
  - Dedicated ordinary-turn Hermes tools (`generic_cfd_tool.py` wired into `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py`, `provenance.py`): `jarvis_generic_cfd_read` (`op` in `{"get_schema", "get_setup", "list_runs", "get_run"}`) and `jarvis_generic_cfd_act` (`op` in `{"set_setup", "start_run", "stop_run"}`, with `"chat"` source attribution and one-click Undo snapshot on `set_setup`).
- **UI & Browser walk:**
  - `frontend/src/pages/CfdGenericFlowPanel.tsx` mounted in `DesignProject.tsx` under Design → CFD → `Physics` (`selectedNode === "Physics"`), showing schema-driven editable native controls, source badges, mesh-run selector, Run/Stop, live residuals and logs, observables table, Spec 470 coverage manifest, stale indicator, Undo for assistant writes, and one-click "Edit & Rerun".
  - Clean-profile AI browser walk `e2e/generic_cfd_flow_heat_walk.mjs` starting at `/`.
- **Predeclared public validation cases (executed on installed OpenFOAM v2412 before closure):**
  1. **Isothermal internal-body flow (`simpleFoam`):** 3D sphere in rectangular channel adapted from Henry von Wahl et al. (2019): two-solid native candidate with channel enclosure `[0, 2.5] × [0, 0.41] × [0, 0.41]` m and enclosed sphere at `(0.5, 0.2, 0.18)` m, radius `0.05` m (`D = 0.10` m); laminar `Re_D = 20` (`U_in = 0.20` m/s uniform, `nu = 1e-3` m²/s, `rho_ref = 1000` kg/m³); checked Spec 478 mesh (`blocks = (40, 12, 12)`, `surfaceLevel = (2, 3)` on `solid_wall`, `< 60k` cells, wall time `<= 300 s`). Verify mass conservation `|m_in + m_out| / m_in <= 0.01`, residual convergence `<= 1e-4`, positive finite `F_D` and `Δp`, and record measured `C_D` and `Δp` beside von Wahl et al. (2019) (noting uniform-inlet vs parabolic-inlet difference honestly without fitting).
  2. **Turbulent flow with heat transfer on two-solid geometry (`buoyantBoussinesqSimpleFoam`):** Heated internal sphere in turbulent water duct crossflow: two-solid native candidate with duct enclosure `[0, 0.80] × [0, 0.20] × [0, 0.10]` m and enclosed sphere `D = 0.05` m at `(0.25, 0.10, 0.05)` m; water at `T_in = 293.15 K` (`rho_ref = 998.2` kg/m³, `nu = 1.004e-6` m²/s, `cp = 4182` J/(kg·K), `Pr = 6.99`, `Prt = 0.85`, `beta = 2.07e-4` 1/K, `TRef = 293.15` K); `U_in = 0.30` m/s (`Re_D ≈ 14,940`), `kOmegaSST`, `enclosure_wall` adiabatic; checked Spec 478 mesh (`blocks = (32, 12, 8)`, `surfaceLevel = (2, 3)` on `solid_wall`, `< 60k` cells, wall time `<= 300 s`). Run both thermal modes on `solid_wall`: (a) `fixed_heat_flux` (`q = 20,000` W/m², $Q_{\text{in}} \approx 157.1$ W, `alphat = 0`) and (b) `fixed_temperature` (`T_wall = 313.15 K`, `alphatJayatillekeWallFunction`). Verify mass conservation `<= 0.01`, global energy balance `|m_dot * cp * (T_out - T_in) - (Q_wall + Q_solid)| / max(|Q_wall + Q_solid|, 1e-9) <= 0.05`, bounded outlet temperature (`T_out > T_in` and `< T_wall` for fixed temperature), finite `y+` and `wallShearStress`, and report measured `Nu_D` beside Whitaker (1972) ($\mathrm{Nu}_D = 2 + (0.4\,\mathrm{Re}_D^{1/2} + 0.06\,\mathrm{Re}_D^{2/3})\,\mathrm{Pr}^{0.4}$, honest deviation reported without fitting).

Out of scope (binding non-goals):
- Multiphase Euler–Euler airlift (477 Stage 3), free-surface `interFoam`/`interIsoFoam`, particle trajectories / `Γ` light integration (477 Stage 4), CFD → Process reduced-model publication from arbitrary meshes, and the night convergence ladder (separate 477 slices).
- Modifying or deleting the existing smooth-pipe CFD path or its reduced-model publisher.

## Files likely touched

- `configs/bluecad_tools.yaml` and `e2e/cfd_operator_registry.py`
- `backend/app/core/schema.py` and `backend/tests/test_migration_discipline.py`
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py` (new)
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py` (new)
- `backend/app/modules/bluecad/cfd_pipe/residuals.py` and `case_runs.py`
- `backend/app/modules/workspaces/design_generic_cfd.py` (new) and `backend/app/main.py`
- `backend/app/modules/agents/hermes/generic_cfd_tool.py` (new), `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `tool_disclosure.py`, `provenance.py`
- `frontend/src/api/generated/*` (regenerated via `scripts/generate_frontend_contracts.py`)
- `frontend/src/pages/CfdGenericFlowPanel.tsx` (new) and `frontend/src/pages/DesignProject.tsx`
- `frontend/tests/*` and `frontend/package.json`
- `e2e/generic_cfd_flow_heat_walk.mjs` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Design constraints

- **Zero hidden AI settings (`AGENTS.md` External engineering tools):** user UI and `jarvis_generic_cfd_act` validate against the exact same `generic_flow_settings.py` contract; every deferred OpenFOAM setting is rejected for both.
- **Fail-closed mesh integrity:** a solver run never starts on an unverified, refused, stale, or digest-mismatched mesh; tampering with `2/polyMesh` after meshing causes an explicit refusal.
- **No synthetic outputs (`AGENTS.md` Never #8):** if OpenFOAM fails, diverges, hits a run limit, or lacks a post-processing file, the run records its failure/unmeasured reason honestly and never substitutes an analytical estimate.
- **License boundary:** `buoyantBoussinesqSimpleFoam` and `simpleFoam` remain separately installed GPL-3.0 subprocess binaries resolved via `bluecad/registry.py` with absolute path and SHA-256 verification.
- **Risk: High** (additive SQLite migration + external solver execution). Implementation lands as risk-ordered PRs:
  - **Slice 1:** `configs/bluecad_tools.yaml`, `e2e/cfd_operator_registry.py`, `generic_flow_settings.py`, `generic_flow_execution.py`, `residuals.py` (`p_rgh`/`T` support), offline tests, and real OpenFOAM v2412 public-case validation evidence (Cases 1 & 2).
  - **Slice 2:** SQLite migration (`design_component_generic_cfd_setups` + undo), `case_runs.py` integration + `simulation_reports` registration, `design_generic_cfd.py` routes mounted in `main.py`, and ordinary-turn Hermes tools `jarvis_generic_cfd_read` / `jarvis_generic_cfd_act`.
  - **Slice 3:** `CfdGenericFlowPanel.tsx` mounted on Design → CFD → `Physics`, frontend tests, generated contracts/modules, and clean-profile browser walk `e2e/generic_cfd_flow_heat_walk.mjs`.
  `491` stays `in_review` until all slices and closure rules pass.

## Acceptance criteria

1. `configs/bluecad_tools.yaml` declares `openfoam_buoyantboussinesqsimplefoam` (`v2412`, GPL-3.0-or-later, boundary C, `enabled: false`), and `e2e/cfd_operator_registry.py` registers it for real-binary runs.
2. `generic_flow_settings.py` validates every in-scope native setting with finite bounds, source attribution (`default`/`local_model`/`chat`/`user`), deterministic digest, and rejects deferred keys; schema endpoint returns the full machine-readable contract.
3. `generic_flow_execution.py` verifies `polymesh_sha256`, `candidate_digest`, and `setup_digest` before launch, resolves user-chosen patch names from `RegionMapping`, generates valid OpenFOAM v2412 dictionaries for both `simpleFoam` and `buoyantBoussinesqSimpleFoam` (including per-patch `0/alphat`, `forces` `rhoInf`/`CofR`, kinematic pressure/shear scaling, `wallDist`, `background` `zeroGradient`, `decomposeParDict`), streams logs/residuals (`p` vs `p_rgh`/`T`), computes incompressible boundary heat flux without `wallHeatFlux`, parses observables, and emits a Spec 470 coverage manifest reflecting modelled vs unmodelled physics (including `conjugate_heat_transfer`).
4. Saving a generic CFD setup persists in SQLite (`design_component_generic_cfd_setups`), bumps component revision, supports one-click Undo for `"chat"` writes, registers runs with `simulation_reports`, and marks setups/runs stale when attached geometry, mesh setup, or generic setup changes.
5. `jarvis_generic_cfd_read` and `jarvis_generic_cfd_act` (`set_setup`, `start_run`, `stop_run`) work in an ordinary assistant turn with `"chat"` source attribution and Undo.
6. Design → CFD → `Physics` UI renders all native settings with sources, mesh selector, live residuals/logs, observables, Spec 470 coverage, stale badge, Undo, and edit-and-rerun; `e2e/generic_cfd_flow_heat_walk.mjs` passes from a clean browser profile at `/`.
7. Both predeclared public validation cases (von Wahl 2019 sphere in channel with `simpleFoam`; heated sphere in turbulent water crossflow with `buoyantBoussinesqSimpleFoam` in both `fixed_heat_flux` and `fixed_temperature` modes) execute on the installed OpenFOAM v2412 binaries in an isolated data root with retained evidence, passing mass and energy conservation criteria.
8. `docs/MODULES.md` capability map shows all new backend routes and modules as `wired` (zero new orphans).

## Required tests

- Offline unit tests for `generic_flow_settings.py` (bounds, thermal/isothermal cross-validation, deferred-key refusal, source attribution, digest determinism).
- Offline fake-tool tests for `generic_flow_execution.py` (mesh digest tampering refusal, custom patch names, `simpleFoam` and `buoyantBoussinesqSimpleFoam` dictionary generation including `0/alphat` per thermal BC and `laminar`, `forces` `rhoInf`, `wallDist`, `background` `zeroGradient`, kinematic-to-Pa conversion, incompressible heat-flux integration, `p_rgh`/`T` residual convergence, wall/cancel limit handling, Spec 470 coverage).
- Offline API + SQLite migration tests for `design_generic_cfd.py` (setup CRUD, Undo, stale detection on geometry/mesh/setup change, run start/events/stop, restart recovery, `simulation_reports` registration, migration discipline baseline).
- Offline Hermes tool tests verifying `jarvis_generic_cfd_read` and `jarvis_generic_cfd_act` and Undo in an ordinary turn.
- Frontend `.mjs` tests added to `frontend/package.json` build chain + clean-profile Playwright walk `e2e/generic_cfd_flow_heat_walk.mjs`.
- Separate real-OpenFOAM v2412 validation run evidence for both public cases (never run in CI offline suite).

## Definition of done

Test gate green (`AGENTS.md`), exact-head CI green, independent high-risk full-diff review passed, clean-profile browser walk passed, real OpenFOAM v2412 public-case validation evidence recorded, `docs/MODULES.md` and `docs/specs/STATUS.md` reconciled.
