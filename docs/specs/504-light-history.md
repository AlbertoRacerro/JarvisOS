# 504 — Light exposure along CFD particle paths

Status: ready
Depends on: 491, 506
Per il maintainer: segui le particelle nel fluido e confronta quanta luce ricevono e quanto tempo passano al buio.

## Goal

From a checked steady flow, follow massless tracers with the installed OpenFOAM tracker, solve a stationary light field on the same fluid mesh and show each tracer's light history over time.

## Why

Two paths can have the same total exposure but different dark intervals. A spatial mean discards this distinction.
Tracks come first, so that their own validation catches transport errors before optics are added.

## Removes or replaces

Nothing. Existing flow runs and array optics keep their scope. Neither supplies time-resolved exposure on a general mesh.

## What you will see

1. In Design → CFD → Physics scegli il flusso, i punti di rilascio, la sorgente luminosa e la soglia di buio.
2. In Results seleziona una particella per vedere il percorso, la luce nel tempo, la dose e gli intervalli al buio.
3. Controlla gli errori e le verifiche, modifica un parametro e rilancia.

## Code facts checked at `f005ccb2`

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::GenericFlowExecution` records `final_time`, `files` (digests of the generated inputs), residual convergence and observables. It records no digest of the final velocity field and no trajectory.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::execute_generic_flow` reconstructs parallel results before parsing observables. The final time alone cannot authenticate velocity data.
- `backend/app/modules/bluecad/cfd_pipe/region_mapping.py::native_candidate_solids` accepts one filled body or two unconnected solids (Spec 506), so a bare pipe can be meshed and run.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_generic_flow_run` starts generic flow work.
- `backend/app/modules/workspaces/design_generic_cfd.py::_with_run_staleness` compares geometry, mesh setup, flow setup and mesh run identity.
- `backend/app/modules/process_stack/dynamic_engine.py::_profile_par` reads UTC-stamped profiles as PAR at 5 minutes or coarser, so Process has no input for a history in W/m² on a seconds clock.
- `backend/app/modules/process_stack/optics_t2.py::ArrayModel` models array optics separately from generic CFD.

## Tool facts, run on the installed v2412 on 2026-12-23

- The function object `streamLine` (`libfieldFunctionObjects.so`), run by `postProcess -latestTime -fields '(U G)'` on the reconstructed case, follows the tetrahedral decomposition of the real mesh, crosses faces exactly, stops at walls and outlets, and samples every listed field along the path.
- It writes no time. Time follows from its own samples: over the segment between two samples, `dt = ds (1/u0 + 1/u1) / 2` with `u` the speed at its two ends.
- `setFormat vtk` keeps the points of each track together; `csv` joins all tracks without an identifier. A seed outside the mesh is dropped with a warning, and `nSubCycle 1` stops after the first cell.
- On the three Re 100 pipe meshes of Spec 506 (105 344, 222 152 and 545 521 cells), travel time over two diameters against Hagen–Poiseuille:

  | r/R | coarse | medium | fine |
  | --- | --- | --- | --- |
  | 0 | +7.2% | +4.5% | +1.7% |
  | 0.5 | +6.5% | +4.9% | +2.2% |
  | 0.9 | +5.1% | +6.2% | +6.2% |

  These use `interpolationScheme cellPoint`. Between 2 and 20 steps per cell the values change by less than 0.3 points, so the error is the flow field's, not the tracker's. With `cell` the error jumps with the cell layer (up to 21% at r/R 0.9).

## Capability map entries touched

- `backend/app/modules/bluecad` and `backend/app/modules/workspaces` — wired through generic CFD setup, run and Results controls.
- `backend/app/modules/agents` — wired through existing generic CFD read and act tools.

## Scope

In scope, delivered in order with separate evidence for each step

1. **Tracks.** When a flow run finishes, after reconstruction for parallel runs, record in the run the SHA-256 digest of the final full-domain `U` file with its time and mesh identity. A track run copies that `U` and the checked mesh into its own case, verifies the exact bytes against the record and runs native `streamLine` through `postProcess`. Refuse a missing, modified, processor-only or legacy field and offer a flow rerun; never create trust by hashing a legacy file on first use. Source: a finished, converged single-phase Spec 491 run. The user gives seed points inside the fluid (m). Refuse two equal seeds, match each track to its seed by its first point, and list seeds the tool dropped. Store per track the seed, positions, speeds, times as above and how it ended: outlet, wall, step limit, or stagnation, decided from the last point and the step count. Residence times and tracks are shown on their own, before any light exists. Iterations of the steady solver are never shown as elapsed time.
2. **Light.** Use pinned OpenFOAM fvDOM for a steady, single grey band, homogeneous absorbing medium with a collimated external beam and black walls. Route: `useExternalBeam` with `solarCalculatorCoeffs` (constant `sunDirection`, `directSolarRad` in W/m², `diffuseSolarRad 0`) and `spectralDistribution (1)`. Run it on a derived frozen-flow thermo case (`buoyantSimpleFoam`, `g = 0`, `U = 0`) built on the same checked mesh. Never use the incompressible Spec 491 case. The entry window is the set of patches with `transmissivity` > 0 in `boundaryRadiationProperties`. Require a 3-D mesh and refuse `empty` patches. Refuse the `qRadExt` boundary route: it misaligns the beam and loses it to side walls. The beam has no shadowing. Every patch with transmissivity > 0 facing the beam receives it, so internal obstacles must have transmissivity 0. Isolate the beam from thermal emission: uniform temperature ≈10 K for fluid and walls, walls with emissivity 1. After the run record max T and 4σT⁴, and refuse the result if 4σT⁴ exceeds 0.1% of the incident flux (the preflight measured about 0.002% at 10 K). Save scalar G (W/m²) per fluid cell and the window definition. fvDOM writes G = q·ω/|dAve| for the beam ray, not q. Block unsupported conditions.
3. **Exposure.** Sample `G` with `U` in the same `streamLine` run, then compute from the samples, with `G` linear in time over a segment: cumulative radiant exposure (J/m²), time-weighted mean `G`, time below an editable threshold (W/m²), longest contiguous dark spell and number of light/dark transitions. A segment that crosses the threshold is split at the crossing; equality is light. Show per-path plots and the distribution over tracks with equal weight per complete track, with the number of included and excluded tracks and why.

Shown with every result: tracks follow the mean velocity. In a turbulent flow the eddies that move cells between light and dark are missing, so dark spells from mixing are not predicted.

Next steps, named only: (a) turbulent dispersion of the tracers, with the installed Lagrangian solvers; (b) use of a history by Process, which needs a consumer with an input in W/m² on a seconds clock and a light-response model (Process has neither today).

Not in scope: inertial particles, feedback on the flow, transient or multiphase flow, scattering, spectral bands, growth models.

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/`
- `backend/app/modules/workspaces/design_generic_cfd.py`, `backend/app/modules/agents/hermes/generic_cfd_tool.py`
- `configs/bluecad_tools.yaml` (`postProcess`, `buoyantSimpleFoam`), `frontend/src/pages/CfdGenericFlowPanel.tsx`
- `backend/tests/`, `frontend/tests/`, `e2e/`

## Design constraints

- Reuse the generic CFD lifecycle, limits, cancellation and ownership checks. Keep source runs immutable. Bind derived runs to workspace, component, geometry, mesh and field hashes, solver version, source times, settings and algorithm version. Reject mixed meshes, stale or missing inputs, invalid dimensions, nonfinite values, negative G and non-increasing times. Preserve real zeroes. Report partial tracks separately.
- Expose every supported control in Physics and chat with identical ranges, units, source (default, local model, chat or user), undo for assistant edits and explicit run control. Keep upstream flow controls editable at their owner.
- Editable tracker controls, with native names: seed points, `nSubCycle` (2 to 100, default 5), `lifeTime` (maximum steps, default 100 000), `interpolationScheme` (`cellPoint` default, `cell`), and the darkness threshold. Not editable yet: `trackLength` (it replaces `nSubCycle`), `direction` (only forward has a meaning as a history), `bounds`, other seed sets and other interpolation schemes (not checked).
- Editable fvDOM controls, with native names: `nPhi`, `nTheta` (rays = 4·nPhi·nTheta), `tolerance` (native default 0, so the loop always runs `maxIter`; show 0, not a convergence value), `maxIter` (default 50), `absorptivity` (1/m), `directSolarRad` (W/m²), `sunDirection`, the window patch set (the `transmissivity` map), the ray convection scheme `div(Ji,Ii_h)` (not an angular scheme; the angular grid is nPhi and nTheta), `Ii` linear solver settings (GAMG smoother, tolerance, relTol, maxIter) and ray under-relaxation. `solverFreq` stays fixed at 1: the frozen flow gives radiation every iteration, so it has no meaning for a stationary field. Cap the ray count to bound run time: 216 rays took 24 s to 347 s on 100 to 200 cells. Show generated dictionaries and fixed model choices (temperature, emissivity, spectral band). Defer scattering, soot, extra emission `E`, reflection and additional bands because the benchmark isolates pure attenuation. Prohibit arbitrary dictionaries and executable input.
- Stage 2 preflight on the installed v2412 runtime was done on 2026-12-22 (slab, k = 0, 5, 10, 100 and 200 cells) and found the route above.
- Results retain exact inputs and sources, tool versions, logs, errors, checks and rerun links. Show Spec 470 omissions beside values. Separate mesh, flow convergence, optical convergence and benchmark verdicts. For unfamiliar setups follow Spec 477 paired runs with declared matching criteria, no post-result tuning and both run IDs. A benchmark mismatch must still allow the requested run to proceed subject to normal safety and integrity checks. Preserve both results, label the requested run unvalidated and display numerical discrepancies.

## Acceptance criteria

1. **Tracks, exact field.** With a uniform 0.1 m/s field written on a checked mesh, a tracer 0.1 m from the outlet leaves after 1 s within 1% and drifts less than 1 mm sideways. This tests the tool chain and the time formula only.
2. **Tracks, real flow.** On the Spec 506 pipe (Re 100, three meshes), seeds at r/R 0 and 0.5 placed at least 6 D from the inlet (Durst et al. 2005, J. Fluids Eng. 127:1154–1160, gives a development length of 5.8 D): travel time over two diameters within 5% of `4R/u(r)`, `u(r) = 2Q/(πR²)(1 − (r/R)²)`, on the finest mesh, with the error falling at every refinement. r/R 0.9 is shown and does not decide. A checked domain with an internal body has no track segment through the body.
3. On a smooth slab compare normal collimated illumination at 100 W/m² against Beer–Lambert G(x) = 100 exp(−kx) with k = 0, 5 and 10 m⁻¹ over 0.1 m. Compare at cell centres along the beam, requiring maximum absolute error ≤ 2 W/m². Use nPhi 6 and nTheta 9 (216 rays) as the minimum angular set: it gave a maximum error of 0.79 W/m² in the preflight, while (3,5) and (2,3) gave 2.8 and 7.3 W/m². The error is a systematic overestimate at the first cell. Show expected, observed, discrepancy and the beam-ray factor ω/|dAve| (G = q·ω/|dAve|) beside them. Candidate reference is IUPAC Gold Book B00626, converting decadic to natural attenuation.
4. **Coupled check.** In that slab, with a uniform velocity u along the beam written on the same mesh, compare exposure with 100(1−exp(−kL))/(ku), or 100L/u at zero absorption, within 3%. Double `nSubCycle` and refine mesh and angular resolution separately. The angular refinement pair is fixed in advance: (6,9) → a finer set, not (2,3) → (3,5). Report each change and require exposure variation ≤ 2% for each refinement. These proposed bands apply only to the declared cases.
5. On the tracks of criterion 2, with a uniform `G`, exposure equals `G` times the analytic travel time within the same 5%.
6. A threshold-only rerun preserves tracks and G and changes only derived threshold metrics and provenance. Results distinguish equal doses with different dark spells. A changed geometry, mesh or flow marks tracks, light and exposure stale.

## Required tests

- Offline, on recorded native `vtk` output and synthetic samples with irregular steps. Two seconds at zero then one second at 60 W/m² give 60 J/m², mean 20 W/m² and two dark seconds at threshold 60. Cover several crossings, a dropped seed, equal seeds, a stagnant tracer, the step limit, invalid inputs, cancellation, serial and reconstructed parallel U digests, missing legacy digests, post-run tampering, foreign runs and benchmark failure with retained requested results.
- Exercise UI and chat parity, undo, source retention and stage invalidation. Run the public cases with real pinned tools under an isolated data root. Walk from a clean browser at `/` through visible controls, inspect tracks and histories, change and rerun, and see them marked stale after a geometry edit.

## Definition of done

All stages meet the criteria with real solver logs, independent comparisons, browser evidence and review under AGENTS.md. CI passes on the implementation head and the registry reflects the outcome.
