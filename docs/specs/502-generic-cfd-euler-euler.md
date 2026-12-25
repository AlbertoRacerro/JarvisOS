# 502 — Generic Euler–Euler Two-Phase Airlift and Bubble-Column CFD

Status: ready
Depends on: 491
Per il maintainer: simulazione bifase gas-liquido su mesh CAD verificate, controllabile da schermo e chat e validata su una colonna a bolle pubblica.

## Goal

Extend the generic CAD-to-CFD chain (Spec 491, 477 Stage 3) so the engineer and the assistant can configure, run, inspect, and compare transient isothermal gas–liquid Euler–Euler simulations (`twoPhaseEulerFoam` in OpenFOAM v2412) on any checked Spec 478 surface-conforming mesh (`kind="mesh"`, `state="finished"`, `mesh.status="meshed"`), with editable native OpenFOAM settings, source attribution, live Courant/phase-fraction/residual telemetry, Spec 470 physical coverage, stale-mesh/stale-geometry invalidation, Design → CFD → Physics UI controls, ordinary-turn Hermes AI tools with Undo, and real OpenFOAM v2412 public-case validation on a published bubble column.

## Why

Spec 491 (merged) delivers steady single-phase laminar/turbulent flow and Boussinesq heat transfer on checked Spec 478 meshes, but cannot model gas sparging, gas holdup, or buoyancy-driven liquid circulation in bubble columns and airlift geometries. Directive `L20261220080156-42df` item 4a (`req-d4b90268`, continuing `533c` Lane B item 1 and Spec 477 Stage 3) places Euler–Euler airlift CFD on a public bubble column immediately after 477 Stage 2 in the prototype physics block. Extending the existing generic CFD settings, execution, REST, Hermes, and UI contracts avoids duplicating run storage or adding a new SQLite migration.

## Removes or replaces

Nothing is deleted. Existing single-phase `simpleFoam` and `buoyantBoussinesqSimpleFoam` settings, digests, execution paths, and historical run records remain byte-identical and unchanged.

## What you will see

1. In Design → CFD → Physics, scegli `twoPhaseEulerFoam` sulla mesh verificata della geometria attuale, imposta proprietà gas/liquido, diametro bolla, modelli interfacciali (drag, lift, massa virtuale, dispersione), riempimento iniziale e passi temporali con tutti i parametri nativi visibili e modificabili, e avvia la simulazione vedendo tempo simulato, Courant, frazione di gas e log dal vivo.
2. Nei risultati vedi holdup medio di gas, velocità superficiale gas, velocità media e massima del liquido, bilanci di massa gas e volume liquido, caduta di pressione mediata nel tempo, numero di Courant massimo, copertura fisica (inclusi gli effetti non modellati) e se geometria o mesh sono cambiate; puoi modificare un parametro e rilanciare subito.
3. Dalla chat (in qualsiasi turno ordinario) l'assistente legge la configurazione bifase e i risultati, propone o applica modifiche tracciate come `"chat"` (annullabili con un clic) e può avviare o fermare la simulazione.

## Code facts checked at `958b8fea`

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::admit_generic_flow_settings` and `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::generic_flow_schema`: define `SOLVER_MODES = ("simpleFoam", "buoyantBoussinesqSimpleFoam")`, typed `GenericFlowField` with `applies_when`, `DEFERRED_SETTINGS`, and `generic_flow_setup_digest`.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::execute_generic_flow` and `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::_solver_tool_id`: dispatch solver tool IDs (`openfoam_simplefoam`, `openfoam_buoyantboussinesqsimplefoam`), verify the Spec 478 mesh run (`polymesh_sha256`, `candidate_digest`, `mesh_setup_digest`), write OpenFOAM v2412 dictionaries, run pinned tools under shared `run_limits` and `cancel`, stream events, parse observables, and produce a Spec 470 coverage manifest.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_generic_flow_run` and `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_perform_generic_flow`: own `kind="generic_flow"` lifecycle, locking, event streaming, stop, restart recovery, and `simulation_reports.register_run`.
- `backend/app/modules/workspaces/design_generic_cfd.py::GenericCfdSetupSet`: owns `design_component_generic_cfd_setups` and `design_component_generic_cfd_undo` persistence, optimistic revision checks, stale-run marking, and REST endpoints under `/workspaces/{project_id}/design-versions/{version_id}/components/{component_id}/generic-cfd-*`.
- `backend/app/modules/agents/hermes/generic_cfd_tool.py`: exposes `jarvis_generic_cfd_read` and `jarvis_generic_cfd_act` (with `"chat"` attribution and Undo) directly over `design_generic_cfd.py`.
- `backend/app/modules/bluecad/registry.py::run_tool`: automatically configures OpenFOAM environment variables (`WM_PROJECT_DIR`, `FOAM_CONFIG_ETC`, `WM_PROJECT_VERSION`, `LD_LIBRARY_PATH`, `PATH`) for any tool ID starting with `openfoam_`.
- `frontend/src/pages/cfdGenericFlowSetup.ts::observableRows` and `frontend/src/pages/CfdGenericFlowPanel.tsx`: render schema-driven sections using `appliesWhenMet` and `groupedSchemaSections`, and format run observables.
- Installed OpenFOAM v2412 environment (pinned via the operator tool registry): `twoPhaseEulerFoam`, `setFields`, and `postProcess` are installed alongside the standard `tutorials/multiphase/twoPhaseEulerFoam/RAS/bubbleColumn` layout (`phases (air water)`, `constant/phaseProperties`, `constant/thermophysicalProperties.{air,water}`, `constant/turbulenceProperties.{air,water}`, `system/setFieldsDict`, `system/fvSchemes`, `system/fvSolution`, `system/controlDict`).

## Scope and contract

### 1. Native OpenFOAM v2412 settings (`generic_flow_settings.py`)

- Extend `SOLVER_MODES` to `("simpleFoam", "buoyantBoussinesqSimpleFoam", "twoPhaseEulerFoam")`.
- Preserve byte-identical admission, defaults, and `generic_flow_setup_digest` for all existing `simpleFoam` and `buoyantBoussinesqSimpleFoam` setups: every new Euler–Euler field declares `applies_when={"solver_mode": "twoPhaseEulerFoam"}` (plus sub-conditions where relevant) and is omitted from single-phase setup digests.
- Editable native settings for `solver_mode == "twoPhaseEulerFoam"` (every setting visible and editable in UI and Hermes with per-field source attribution in `{"default", "local_model", "chat", "user"}`):
  - **Phases & physical properties (`constant/phaseProperties`, `constant/thermophysicalProperties.{air,water}`, `constant/g`):**
    - `gas_mol_weight_g_mol` (real `> 0`, default `28.9`, `g/mol`, `perfectGas` air phase),
    - `gas_mu_pa_s` (real `> 0`, default `1.84e-5`, `Pa·s`),
    - `gas_cp_j_kg_k` (real `> 0`, default `1007.0`, `J/(kg·K)`),
    - `gas_pr` (real `> 0`, default `0.7`, dimensionless),
    - `liquid_rho0_kg_m3` (real `> 0`, default `998.2`, `kg/m³`, `perfectFluid` liquid phase),
    - `liquid_mu_pa_s` (real `> 0`, default `1.002e-3`, `Pa·s`),
    - `liquid_cv_j_kg_k` (real `> 0`, default `4182.0`, `J/(kg·K)`),
    - `liquid_pr` (real `> 0`, default `7.0`, dimensionless),
    - `surface_tension_n_m` (real `> 0`, default `0.072`, `N/m`, `sigma`),
    - `diameter_model` (enum `{"constant", "isothermal"}`, default `"constant"`),
    - `bubble_diameter_m` (real in `[1e-4, 0.05]`, default `0.004`, `m`),
    - `gas_residual_alpha` and `liquid_residual_alpha` (each real in `[1e-6, 0.1]`, default `0.01`, dimensionless; `residualAlpha` for the respective phase in `constant/phaseProperties`). The separate controls regularize the vanishing-phase equations at the gas/liquid interface; v2412's bubbleColumn tutorial uses `1e-6`, but the resolved Deen free surface needs stronger regularization.
    - `gravity_m_s2` (real3, non-zero vector, default `[0.0, 0.0, -9.81]`, `m/s²`; zero vector refused for `twoPhaseEulerFoam`).
  - **Interphase closures (`constant/phaseProperties`):**
    - `drag_model` (enum `{"SchillerNaumann", "IshiiZuber", "TomiyamaCorrelated"}`, default `"IshiiZuber"`),
    - `lift_model` (enum `{"none", "constantCoefficient", "Tomiyama"}`, default `"Tomiyama"`),
    - `lift_coeff` (real in `[-0.5, 0.5]`, default `0.5`, `applies_when={"solver_mode": "twoPhaseEulerFoam", "lift_model": "constantCoefficient"}`),
    - `virtual_mass_coeff` (real in `[0.0, 1.0]`, default `0.5`, `Cvm`; `0.0` disables virtual mass),
    - `turbulent_dispersion_model` (enum `{"none", "Burns"}`, default `"Burns"`),
    - `p_min_pa` (real in `[1000.0, 90000.0]`, default `10000.0`, `Pa`, `pMin`).
  - **Closure defaults and the bubble regime (`bubble_regime.py`):**
    - The turbulence default is `kEpsilonSato` (section 5); the same advisory judges the turbulence choice. The defaults follow the bubbles the default properties describe: air bubbles of a few millimetres in water are distorted (Eo about 2 at 4 mm), so rigid-sphere drag lets them rise too fast. `IshiiZuber` switches between the viscous, distorted and cap regimes by itself, `Tomiyama` lift follows Eo, and `Burns` is the dispersion for a Reynolds-averaged liquid. One set for every case; no coefficient is tuned and nothing depends on a case name or geometry.
    - A setup keeps the value it recorded for every setting left at default, in the same solver mode: saving it again, chat edits and new runs do not move a stored setup to newer defaults, and past runs keep their values and digests. Setting a value is the way to change it.
    - A deterministic advisory computes Eo, Mo, terminal velocity, Re and the shape regime from bubble diameter, densities, liquid viscosity, surface tension and gravity, names the closures that fit, and says for each selected drag, lift, dispersion and turbulence model whether these bubbles are inside its range, with the range and one reason. Ranges not checked against the original paper are marked as not verified. The panel shows it next to the three choices and the chat read tool returns the same object. It never changes a setting or blocks a run.
  - **Turbulence (`constant/turbulenceProperties.{air,water}`):**
    - `two_phase_turbulence` (enum `{"laminar", "kEpsilonSato", "mixtureKEpsilon"}`, default `"kEpsilonSato"`; section 5 gives the reason for the default):
      - `kEpsilonSato`: water `LaheyKEpsilon` with `Cp 0` and `Cmub 0.6` (liquid k-epsilon with wall functions plus the Sato bubble viscosity `0.6 d α u_r`), air `continuousGasKEpsilon`. Fits dispersed bubbles at a gas fraction up to about 0.2 with turbulence driven by liquid shear or circulation. It does not model turbulent energy made by bubble wakes, so `k` is low where the mean shear is weak.
      - `mixtureKEpsilon`: both phases, v2412 defaults. Made to cover any gas fraction; in v2412 its dissipation gets no wall function (section 5), so read wall-bounded columns with caution.
      - `laminar`: no turbulence model.
  - **Boundary & initial conditions (`0/*`, `system/setFieldsDict`):**
    - `inlet_alpha_gas` (real in `(0.0, 1.0]`, default `0.5`, dimensionless `alpha.air` on `inlet` sparger patch),
    - `inlet_gas_velocity_m_s` (real `> 0`, default `0.02`, `m/s`, inward normal speed of `U.air` on `inlet` patch; patch superficial gas velocity is `inlet_alpha_gas * inlet_gas_velocity_m_s`),
    - `inlet_liquid_velocity_m_s` (real `>= 0`, default `0.0`, `m/s`, inward normal speed of `U.water` on `inlet` patch),
    - `outlet_pressure_pa` (real `> p_min_pa`, default `101325.0`, `Pa`, on the `outlet` degassing patch),
    - `outlet_pressure_condition` (enum `{"prghTotalPressure", "prghPressure"}`, default `"prghTotalPressure"`, type of `p_rgh` on `outlet`). `prghPressure` (the v2412 bubbleColumn tutorial value) holds the static pressure also where headspace gas re-enters, which supplies kinetic energy for free: in the Deen column a headspace vortex at the open top grew from 0.8 to 3.7 to 15 m/s between 21 and 23 s while the through-flow was about 5 mm/s, and the time step collapsed from 1.9e-3 to 8e-5 s. `prghTotalPressure` lowers the static pressure of re-entering gas by its dynamic pressure; outflow is treated identically,
    - `initial_liquid_fill_fraction` (real in `(0.1, 1.0]`, default `0.85`, fraction of domain span along the anti-gravity axis initialized to liquid `alpha.air = 0` via `setFields`, with headspace above initialized to `alpha.air = 1`; `1.0` initializes the full domain to `alpha.air = 0` without running `setFields`),
    - `operating_temp_k` (real in `[273.15, 373.15]`, default `293.15`, `K`, isothermal initial/boundary `T.air` and `T.water`).
  - **Transient numerics & time-averaging (`system/controlDict`, `system/fvSchemes`, `system/fvSolution`):**
    - `end_time_s` (real `> 0`, default `10.0`, `s`),
    - `delta_t_s` (real `> 0` and `<= end_time_s`, default `0.005`, `s`),
    - `adjust_time_step` (enum `{"yes", "no"}`, default `"yes"`),
    - `max_co` (real in `[0.05, 1.0]`, default `0.5`),
    - `max_delta_t_s` (real `>= delta_t_s` and `<= end_time_s`, default `0.05`, `s`),
    - `write_interval_s` (real `> 0` and `<= end_time_s`, default `1.0`, `s`),
    - `averaging_start_s` (real `>= 0` and `< end_time_s`, default `5.0`, `s`, start of the deterministic written-field averaging window),
    - `n_outer_correctors` (int in `[1, 10]`, default `3`),
    - `n_correctors` (int in `[1, 5]`, default `1`),
    - `n_alpha_subcycles` (int in `[1, 8]`, default `2`),
    - `n_limiter_iterations` (int in `[1, 50]`, default `10`; `nLimiterIter` of `alpha.air` in `system/fvSolution`): sweeps of the MULES flux limiter; OpenFOAM's own default of 3 leaves it unconverged and lets `alpha.air` undershoot 0 slightly. A second source of undershoot is the explicit `div(phi)*alpha` term, taken from the previous outer iterate: with `n_outer_correctors` 3 the Deen column showed pre-clamp minima down to -1.8e-6 (the solver then clamps the field to `[0, 1]`). The Deen validation therefore uses `n_outer_correctors` 1, `n_correctors` 3 and a first step of 1e-4 s,
    - `face_momentum` (enum `{"yes", "no"}`, default `"yes"`; `PIMPLE/faceMomentum` in `system/fvSolution`). The face-based momentum formulation keeps the relative-velocity Courant number bounded at the resolved free surface; with `"no"` (the v2412 bubbleColumn tutorial value) the Deen column showed relative-velocity Courant spikes above 10 and a solver abort after about 2.2 s.
    - `temperature_limiter` (enum `{"limitTemperature", "none"}`, default `"limitTemperature"`; `constant/fvOptions`) and `temperature_limit_band_k` (real in `[0.1, 100]`, default `10.0`, `K`): v2412 `twoPhaseEulerFoam` always solves both phase energy equations, so the isothermal contract bounds `T.air` and `T.water` to `operating_temp_k ± temperature_limit_band_k`. Without the bound the Deen column drove `T.air` below 0 K after a relative-velocity spike, which makes the `perfectGas` air density and the `SchillerNaumann` Reynolds number negative and aborts the solver (SIGFPE). How many cells the bound clamped is reported in the `temperature_limit` observable; any clamp, a non-finite unlimited temperature, or a phase with no limiter lines in the log fails the run.
  - **Run limits & resources:** reuses `wall_seconds`, `memory_mb`, `disk_mb`, `processors` from Spec 491.
- **Deferred native settings (explicitly refused for both user and AI with reasons):**
  - Population balance and polydisperse bubble-size models (`populationBalance`, `IATE`, `velocityGroup`, `coalescence`, `breakup`): reserved for the dedicated Population Balances block (42df step 4b).
  - Phase change, gas–liquid mass transfer, and reacting species (`reactingTwoPhaseEulerFoam`, `interphaseMassTransfer`, `Higbie`, `kLa`): deferred to a dedicated multiphase mass-transfer slice.
  - Free-surface VOF (`interFoam`, `interIsoFoam`), multiphase LES, wall lubrication models (`wallLubrication`, `Antal`, `Frank`), >2 phases (`multiphaseEulerFoam`), and non-isothermal gas–liquid heat transfer validation: each requires its own validation contract in later 477 slices.

### 2. Execution, telemetry, observables, and coverage (`euler_euler_execution.py`)

- Add `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py` and dispatch to it from `generic_flow_execution.py::execute_generic_flow` when `solver_mode == "twoPhaseEulerFoam"`.
- Tool registry IDs: `openfoam_twophaseeulerfoam` (`twoPhaseEulerFoam`), `openfoam_setfields` (`setFields`), and `openfoam_postprocess` (`postProcess`), resolved through `registry.py::resolve_tool` / `run_tool` (which already applies the OpenFOAM v2412 environment for `openfoam_*` tool IDs).
- Reuse Spec 491's fail-closed mesh verification (`polymesh_sha256`, `candidate_digest`, `mesh_setup_digest`) and `2/polyMesh` copy into `constant/polyMesh`.
- Compute the mesh bounding box from `constant/polyMesh/points` to construct `system/setFieldsDict` along the anti-gravity axis when `initial_liquid_fill_fraction < 1.0`, and to compute the unit inward normal on the `inlet` patch for `U.air` and `U.water` (derived from `polyMesh/faces`, `points`, `owner`, and `boundary` so arbitrary patch orientation works without assuming a fixed coordinate axis).
- Write valid OpenFOAM v2412 dictionaries (`0/*`, `constant/*`, `system/*`). The solver `system/controlDict` contains no field function objects. A separate `system/postProcessDict` runs function objects after a clean solver exit:
  - Time-weighted means of written `alpha.air`, `U.water`, and `p_rgh` fields over the averaging window are calculated in Python with bounded gap and coverage checks,
  - `volFieldValue` (`volAverage`) on `alpha.air` (domain gas holdup) and `mag(U.water)` / liquid volume fraction,
  - `surfaceFieldValue` (`sum` and `areaAverage`) on `inlet` and `outlet` for `phi.air`, `phi.water`, `alpha.air`, and `p_rgh`.
- Execute `openfoam_setfields` (when `initial_liquid_fill_fraction < 1.0`), optional `openfoam_decomposepar`, `openfoam_twophaseeulerfoam` (or `openfoam_mpiexec` when `processors > 1`), optional `openfoam_reconstructpar`, and `openfoam_postprocess` under shared `run_limits` and cooperative `cancel`. Every tool must exit zero; the solver must also print `End`.
- Stream progress events (`Time`, `Courant Number`, `Phase-1 volume fraction`, solver residuals) to `events.jsonl` and parse final/time-averaged observables:
  - `mean_gas_holdup` (time-averaged over `[averaging_start_s, end_time_s]` in liquid zone / domain),
  - `max_gas_holdup` (coarse backend boundedness gate, must lie within `[-0.001, 1.001]`; the strict criterion-1 bound `alpha >= -1e-12` is checked by the validation harness),
  - `superficial_gas_velocity_m_s` (derived from inputs as `inlet_alpha_gas × inlet_gas_velocity_m_s`, not measured, because a reference area is undefined for an arbitrary mesh; explicitly labelled),
  - `mean_liquid_velocity_m_s`, `max_liquid_velocity_m_s`,
  - `gas_mass_flow_in_kg_s`, `gas_mass_flow_out_kg_s`, `gas_mass_imbalance_rel`: time-weighted patch-face sums of written `phi.air * alpha.air * p/(R_specific*T.air)`, with gas molar weight read from the case's `thermophysicalProperties.air` and the basis reported in `gas_mass_flow_basis`,
  - `liquid_volume_drift_rel` (relative change in $\int (1-\alpha_{\text{air}})\,dV$ between $t=0$ and the latest written field time, reported as `field_sample_time_s`; that time must be within one write interval of the solver's final time),
  - `pressure_drop_pa` (time-averaged $\Delta p_{\text{rgh}}$ inlet-to-outlet, labelled explicitly),
  - `final_time_s`, `max_courant_number`.
- Emit a Spec 470 physical coverage manifest:
  - `solved_domain`: checked Spec 478 mesh run, patches, and enclosed internal body (if present),
  - `modelled_physics`: transient isothermal Euler–Euler gas–liquid two-phase flow, interphase drag (`drag_model`), virtual mass (`virtual_mass_coeff`), optional lift/turbulent dispersion, turbulence mode (`two_phase_turbulence`),
  - `validity_range`: the regime, each selected closure with its status and range, one fixed bubble size, and that break-up and coalescence are not modelled (Spec 507); `out_of_range` when a selected closure is outside its range,
  - `unmodelled_physics`: `population_balance_polydispersity`, `interphase_mass_transfer`, `free_surface_interface_tracking`, `thermal_heat_transfer`, `wall_roughness`, `non_newtonian_rheology`, `radiation`, `conjugate_heat_transfer`.

### 3. Persistence, REST, Hermes AI tools, and UI

- **Persistence & REST (`design_generic_cfd.py`):** zero SQLite schema changes; reuse existing `design_component_generic_cfd_setups`, `design_component_generic_cfd_undo`, and `/generic-cfd-*` routes. Add explicit cross-field validation (`outlet_pressure_pa > p_min_pa`, `averaging_start_s < end_time_s`, `delta_t_s <= max_delta_t_s <= end_time_s`, non-zero `gravity_m_s2`).
- **Hermes AI tools (`generic_cfd_tool.py`):** `jarvis_generic_cfd_read` and `jarvis_generic_cfd_act` work seamlessly with `solver_mode="twoPhaseEulerFoam"`, returning all Euler–Euler settings, sources, observables, coverage, and one-click Undo.
- **Design → CFD → Physics UI (`frontend/src/api/designProject.ts`, `frontend/src/pages/cfdGenericFlowSetup.ts`, `frontend/src/pages/CfdGenericFlowPanel.tsx`):**
  - Add `twoPhaseEulerFoam` section grouping (`phases`, `interphase`, `two_phase_bc`, `transient_numerics`),
  - Render multiphase observables in `observableRows` with clear units and labels,
  - Keep existing `simpleFoam` and `buoyantBoussinesqSimpleFoam` UI behaviour and tests intact,
  - Add/extend browser walk (`e2e/`) proving clean-profile reachability from `/` → Design → CFD → Physics → select `twoPhaseEulerFoam` → edit native interphase/bubble setting → save → run → inspect multiphase observables, coverage, and Undo.

### 4. Public-case validation (Real OpenFOAM v2412, required before closure)

Per `req-f75e488b`, offline fake-tool tests never close a CFD stage. Before closure, run real OpenFOAM v2412 (`twoPhaseEulerFoam` + `setFields`) on isolated data roots for three public cases. Cases 1 and 3 take the same closure set, unchanged; no band is widened and no coefficient tuned to pass. The validation scripts ask for a 1 GiB memory limit (twice the largest recorded peak; MPI ranks are not covered by the monitor) and refuse before meshing on a host that cannot give it.

1. **Case 1 — Deen, Solberg & Hjertager (2001) Rectangular Bubble Column** (*Chem. Eng. Sci.* 56:6341–6349): $0.15\text{ m} \times 0.15\text{ m} \times 0.45\text{ m}$ liquid height ($0.55\text{ m}$ total column height with headspace), central bottom sparger, air–water at $293.15\text{ K}$, $d_b = 4\text{ mm}$, column superficial gas velocity $u_{sg} = 0.0049\text{ m/s}$, `IshiiZuber` drag, `Tomiyama` lift, `Burns` dispersion, `Cvm = 0.5`, `kEpsilonSato`. The open-top runs model 1.0 m of total height (more headspace than the column), liquid height unchanged. The floor sparger is modelled as a near-floor inlet within two background cells of the floor, recorded as a mesh-resolution caveat (criterion 5).
   - **Predeclared acceptance criteria:** solver completes cleanly to `end_time_s` with no divergence; $\alpha_{\text{air}} \ge 0$ within floating round-off ($10^{-12}$) and $\le 1.001$; no limitTemperature clamp event and complete limiter telemetry (a clamp alters the energy solution); liquid volume drift $|\Delta V_L / V_{L,0}| \le 3\%$; quasi-steady time-averaged global gas holdup in the published Deen (2001) / drift-flux band $[0.012, 0.035]$; mean upward liquid circulation velocity $> 0.05\text{ m/s}$. Record exact settings, mesh count, wall time, and observables as evidence.
   - **What the holdup band is:** a published / drift-flux range, not a measurement of the holdup of this column. Passing it is weaker evidence than Case 3.
   - **Recorded result with `kEpsilonSato` (current default, `7967da5a`, `502-deen-7967da5a`):** **PASSED** (`bands_met: true`, `case_1_proven: true`). Settings: `kEpsilonSato`, `IshiiZuber`, `Tomiyama`, `Burns`, `Cvm = 0.5`, $d_b = 0.004\text{ m}$, `prghTotalPressure`, `n_outer_correctors = 1`, `n_correctors = 3`, `delta_t_s = 1e-4`, `max_delta_t_s = 0.02`, `end_time_s = 40.0`, `averaging_start_s = 15.0`, 8 MPI ranks. Mesh `15 × 15 × 100` (`188,620` cells), wall time `8660.0 s`, `final_time_s = 39.9993 s`: global gas holdup `0.02134` (in `[0.012, 0.035]`), mean upward liquid velocity `0.0530 m/s` (`> 0.05`), liquid volume drift `-6.99e-6` (`<= 0.03`), gas mass imbalance `8.88e-5`, $\alpha_{\min} = -2.41 \times 10^{-18}$ (within `-1e-12`), $\alpha_{\max} = 1.0$, max Courant `0.3204`, `0` temperature-clamp events (`air` 289.83–295.30 K, `water` 292.83–293.47 K). Subject to criterion 5 near-floor sparger caveat (`20 mm` above floor, `430 mm` aerated height).
   - **Historical record with `mixtureKEpsilon` (former default):** 40 s at `6fa1bb3f`, holdup 0.0163 (in the band), gas mass imbalance 0.04 %, no temperature clamp, mean upward liquid velocity 0.117 m/s, liquid volume drift below 0.001 %. These numbers come from the recorded solver output of that run read again with the end-of-run check of `471a9f51`; the run itself was refused by the earlier, wrong check.
   - **Recorded failure:** with `SchillerNaumann` drag, no lift and no dispersion the 40 s run gave holdup 0.0109 (below the band) and was refused for 78 temperature-clamp log lines (evidence `502-deen-Q-3bec9128`). It stays a failure.
2. **Case 2 — Generic Two-Part CAD Airlift (Enclosure + Internal Draft Baffle on a checked Spec 478 mesh):** proves end-to-end Spec 478 checked mesh → `twoPhaseEulerFoam` with positive gas holdup, buoyancy-driven liquid circulation around the internal body, mass/volume conservation checks, Spec 470 coverage manifest, and stale-mesh invalidation when geometry or mesh changes.
   - **Recorded result with `kEpsilonSato` (`7967da5a`, `502-airlift-7967da5a`):** **PASSED** (`bands_met: true`, all checks passed). Settings: `kEpsilonSato`, `IshiiZuber`, `Tomiyama`, `Burns`, `Cvm = 0.5`, $d_b = 0.004\text{ m}$, `end_time_s = 20.0`, `averaging_start_s = 10.0`, 8 MPI ranks. Mesh `20 × 8 × 48` (`109,528` cells), wall time `3025.4 s`, `final_time_s = 19.9990 s`: gas holdup `0.00740`, circulation in $z \in [0.15, 0.40]\text{ m}$ of `+0.0334 m/s` (riser, `20,690` cells) and `-0.0351 m/s` (downcomer, `20,690` cells), liquid volume drift `9.87e-6`, gas mass imbalance `-9.73e-6`, $\alpha_{\min} = -1.29 \times 10^{-6}$, $\alpha_{\max} = 1.0$, `0` temperature-clamp events, `13` Spec 470 coverage entries, and stale-mesh invalidation passed (`generic_cfd_setup_stale` refused new run after geometry change).
3. **Case 3 — Díaz et al. (2008) partially aerated flat bubble column** (*Chem. Eng. J.* 139:363–379; original not read, data as reused by arXiv 1906.01189): 0.2 m wide, 0.04 m deep, water to 0.45 m, sparger of eight 1 mm holes at 6 mm pitch (modelled as a 24 × 12 mm inlet, the top face of a box, 30 mm above the model floor; water stands 0.45 m above the inlet), $u_{sg} = 0.0024\text{ m/s}$, $d_b = 5.05\text{ mm}$ as published, the Case 1 closures unchanged. Driver: `e2e/euler_diaz_validation.py`; 620 mm of domain (140 mm headspace). Declared before any run:
   - **Measured:** total gas holdup 0.0069 and plume oscillation period 11.38 s. No measurement uncertainty was found.
   - **Declared engineering bands, not uncertainties** (largest relative error of the three published simulations in arXiv 1906.01189, Table 5): holdup $0.0069 \pm 11\%$ = $[0.0061, 0.0077]$; period $11.38\text{ s} \pm 22\%$ = $[8.88, 13.88]\text{ s}$. The period band is wide because published k-ε simulations under-predict it.
   - **Window:** period from upward mean-crossings of the horizontal liquid velocity in a fixed box 0.225 m above the inlet (at least 5 periods, rms at least 0.02 m/s); holdup averaged over whole periods after 30 s, up to 150 s, as the mean gas fraction from the inlet to 0.40 m above it (free-surface cells excluded).
   - **Mesh pair, fixed geometry:** 25 × 5 × 75 (about 8.2 mm) and 35 × 7 × 106 (about 5.8 mm) cells, no refinement, ratio 1.4; the bubble diameter limits the finer mesh and the 40 mm depth limits how coarse the other can be (two cells between the box and each wall). Two earlier declared geometries had one, and the independent mesh reading refused them in meshing-only probes; the check was kept, bands and window unchanged. The fine mesh must meet both bands, and holdup and period of the two meshes must agree within 10 %.
   - Also required: clean completion, $\alpha$ bounds, no clamp, liquid volume drift $\le 3\%$, and inlet gas mass flow within 5 % of the published one.
   - **Recorded result with `kEpsilonSato` (`7967da5a`):** **holdup PASSED, oscillation period FAILED** (`bands_met: false`, untouched closures, no band widened, not relabelled as a pass). Both runs used `kEpsilonSato`, `IshiiZuber`, `Tomiyama`, `Burns`, `Cvm = 0.5`, $d_b = 5.05\text{ mm}$, `n_outer_correctors = 1`, `n_correctors = 3`, `end_time_s = 150.0`, `averaging_start_s = 30.0`, 4 MPI ranks, `0` temperature-clamp events:
     - **Coarse (`25 × 5 × 75`, `9,369` cells, `1796.6 s` wall time, `502-diaz-coarse-7967da5a-r3`):** `final_time_s = 150.0022 s`, holdup `0.00716` (`+3.7%` vs `0.0069`, **PASSED** `[0.006141, 0.007659]`), plume oscillates (`rms = 0.112 m/s`, `7` periods in `37.3–137.4 s`), period `14.30 s` (`+25.6%` vs `11.38 s`, **FAILED** `[8.88, 13.88] s` band), liquid volume drift `1.75e-4`, inlet gas flow `2.4056e-5 kg/s` vs published `2.4070e-5 kg/s` (**PASSED**), $\alpha_{\min} = -5.50 \times 10^{-19}$.
     - **Fine (`35 × 7 × 106`, `25,955` cells, `3841.3 s` wall time, `502-diaz-fine-7967da5a-r4`):** `final_time_s = 149.9982 s`, holdup `0.00699` (`+1.3%` vs `0.0069`, **PASSED** `[0.006141, 0.007659]`, `2.4%` mesh agreement), plume oscillates (`rms = 0.111 m/s`, `6` periods in `43.4–139.3 s`), period `15.98 s` (`+40.4%` vs `11.38 s`, **FAILED** `[8.88, 13.88] s` band, `10.5%` mesh shift vs coarse), liquid volume drift `1.34e-4`, inlet gas flow `2.4060e-5 kg/s` (**PASSED**), $\alpha_{\min} = -1.44 \times 10^{-18}$.
   - **Recorded miss with `mixtureKEpsilon`:** at `471a9f51` both meshes ran to 150 s cleanly and neither plume oscillates (probe rms 0.0008 and 0.0024 m/s), so there is no period and no holdup over whole periods. The mean region gas fraction after 30 s was 0.0067 (coarse) and 0.0064 (fine). Section 5 gives the cause. It stays a miss.

**Validation boundary at `7967da5a` (`kEpsilonSato`):**
- **Where validated:** Case 1 (Deen holdup, upward liquid circulation, mass/volume conservation), Case 2 (two-part CAD airlift circulation, holdup, staleness invalidation), and Case 3 (Diaz global gas holdup on both coarse and fine meshes with `2.4%` mesh agreement; qualitative plume oscillation `rms` ~`0.11 m/s`).
- **Where NOT validated:** Unsteady plume oscillation period on Case 3 (`14.30 s` coarse, `15.98 s` fine vs `11.38 s` measured / `[8.88, 13.88] s` declared band with untouched monodisperse URANS `kEpsilonSato`, `10.5%` mesh shift), bubble-induced turbulence velocity fluctuations, and polydisperse breakup/coalescence (deferred to Spec 507).

### 5. Case 3: why the plume is damped (diagnosis, never acceptance)

**Read from the written fields of the runs at `f204f021` and `471a9f51`** (fine mesh unless stated; measuring region from the inlet to 0.40 m above it, at 150 s):

- The bubble source of `mixtureKEpsilon` supplies most of the turbulent kinetic energy: 8.5e-3 m²/s³ against 3.1e-3 from liquid shear (means over the region).
- 68 % of the region has almost no gas (`alpha.air` ≤ 1e-4), and the eddy viscosity is highest there: 3.5e-4 m²/s with a turbulence length of 13 mm, against 1.2e-4 and 2.6 mm inside the plume. A bubble-size estimate (Sato, `0.6 d α u_r`) gives 1.7e-5 inside the plume and zero outside it.
- The eddy viscosity builds from 6e-6 (2 s) to 2.9e-4 (35 s), about 300 times the molecular value of water; the plume starts to swing (gas centre 3 mm off the axis at 35 s) and then returns to the axis.
- Coarse (8.2 mm) and fine (5.8 mm) meshes both stay still (coarse probe velocity rms 0.0008 m/s), so cell size does not explain it. `k.water/km` is 0.99 to 1.00, so the mixture averaging does not either. Tomiyama lift is +0.17 at 5.05 mm, the expected sign below about 5.8 mm.

**Predictions, written before the diagnostic runs.** Coarse mesh, 80 s, the case of the `471a9f51` coarse run with one change each; "swings" means a probe velocity rms of at least 0.02 m/s over 20 to 80 s. New turbulence choices are applied to the water, with the air laminar.

| Run | One change | Prediction |
| --- | --- | --- |
| D1 | `laminar` | Swings, irregularly; mean crossing period between 5 and 20 s. |
| D2 | `mixtureKEpsilon` with its bubble source off (`Cp 0`; diagnostic only, never a setting) | Mean eddy viscosity of the region below 1e-4 m²/s (from 2.9e-4) and the plume swings. |
| D3 | liquid k-epsilon without bubble terms (`LaheyKEpsilon` with `Cp 0`, `Cmub 0`; air `continuousGasKEpsilon`) | As D2, eddy viscosity and probe rms within 30 % of D2. |
| D4 | liquid k-epsilon plus the Sato bubble viscosity (the same pair with `Cp 0`) | Swings; period between 8 and 14 s; rms within 30 % of D3. |
| D5 | turbulent dispersion `none`, `mixtureKEpsilon` unchanged | Does not swing (rms below 0.01 m/s). |

D3 and D4 were first written as `kEpsilon` and `kOmegaSSTSato`. Neither can start in a column with a gas headspace, seen in start-up checks of a few time steps before any diagnostic run: their water equations are weighted by the water fraction, which is exactly zero there, and `twoPhaseEulerFoam` stops with a floating-point error in the first step. The only native pair built for a vanishing liquid is `LaheyKEpsilon` (water) with `continuousGasKEpsilon` (air). With its bubble source (`Cp 0.25`) that pair diverges here at 0.05 s; in v2412 that source enters the k equation only (the log reads `C3 0`). D3 and D4 therefore take it with `Cp 0`.

**Results** (means and rms over 20 to 80 s; holdup is the region gas fraction; the coarse `mixtureKEpsilon` run has probe rms 0.0008 m/s and holdup 0.0067):

| Run | Eddy viscosity (m²/s) | Probe rms (m/s) | Crossing spacing (s) | Holdup | Prediction |
| --- | --- | --- | --- | --- | --- |
| D1 `laminar` | 0 | 0.083 | 9.6 (6 periods, 6.5 to 13.6) | 0.0063 | held |
| D2 bubble source off | 2.3e-3 | 0.0000 | none, steady | 0.0102 | **failed**: the viscosity rose and the plume froze |
| D3 liquid k-epsilon | 6.4e-5 | 0.083 | 10.5 (2 periods, from 48 s) | 0.0063 | swings; "as D2" failed |
| D4 with Sato viscosity | 7.2e-5 | 0.094 | 13.2 (3 periods, from 38 s) | 0.0069 | held |
| D5 no dispersion | 6.7e-4 | 0.0015 | none | 0.0064 | held |

**Cause.** The plume is held still by too large a liquid eddy viscosity: each run with `mixtureKEpsilon` stays still, and each run with a small one or none swings. The first idea, that the bubble source makes it large, was wrong (D2). The reason found is that v2412 `mixtureKEpsilon` applies no wall function to the dissipation it solves. `mixtureKEpsilon.C::epsilonBoundaryTypes` turns every fixed-value type of the water's `epsilon` into plain `fixedValue`, and `epsilonWallFunction` is one, so the written `epsilonm` has `fixedValue` on the walls and the cells beside them are solved freely. In the cells on the front and back walls the dissipation is 1.3e-2 m²/s³ against 4.8e-2 from the log law (fine run, 150 s), and 1.7e-3 against 6.3e-2 in D2; liquid k-epsilon (D3) gives the log-law value. This comes from the source and the written fields: no run isolates it, which would need a rebuilt solver.

**The other candidates.** Cell size: both meshes stay still and `laminar` swings on the coarse one. Symmetric start: D1, D3 and D4 leave the axis without any added disturbance. Sparger box with liquid below it: the same geometry swings in D1, D3 and D4. Averaging of mixture against phase equations: `k.water/km` is 0.99 to 1.00. Lift sign: correct, and the swinging runs keep `Tomiyama`. Turbulent dispersion: removing it does not free the plume (D5).

**Change.** `kEpsilonSato` is added and is the default. The argument does not use Case 3: every column and airlift this tool solves is bounded by walls, wall dissipation is a first-order sink of turbulence there, and a default model must have it. The bubble part of `kEpsilonSato` has the length scale of the bubble and is zero where there are no bubbles (Sato & Sadatomi 1981, as the installed `kOmegaSSTSato` source cites it; original not read). Published simulations of Case 3 also use liquid k-epsilon without a bubble source and oscillate (arXiv 1906.01189, periods 8.9 to 9.4 s). Stored setups and past runs keep `mixtureKEpsilon` and their digests.

**Validation boundary at `7967da5a` (`kEpsilonSato`):** Cases 1, 2 and 3 ran at one head (`7967da5a`).
- **Validated:** Case 1 (Deen holdup `0.02134`, upward liquid `0.0530 m/s`, mass/volume conservation), Case 2 (two-part CAD airlift circulation `+0.0334 / -0.0351 m/s`, holdup `0.00740`, staleness invalidation), and Case 3 (Diaz global gas holdup `0.00716` coarse / `0.00699` fine with `2.4%` mesh agreement; qualitative plume oscillation `rms` ~`0.11 m/s`).
- **Not validated:** Unsteady plume oscillation period on Case 3 (`14.30 s` coarse, `15.98 s` fine vs `11.38 s` measured / `[8.88, 13.88] s` declared band with untouched monodisperse URANS `kEpsilonSato`, `10.5%` mesh shift), bubble-induced turbulence velocity fluctuations (D3 and D4 are close, and no velocity fluctuation was compared with a measurement), and polydisperse breakup/coalescence (deferred to Spec 507). The v2412 `continuousGasKEpsilon` header calls itself an unpublished numerical framework.

## Native settings: editable and not yet editable

Names are the keys of `SETTING_FIELDS` in `generic_flow_settings.py`; the fixed values are those written by `euler_euler_execution.py`. Users and the assistant edit the same editable settings. Any single-phase setting sent with `twoPhaseEulerFoam` is refused (`SETTING_INCONSISTENT`).

- **Editable for `twoPhaseEulerFoam`:** `gas_mol_weight_g_mol`, `gas_mu_pa_s`, `gas_cp_j_kg_k`, `gas_pr`, `liquid_rho0_kg_m3`, `liquid_mu_pa_s`, `liquid_cv_j_kg_k`, `liquid_pr`, `surface_tension_n_m`, `diameter_model`, `bubble_diameter_m`, `gas_residual_alpha`, `liquid_residual_alpha`, `drag_model`, `lift_model`, `lift_coeff`, `virtual_mass_coeff`, `turbulent_dispersion_model`, `p_min_pa`, `two_phase_turbulence`, `inlet_alpha_gas`, `inlet_gas_velocity_m_s`, `inlet_liquid_velocity_m_s`, `outlet_pressure_pa`, `outlet_pressure_condition`, `initial_liquid_fill_fraction`, `operating_temp_k`, `end_time_s`, `delta_t_s`, `adjust_time_step`, `max_co`, `max_delta_t_s`, `write_interval_s`, `averaging_start_s`, `n_outer_correctors`, `n_correctors`, `n_alpha_subcycles`, `n_limiter_iterations`, `face_momentum`, `temperature_limiter`, `temperature_limit_band_k`. Shared with Spec 491: `solver_mode`, `gravity_m_s2`, `wall_seconds`, `memory_mb`, `disk_mb`, `processors`. `log_mb` (MiB, default 8, range 1–256) caps captured tool output (`output_bytes`) and is Euler-only; the single-phase path keeps its default.
- **Patch roles** follow `region_mapping.py`: `inlet` and `outlet` may sit on either the enclosure or the internal body (for example a sparger or nozzle on an internal body); `enclosure_wall` and `solid_wall` stay on their own part.
- **Single-phase settings refused for `twoPhaseEulerFoam`:** `nu`, `rho_ref`, `cp_j_kg_k`, `beta`, `TRef`, `Pr`, `Prt`, `simulationType`, `RASModel`, `inlet_turbulence_intensity`, `inlet_mixing_length_m`, `relax_p`, `relax_U`, `relax_T`, `relax_turb`, `residual_target`, `convection_scheme`, `nNonOrthogonalCorrectors`, `endTime`, `writeInterval`, `inlet_spec`, `volumetric_flow_rate_m3_s`, `inlet_velocity_m_s`, `inlet_temperature_k`, and the wall thermal-mode and temperature/heat-flux settings. Each is replaced by a Euler-specific setting above or is not yet supported.
- **Fixed in code, not editable yet:**

| Native setting (OpenFOAM entry) | Fixed value | Why it is fixed for now |
| --- | --- | --- |
| Phase blending (`blending`) | linear; max fully dispersed 0.3, partly dispersed 0.5, both phases | No validation evidence for other transition limits. |
| Bubble aspect ratio (`aspectRatio`) | constant, E0 = 1 | Spherical-bubble assumption; shape closures are not validated. |
| Drag regularisation and swarm (`drag`) | residualRe 1e-3; swarmCorrection none, both pairs | Numerical floor and swarm effect are not validated. |
| Segregated drag (`drag`, air and water) | m 0.5, n 8 | Stratified-regime parameters have no validation evidence. |
| Phase heat transfer (`heatTransfer`, RanzMarshall) | residualAlpha 1e-4 | Phase heat transfer is outside the isothermal contract. |
| Wall lubrication (`wallLubrication`) | empty | Deferred to its own validation contract (see Deferred settings in §1). |
| Turbulent dispersion (`turbulentDispersion`, Burns) | sigma 1 | Only the on/off choice is exposed until dispersion is validated. |
| TomiyamaCorrelated coefficient (`drag`, `A`) | 24 (slightly contaminated water) | v2412 requires it; other water purities are not validated. |
| Lift scope (`lift`) | applied to (air in water) only; Tomiyama takes no coefficient | Per-pair lift has no validation evidence. |
| Virtual mass scope (`virtualMass`) | one `Cvm` for both pairs | Per-pair coefficients are not validated. |
| Isothermal diameter reference (`diameterModel isothermal`) | p0 = 1e5 Pa | Reference pressure has no validation evidence for other values. |
| Liquid-phase diameter (`water`) | constant d = 1e-4 m | Placeholder for the continuous liquid phase; not exposed. |
| Water equation of state and molar mass (`thermophysicalProperties.water`) | perfectFluid R = 3000; molWeight 18 | Liquid compressibility constant is not validated for other values. |
| Thermo and transport models (`thermophysicalProperties.{air,water}`) | heRhoThermo, perfectGas / perfectFluid, hConst / eConst, const transport, Hf 0 | Isothermal contract; thermal models are not validated. |
| Turbulent Prandtl (`alphatWallFunction`) | Prt = 0.85 | Used only by the thermal wall function; fixed under the isothermal contract. |
| Initial turbulence seeds (`0/k`, `0/epsilon`, `0/km`, `0/epsilonm`, `0/Theta`, `0/nut`, `0/alphat`) | k, epsilon (and, for `mixtureKEpsilon`, km, epsilonm) = 1e-4; Theta = 0 (inlet and wall 1e-7); nut, alphat = 0 | Seed sensitivity is not validated. |
| Turbulence coefficients (`turbulenceProperties`) | turbulence on, printCoeffs on; `kEpsilonSato`: water `Cp 0`, `Cmub 0.6`, air v2412 defaults; `mixtureKEpsilon`: v2412 defaults. All other coefficients are v2412 defaults | Only the choices in `two_phase_turbulence` are exposed. `Cp` above 0 diverges at start-up with `LaheyKEpsilon`; the other values are not validated. |
| Wall treatment (`0/U.*`, `0/nut.*`, `0/k.*`, `0/epsilon.*`) | no-slip; nutkWallFunction, kqRWallFunction, epsilonWallFunction | Wall roughness is deferred; other wall functions are not validated. |
| Patch BC types (`0/*`) | inletOutlet and pressureInletOutletVelocity at outlet (`p_rgh` type is `outlet_pressure_condition`); fixedValue and fixedFluxPressure elsewhere | Degassing-outlet treatment is not validated for other BC types. |
| Inlet flow direction (`0/U.*`) | inward unit normal of the inlet patch | Derived from geometry by design; no direction override. |
| Headspace initialisation (`system/setFieldsDict`) | box or clipPlane; padding 1e-6 of span (minimum 1e-9) | Geometry-derived; padding is not user-facing. |
| Run layout (`system/controlDict`) | startTime 0, writeControl runTime, ascii writeFormat, general timeFormat, runTimeModifiable yes | The Python parsers read this layout; changing it breaks the telemetry contract. |
| Discretisation schemes (`system/fvSchemes`) | Euler ddt; vanLeer for alpha; limitedLinearV 1 for U; limitedLinear 1 for energy, K, p, turbulence; linear gradient and Laplacian; uncorrected snGrad | Mirror the pinned v2412 bubbleColumn tutorial; alternatives are not validated. |
| Linear-solver tolerances (`system/fvSolution`) | p_rgh GAMG/DIC tolerance 1e-8; U, e, turbulence smoothSolver tolerance 1e-7; relTol 0; minIter 1 | Tutorial values; tolerance changes are not validated. |
| Alpha, correctors and relaxation (`system/fvSolution`) | nAlphaCorr 1; nNonOrthogonalCorrectors 0; all relaxation factors 1 | No under-relaxation or extra correctors until validated. |
| Parallel decomposition (`system/decomposeParDict`) | method scotch | Decomposition method is fixed. |
| Observable functions (`system/postProcessDict`) | gasHoldup, liquidFraction, magLiquidVelocity, liquidSpeedAverage (plain volume average, headspace included; reported with its basis); inlet and outlet phi sums and area averages | These functions define the observable and coverage contract. |
| Analysis constants (Python) | alpha bounds backend gate [-0.001, 1.001], Deen criterion 1 lower bound -1e-12 and upper 1.001; averaging interval write_interval + max_delta_t; 80 % window coverage; R = 8314.46 J/(mol·K); MAX_LIQUID_VOLUME_DRIFT 0.03 (spec band); MAX_GAS_MASS_IMBALANCE 0.10 (engineering limit on the time-averaged patch balance, not a published band; a run whose holdup still grows in the averaging window can exceed it); MIN_LIQUID_ALPHA_FOR_VELOCITY 0.5 | Acceptance constants of this spec, not user settings. |

## Acceptance criteria

1. `generic_flow_settings.py` admits all `twoPhaseEulerFoam` native settings with bounds, units, dictionary targets, and per-field source attribution, refuses all deferred multiphase settings for both user and AI with explicit reasons, and keeps `simpleFoam` / `buoyantBoussinesqSimpleFoam` digests byte-identical.
2. `euler_euler_execution.py` generates valid OpenFOAM v2412 dictionaries (including `setFieldsDict` when `initial_liquid_fill_fraction < 1.0`), verifies mesh/candidate/setup digests fail-closed, executes pinned tools with cancellation and limits, parses multiphase observables, and emits an honest Spec 470 coverage manifest.
3. Offline tests cover settings admission/refusal, dictionary rendering, patch-normal/setFields geometry derivation, observable parsing, fake-tool end-to-end execution, REST routes, Hermes read/act/Undo, and stale-mesh invalidation.
4. Frontend builds cleanly (`npm run build`), static `.mjs` tests cover the `twoPhaseEulerFoam` UI controls and observables, and an AI browser walk from `/` passes on a clean profile with evidence.
5. Real OpenFOAM v2412 public-case validation (Case 1 Deen et al. 2001 bubble column, Case 2 Spec 478 two-part CAD airlift and Case 3 Díaz et al. 2008 flat column) executes on installed `twoPhaseEulerFoam` and `setFields`, meets its predeclared conservation and physical acceptance bands, and records honest evidence (including any mesh-resolution caveat).

## Risk and review tier

- **Risk:** High (external OpenFOAM v2412 solver execution and tool-registry pinning; no SQLite migration).
- **Required evidence:** focused backend tests, `ruff`, `mypy` ratchet, `frontend` build, generated-file checks, clean-profile browser walk, real OpenFOAM v2412 public-case validation run, coordinator full diff review, and one independent High-risk review from a second qualified session.
