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

## Code facts checked at `a85b1b50`

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::GenericFlowExecution` records final time, file identities, convergence and observables without a typed trajectory contract.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_generic_flow_run` starts generic flow work.
- `backend/app/modules/workspaces/design_generic_cfd.py::_with_run_staleness` compares geometry, mesh setup, flow setup and mesh run identity.
- `backend/app/modules/process_stack/optics_t2.py::ArrayModel` models array optics separately from generic CFD.

## Capability map entries touched

- `backend/app/modules/bluecad` and `backend/app/modules/workspaces` — wired through generic CFD setup, run and Results controls.
- `backend/app/modules/agents` — wired through existing generic CFD read and act tools.
- `backend/app/modules/process_stack` — wired through explicit selection of a qualified history in Process.

## Scope

In scope, delivered in order with separate evidence for each step

1. **Tracks.** Read the verified final velocity field of a finished, converged single-phase Spec 491 run. Integrate dx/dt = U(x) on the checked mesh for massless, uncoupled tracers. Accept explicit in-fluid seed positions (m), release times, maximum step and duration (s), and step limit. Record stable particle ID, physical time, position, cell crossings and termination (outlet, duration, wall contact, lost, limit). Never cross a solid or treat solver iterations as elapsed seconds. Show tracks and residence times independently.
2. **Light.** Use pinned OpenFOAM fvDOM for a steady, single grey band, homogeneous absorbing medium with a directed incident source and absorbing walls. Isolate incident radiation from thermal emission. Save scalar incident radiation G (W/m²) per fluid cell and the illuminated boundary definition. Prove the source, wall treatment and units on the installed runtime before accepting this stage. Block unsupported conditions.
3. **Exposure.** Split each track at face crossings. Integrate piecewise constant cell G over actual dwell times. Save ordered intervals with G, cumulative radiant exposure (J/m²), time-weighted mean G, time below an editable threshold (W/m²), longest contiguous dark spell and transition count. Equality is light. Show per-path plots and ensemble distributions with equal weight per complete path, included and excluded counts and reasons.
4. **Process.** Let the user bind one qualified trace to a compatible time-dependent input. Version the interval table and mapping with run, particle, units, time origin, validity domain and evidence links. Use half-open intervals in physical seconds, refuse missing coverage or extrapolation, and recheck qualification at execution.

Binding exclusions include inertial particles, diffusion, feedback, transient flow, multiphase coupling, scattering, spectral conversion, growth models and automatic Process publication. Each needs separate physics or validation. No dependence on Euler–Euler.

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/`, `configs/bluecad_tools.yaml`
- `backend/app/modules/workspaces/design_generic_cfd.py`, `backend/app/modules/agents/hermes/generic_cfd_tool.py`
- `backend/app/modules/process_stack/`, `frontend/src/pages/CfdGenericFlowPanel.tsx`
- `backend/tests/`, `frontend/tests/`, `e2e/`

## Design constraints

- Reuse the generic CFD lifecycle, limits, cancellation and ownership checks. Keep source runs immutable. Bind derived runs to workspace, component, geometry, mesh and field hashes, solver version, source times, settings and algorithm version. Reject mixed meshes, stale or missing inputs, invalid dimensions, nonfinite values, negative G and non-increasing times. Preserve real zeroes. Report partial tracks separately.
- Expose every supported control in Physics and chat with identical ranges, units, source (default, local model, chat or user), undo for assistant edits and explicit run control. Keep upstream flow controls editable at their owner. Track integration and interval accounting are deterministic backend operations with the controls above.
- Proposed editable fvDOM controls include nPhi, nTheta, tolerance, maxIter, solverFreq, absorption coefficient (1/m), incident patch, direction and incident flux (W/m²), angular discretisation scheme and intensity linear solver, smoother where applicable, absolute and relative tolerances and iteration cap. Show generated dictionaries and fixed model choices. Defer scattering, emission, reflection and additional bands because the benchmark isolates pure attenuation. Prohibit arbitrary dictionaries and executable input.
- Before ready, verify the installed v2412 driver, boundary conditions, native dictionary keys, ranges, defaults and fixed values against a runnable case. Record exact mappings and reasons for any further deferred controls. Verify public references and Process input compatibility and complete adversarial review. This draft authorizes no implementation.
- Results retain exact inputs and sources, tool versions, logs, errors, checks and rerun links. Show Spec 470 omissions beside values. Separate mesh, flow convergence, optical convergence and benchmark verdicts. For unfamiliar setups follow Spec 477 paired runs with declared matching criteria, no post-result tuning and both run IDs. Keep mismatches visible and block reuse.

## Acceptance criteria

1. On a public straight channel with uniform axial speed 0.1 m/s, a tracer 0.1 m from the outlet exits in 1 s by distance/speed. Require residence time within 1% and lateral deviation below 1 mm. Verify an additional checked domain with an internal obstacle has no through-solid segments.
2. On a smooth slab compare normal collimated illumination at 100 W/m² against Beer–Lambert G(x) = 100 exp(−kx) with k = 0, 5 and 10 m⁻¹ over 0.1 m. Compare at cell centres along the beam, requiring maximum absolute error ≤ 2 W/m². Show expected, observed and discrepancy. Candidate reference is IUPAC Gold Book B00626, converting decadic to natural attenuation.
3. For an axial tracer crossing that slab at speed u, independently compare exposure with 100(1−exp(−kL))/(ku), or 100L/u at zero absorption, within 3%. Halve the step and refine mesh and angular resolution separately. Report each change and require exposure variation ≤ 2% for each refinement. These proposed bands apply only to the declared cases.
4. A threshold-only rerun preserves tracks and G and changes only derived threshold metrics and provenance. Results distinguish equal doses with different dark spells. Process reproduces the selected interval sequence and refuses stale, failed, incomplete or out-of-range data.

## Required tests

- Offline analytic fields, fake runner and irregular dwell times. Two seconds at zero then one second at 60 W/m² give 60 J/m², mean 20 W/m² and two dark seconds at threshold 60. Cover repeated crossings, grazing faces, disconnected cells, stalled particles, invalid inputs, cancellation, hash tampering, foreign runs and failed validation.
- Exercise UI and chat parity, undo, source retention, stage invalidation and Process round trip. Run the public cases with real pinned tools under an isolated data root. Walk from a clean browser at `/` through visible controls, inspect tracks and histories, change and rerun, bind in Process and demonstrate blocked reuse after a geometry edit.

## Definition of done

All stages meet the criteria with real solver logs, independent comparisons, browser evidence and review under AGENTS.md. CI passes on the implementation head and the registry reflects the outcome.
