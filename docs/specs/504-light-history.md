# 504 — Light exposure along CFD particle paths

Status: draft
Depends on: 491
Per il maintainer: segui le particelle nel fluido e confronta quanta luce ricevono e quanto tempo passano al buio.

## Goal

From a checked steady flow, follow passive tracers, solve a stationary light field on the same fluid mesh and show each tracer's chronological exposure. Provide a qualified input for dynamic Process under Spec 477 stages 3 and 4.

## Why

Two paths can have the same total exposure but different dark intervals. A spatial mean discards this distinction.
Deliver the missing stage 2 track producer first so its independent validation can catch transport errors before adding optics.

## Removes or replaces

Nothing. Existing flow runs and array optics keep their scope. Neither supplies time-resolved exposure on a general mesh.

## What you will see

1. In Design → CFD → Physics scegli il flusso, i punti di rilascio, la sorgente luminosa e la soglia di buio.
2. In Results seleziona una particella per vedere il percorso, la luce nel tempo, la dose e gli intervalli al buio.
3. Controlla gli errori e le verifiche, modifica un parametro e rilancia oppure collega una serie verificata a Process.

## Code facts checked at `3792224a`

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::GenericFlowExecution` records final time, file identities, convergence and observables without a typed trajectory contract.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::execute_generic_flow` reconstructs parallel results before parsing observables. The final time alone cannot authenticate velocity data.
- `backend/app/modules/process_stack/pbr_unit.py::Growth.environment` takes hours and supplies a PAR input in photon flux units.
- `backend/app/modules/environment/profiles.py::CHANNELS` holds `ghi` in W m-2 and `par` in umol m-2 s-1 as UTC-stamped series. `profiles.py::_validate` requires strictly increasing UTC stamps at a fixed `resolution_minutes` of 5, 10, 15, 30, 60 or 1440.
- `backend/app/modules/process_stack/dynamic_models.py::Scenario` binds such profiles (`profiles`, `forcing_profile_id`, `par_from_ghi_factor`). `backend/app/modules/process_stack/dynamic_engine.py::_profile_par` reads `par`, or `ghi` times the declared factor, and holds the interval-end value over the preceding interval (`temporal_rule` in the same file). No consumer reads W/m² as incident radiation without that conversion.
- `backend/app/modules/process_stack/dynamic_engine.py::_prepare_t2_optics` takes `dni` and `dhi` from the same profile at a resolution of at most `optics_t2.OPTICS_RESOLUTION_MAX_MIN`. It is a sun-position optics model, not a sink for a measured in-fluid history.
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::native_candidate_solids` accepts exactly two unconnected solids, so the generic mesh path cannot mesh a single bare pipe solid. `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py` offers `simulationType` laminar or RAS and `inlet_spec` `volumetric_flow_rate`. `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::generic_flow_dictionaries` sets `noSlip` on the enclosure and solid walls and `flowRateInletVelocity` at the inlet.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_generic_flow_run` starts generic flow work.
- `backend/app/modules/workspaces/design_generic_cfd.py::_with_run_staleness` compares geometry, mesh setup, flow setup and mesh run identity.
- `backend/app/modules/process_stack/optics_t2.py::ArrayModel` models array optics separately from generic CFD.

## Capability map entries touched

- `backend/app/modules/bluecad` and `backend/app/modules/workspaces` — wired through generic CFD setup, run and Results controls.
- `backend/app/modules/agents` — wired through existing generic CFD read and act tools.
- `backend/app/modules/process_stack` — wired through explicit selection of a qualified history in Process.

## Scope

In scope, delivered in order with separate evidence for each step

1. **Tracks.** At source completion, after successful reconstruction for parallel runs, record the SHA-256 digest of the final full-domain U file with its time and mesh identity in the source run. Verify the exact bytes consumed against that record. Reject missing, modified, processor-only or legacy unverified fields and offer a flow rerun. Never establish trust by hashing a legacy file on first use. Read the verified final velocity field of a finished, converged single-phase Spec 491 run. Integrate dx/dt = U(x) on the checked mesh for massless, uncoupled tracers. Accept explicit in-fluid seed positions (m), release times, maximum step and duration (s), and step limit. Record stable particle ID, physical time, position, cell crossings and termination (outlet, duration, wall contact, lost, limit). Never cross a solid or treat solver iterations as elapsed seconds. Show tracks and residence times independently.
2. **Light.** Use pinned OpenFOAM fvDOM for a steady, single grey band, homogeneous absorbing medium with a collimated external beam and black walls. Route: `useExternalBeam` with `solarCalculatorCoeffs` (constant `sunDirection`, `directSolarRad` in W/m², `diffuseSolarRad 0`) and `spectralDistribution (1)`. Run it on a derived frozen-flow thermo case (`buoyantSimpleFoam`, `g = 0`, `U = 0`) built on the same checked mesh. Never use the incompressible Spec 491 case. The entry window is the set of patches with `transmissivity` > 0 in `boundaryRadiationProperties`. Require a 3-D mesh and refuse `empty` patches. Refuse the `qRadExt` boundary route: it misaligns the beam and loses it to side walls. The beam has no shadowing. Every patch with transmissivity > 0 facing the beam receives it, so internal obstacles must have transmissivity 0. Isolate the beam from thermal emission: uniform temperature ≈10 K for fluid and walls, walls with emissivity 1. After the run record max T and 4σT⁴, and refuse the result if 4σT⁴ exceeds 0.1% of the incident flux (the preflight measured about 0.002% at 10 K). Save scalar G (W/m²) per fluid cell and the window definition. fvDOM writes G = q·ω/|dAve| for the beam ray, not q. Block unsupported conditions.
3. **Exposure.** Split each track at face crossings. Integrate piecewise constant cell G over actual dwell times. Save ordered intervals with G, cumulative radiant exposure (J/m²), time-weighted mean G, time below an editable threshold (W/m²), longest contiguous dark spell and transition count. Equality is light. Show per-path plots and ensemble distributions with equal weight per complete path, included and excluded counts and reasons.
4. **Process.** Keep binding and execution disabled until an accepted contract names a concrete Process consumer and input port for scalar incident radiation in W/m² on a seconds clock and an end-to-end round trip proves that consumer receives the original values and interval boundaries. Checked at `3792224a`: no compatible sink exists. The nearest port is an environment profile channel `ghi` (W m-2) bound through `Scenario.profiles`, but it is UTC-stamped at 5 minutes or coarser, holds the interval-end value and is consumed only as PAR through `par_from_ghi_factor`. A compatible port also needs a seconds clock with sub-5-minute intervals, half-open interval boundaries and no conversion. No claim is made that the current port can be extended. Never implicitly convert to PBR photon flux or hours. Once proven, let the user bind one qualified trace to a compatible time-dependent input. Version the interval table and mapping with run, particle, units, time origin, validity domain and evidence links. Use half-open intervals in physical seconds, refuse missing coverage or extrapolation, and recheck qualification at execution.

Binding exclusions include inertial particles, diffusion, feedback, transient flow, multiphase coupling, scattering, spectral conversion, growth models and automatic Process publication. Each needs separate physics or validation. No dependence on Euler–Euler.

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/`, `configs/bluecad_tools.yaml`
- `backend/app/modules/workspaces/design_generic_cfd.py`, `backend/app/modules/agents/hermes/generic_cfd_tool.py`
- `backend/app/modules/process_stack/`, `frontend/src/pages/CfdGenericFlowPanel.tsx`
- `backend/tests/`, `frontend/tests/`, `e2e/`

## Design constraints

- Reuse the generic CFD lifecycle, limits, cancellation and ownership checks. Keep source runs immutable. Bind derived runs to workspace, component, geometry, mesh and field hashes, solver version, source times, settings and algorithm version. Reject mixed meshes, stale or missing inputs, invalid dimensions, nonfinite values, negative G and non-increasing times. Preserve real zeroes. Report partial tracks separately.
- Expose every supported control in Physics and chat with identical ranges, units, source (default, local model, chat or user), undo for assistant edits and explicit run control. Keep upstream flow controls editable at their owner. Track integration and interval accounting are deterministic backend operations with the controls above.
- Editable fvDOM controls, with native names: `nPhi`, `nTheta` (rays = 4·nPhi·nTheta), `tolerance` (native default 0, so the loop always runs `maxIter`; show 0, not a convergence value), `maxIter` (default 50), `absorptivity` (1/m), `directSolarRad` (W/m²), `sunDirection`, the window patch set (the `transmissivity` map), the ray convection scheme `div(Ji,Ii_h)` (not an angular scheme; the angular grid is nPhi and nTheta), `Ii` linear solver settings (GAMG smoother, tolerance, relTol, maxIter) and ray under-relaxation. `solverFreq` stays fixed at 1: the frozen flow gives radiation every iteration, so it has no meaning for a stationary field. Cap the ray count to bound run time: 216 rays took 24 s to 347 s on 100 to 200 cells. Show generated dictionaries and fixed model choices (temperature, emissivity, spectral band). Defer scattering, soot, extra emission `E`, reflection and additional bands because the benchmark isolates pure attenuation. Prohibit arbitrary dictionaries and executable input.
- Stage 2 preflight on the installed v2412 runtime was done on 2026-12-22 (slab, k = 0, 5, 10, 100 and 200 cells) and found the route above. Before ready, verify public references and Process input compatibility and complete adversarial review. This draft authorizes no implementation.
- Results retain exact inputs and sources, tool versions, logs, errors, checks and rerun links. Show Spec 470 omissions beside values. Separate mesh, flow convergence, optical convergence and benchmark verdicts. For unfamiliar setups follow Spec 477 paired runs with declared matching criteria, no post-result tuning and both run IDs. A benchmark mismatch must still allow the requested run to proceed subject to normal safety and integrity checks. Preserve both results, label the requested run unvalidated, display numerical discrepancies and block Process reuse.

## Acceptance criteria

1. **Manufactured transport check.** Inject a synthetic uniform velocity field directly into the tracker. At axial speed 0.1 m/s, a tracer 0.1 m from the outlet exits in 1 s by distance/speed. Require residence time within 1% and lateral deviation below 1 mm. This plug field is an algorithm test only.
2. **Real transport check.** Run Spec 491 with laminar flow and no-slip walls in a straight circular pipe at Reynolds number 100. In a verified fully developed section, release tracers at r/R = 0 and 0.5 and measure travel time over two diameters. Independently compute the Hagen–Poiseuille reference from prescribed volumetric flow Q and radius R using u(r) = 2Q/(πR²) × (1 − (r/R)²). Require each travel time within 5% of 4R/u(r). Show velocity profiles at both stations and reject an undeveloped section. References: the Hagen–Poiseuille profile (Bird, Stewart and Lightfoot, Transport Phenomena, section 2.3, flow through a circular tube) and the laminar hydrodynamic development length of Durst, Ray, Ünsal and Bayoumi (2005), J. Fluids Eng. 127:1154–1160, L/D = [0.619^1.6 + (0.0567 Re)^1.6]^(1/1.6). At Re = 100 this gives 5.8 D. Because `flowRateInletVelocity` imposes a uniform inlet, start the verified section at least 6 D from the inlet and still reject it unless the measured profile matches. Before acceptance confirm the mesh topology: the generic mesh path accepts only two solids, so a bare pipe needs an accepted source, either a second enclosed solid that does not disturb the section or an extension of that path, and the criterion stays blocked until then. Verify an additional checked domain with an internal obstacle has no through-solid segments.
3. On a smooth slab compare normal collimated illumination at 100 W/m² against Beer–Lambert G(x) = 100 exp(−kx) with k = 0, 5 and 10 m⁻¹ over 0.1 m. Compare at cell centres along the beam, requiring maximum absolute error ≤ 2 W/m². Use nPhi 6 and nTheta 9 (216 rays) as the minimum angular set: it gave a maximum error of 0.79 W/m² in the preflight, while (3,5) and (2,3) gave 2.8 and 7.3 W/m². The error is a systematic overestimate at the first cell. Show expected, observed, discrepancy and the beam-ray factor ω/|dAve| (G = q·ω/|dAve|) beside them. Candidate reference is IUPAC Gold Book B00626, converting decadic to natural attenuation.
4. **Manufactured coupled check.** Sample that slab using a prescribed axial trajectory at constant speed u, independently compare exposure with 100(1−exp(−kL))/(ku), or 100L/u at zero absorption, within 3%. Halve the step and refine mesh and angular resolution separately. The angular refinement pair is fixed in advance: (6,9) → a finer set, not (2,3) → (3,5). Report each change and require exposure variation ≤ 2% for each refinement. These proposed bands apply only to the declared cases.
5. On the real no-slip paths, compare exposure in a verified uniform light field against the independently calculated travel times above multiplied by the prescribed G. Require each exposure within 8% and report transport and light errors separately. Never substitute the manufactured speed for local flow.
6. A threshold-only rerun preserves tracks and G and changes only derived threshold metrics and provenance. Results distinguish equal doses with different dark spells. Process reproduces the selected interval sequence and refuses stale, failed, incomplete or out-of-range data.

## Required tests

- Offline analytic fields, fake runner and irregular dwell times. Two seconds at zero then one second at 60 W/m² give 60 J/m², mean 20 W/m² and two dark seconds at threshold 60. Cover repeated crossings, grazing faces, disconnected cells, stalled particles, invalid inputs, cancellation, serial and reconstructed parallel U digests, missing legacy digests, post-run tampering, foreign runs and benchmark failure with retained requested results. Verify absent and incompatible Process ports fail closed, including PBR photon flux and hours.
- Exercise UI and chat parity, undo, source retention, stage invalidation and Process round trip. Run the public cases with real pinned tools under an isolated data root. Walk from a clean browser at `/` through visible controls, inspect tracks and histories, change and rerun, bind in Process and demonstrate blocked reuse after a geometry edit.

## Definition of done

All stages meet the criteria with real solver logs, independent comparisons, browser evidence and review under AGENTS.md. CI passes on the implementation head and the registry reflects the outcome.
