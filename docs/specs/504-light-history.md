# 504 — Light exposure along CFD particle paths

Status: ready
Depends on: 491, 506
Per il maintainer: segui le particelle nel fluido e confronta quanta luce ricevono e quanto tempo passano al buio.

## Goal

From a checked steady flow, follow massless tracers with the installed OpenFOAM tracker, compute the light that reaches every point of them through the fluid and show each tracer's light history over time.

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

- The function object `streamLine` (`libfieldFunctionObjects.so`), run by `postProcess -latestTime -fields '(U)'` on the reconstructed case, follows the tetrahedral decomposition of the real mesh, crosses faces exactly, stops at walls and outlets, and samples every listed field along the path.
- It writes no time. Time follows from its own samples: over the segment between two samples, `dt = ds (1/u0 + 1/u1) / 2` with `u` the speed at its two ends.
- `setFormat vtk` keeps the points of each track together; `csv` joins all tracks without an identifier. A seed outside the mesh is dropped with a warning, and `nSubCycle 1` stops after the first cell.
- On the three Re 100 pipe meshes of Spec 506 (105 344, 222 152 and 545 521 cells), travel time over two diameters against Hagen–Poiseuille:

  | r/R | coarse | medium | fine |
  | --- | --- | --- | --- |
  | 0 | +7.2% | +4.5% | +1.7% |
  | 0.5 | +6.5% | +4.9% | +2.2% |
  | 0.9 | +5.1% | +6.2% | +6.2% |

  These use `interpolationScheme cellPoint`. Between 2 and 20 steps per cell the values change by less than 0.3 points, so the error is the flow field's, not the tracker's. With `cell` the error jumps with the cell layer (up to 21% at r/R 0.9).

- Light on the 105 344-cell pipe, lit from the side with 100 W/m² and `k` = 100 1/m, against the exact chord length:

  | Route | Time | Error of G at the cell centres |
  | --- | --- | --- |
  | `streamLine` backwards along the beam, every cell | 3.3 s | 0.11 W/m² rms, 0.29 maximum |
  | fvDOM (`buoyantSimpleFoam`, 24 rays, one iteration) | 301 s | 4.7 W/m² rms, 7.5 maximum |

  fvDOM would need 216 rays for a 1% beam (preflight of 2026-12-22), has no shadows, and needs a second thermal case kept near 10 K. It is not used here; it becomes the candidate again only with scattering.
- The `vtk` connectivity block declares four times its real length; read it by the number of points.

## Capability map entries touched

- `backend/app/modules/bluecad` and `backend/app/modules/workspaces` — wired through generic CFD setup, run and Results controls.
- `backend/app/modules/agents` — wired through existing generic CFD read and act tools.

## Scope

In scope, delivered in order with separate evidence for each step

1. **Tracks.** When a flow run finishes, after reconstruction for parallel runs, record in the run the SHA-256 digest of the final full-domain `U` file with its time and mesh identity. A track run copies that `U` and the checked mesh into its own case, verifies the exact bytes against the record and runs native `streamLine` through `postProcess`. Refuse a missing, modified, processor-only or legacy field and offer a flow rerun; never create trust by hashing a legacy file on first use. Source: a finished, converged single-phase Spec 491 run. The user gives seed points inside the fluid (m). Refuse two equal seeds, match each track to its seed by its first point, and list seeds the tool dropped. Store per track the seed, positions, speeds, times as above and how it ended:
   - outlet: the last point lies on an outlet face (within 1e-6 m). Only these tracks are complete;
   - wall or other patch (for example the inlet): the last point lies on such a face;
   - step limit: the number of samples equals `lifeTime`;
   - stagnation: the speed fell below the floor, 1e-4 of the mean inlet speed, away from any boundary; it takes precedence over the step limit.

   The time formula has no finite value where the speed is zero, as on a no-slip wall, so timing stops at the last sample above the floor. The part beyond it is drawn without a time. Every track that is not complete is marked partial and left out of the distribution. The floor is shown. Residence times and tracks are shown on their own, before any light exists. Iterations of the steady solver are never shown as elapsed time.
2. **Light.** Collimated light in a homogeneous fluid that absorbs and does not scatter: `G = q exp(-k s)`, with `q` the flux normal to the beam just inside the window (W/m²), `k` the absorption coefficient (1/m) and `s` the distance travelled in the fluid. `s` comes from the same native `streamLine`, run backwards in a uniform velocity field along the beam, seeded at the track samples (for the histories) and at the cell centres (for the field shown in Results). A ray that ends on a window patch is lit; one that ends on any other patch is in shadow and has `G = 0`, so an internal body casts its shadow. A sample on the boundary is seeded a little inside, along the inward normal of the face it lies on, by the larger of 1e-7 m and four single-precision steps of its largest coordinate (the `vtk` points are single precision), because the tool drops about half of the seeds placed exactly on a wall (944 of 2 000 returned a ray; all did after the shift); the shift is recorded. A seed that still returns no ray is an error, never a zero. The tool does not name the patch a ray reached: match its end point to the boundary faces, split into the tool's own triangles, within 1e-6 m. No face within that distance (for example a ray cut by the step limit) is an error; on an edge shared with a window the ray is lit. The field in Results needs one ray per cell and beam: above 1 000 000 rays it is refused with the count, and light along the tracks is still computed. The user chooses the window patches and one or more beams (direction of travel, flux); the contributions of several beams add up. A window is a whole patch, and the enclosure wall is one patch, so part of a wall cannot be a window; the wall of an internal body is refused as opaque. Not included, and shown with the result: refraction and reflection at the wall, scattering, light spectrum, diffuse light other than through several beams.
3. **Exposure.** From `G` at the track samples, taken as linear in time over a segment, compute: cumulative radiant exposure (J/m²), time-weighted mean `G`, time below an editable threshold (W/m²), longest contiguous dark spell and number of light/dark transitions. A segment that crosses the threshold is split at the crossing; equality is light. Show per-path plots and the distribution over tracks with equal weight per complete track, with the number of included and excluded tracks and why.

Shown with every result: tracks follow the mean velocity. In a turbulent flow the eddies that move cells between light and dark are missing, so dark spells from mixing are not predicted.

Next steps, named only: (a) turbulent dispersion of the tracers, with the installed Lagrangian solvers; (b) use of a history by Process, which needs a consumer with an input in W/m² on a seconds clock and a light-response model (Process has neither today).

Not in scope: inertial particles, feedback on the flow, transient or multiphase flow, scattering, spectral bands, growth models.

## Files likely touched

- `backend/app/modules/bluecad/cfd_pipe/`
- `backend/app/modules/workspaces/design_generic_cfd.py`, `backend/app/modules/agents/hermes/generic_cfd_tool.py`
- `configs/bluecad_tools.yaml` (`postProcess`), `frontend/src/pages/CfdGenericFlowPanel.tsx`
- `backend/tests/`, `frontend/tests/`, `e2e/`

## Design constraints

- Reuse the generic CFD lifecycle, limits, cancellation and ownership checks. Keep source runs immutable. Bind derived runs to workspace, component, geometry, mesh and field hashes, solver version, source times, settings and algorithm version. Reject mixed meshes, stale or missing inputs, invalid dimensions, nonfinite values, negative G and non-increasing times. Preserve real zeroes. Report partial tracks separately.
- Expose every supported control in Physics and chat with identical ranges, units, source (default, local model, chat or user), undo for assistant edits and explicit run control. Keep upstream flow controls editable at their owner.
- Editable tracker controls, with native names: seed points, `nSubCycle` (2 to 100, default 5), `lifeTime` (maximum steps, 1 000 to 1 000 000, default 100 000), `interpolationScheme` (`cellPoint` default, `cell`), and the darkness threshold (0 to 5 000 W/m²). 1 to 200 seeds. Not editable yet: `trackLength` (it replaces `nSubCycle`), `direction` (only forward has a meaning as a history), `bounds`, other seed sets and other interpolation schemes (not checked).
- Editable light controls: window patches, 1 to 8 beams (direction as a nonzero vector, flux above 0 and up to 5 000 W/m²), absorption coefficient `k` (0 to 10 000 1/m).
- Shown but not editable, for the light rays only: `nSubCycle` 2, `lifeTime` 1 000 000, `interpolationScheme cellPoint`, backward. The field is uniform, so the ray is a straight line whatever they are; higher values only cost memory and disk (545 521 rays at `nSubCycle` 5 wrote 982 MB).
- Results retain exact inputs and sources, tool versions, logs, errors, checks and rerun links. Show Spec 470 omissions beside values. Separate mesh, flow convergence and benchmark verdicts. For unfamiliar setups follow Spec 477 paired runs with declared matching criteria, no post-result tuning and both run IDs. A benchmark mismatch must still allow the requested run to proceed subject to normal safety and integrity checks. Preserve both results, label the requested run unvalidated and display numerical discrepancies.

## Acceptance criteria

1. **Tracks, exact field.** With a uniform 0.1 m/s field written on a checked mesh, a tracer 0.1 m from the outlet leaves after 1 s within 1% and drifts less than 1 mm sideways. This tests the tool chain and the time formula only.
2. **Tracks, real flow** (a reproduction of the preflight above by the product code, not a blind prediction: its values were seen before the band was kept). On the Spec 506 pipe (Re 100, three meshes), seeds at r/R 0 and 0.5 placed at least 6 D from the inlet (Durst et al. 2005, J. Fluids Eng. 127:1154–1160, gives a development length of 5.8 D): travel time over two diameters within 5% of `4R/u(r)`, `u(r) = 2Q/(πR²)(1 − (r/R)²)`, on the finest mesh, with the error falling at every refinement. r/R 0.9 is shown and does not decide. A checked domain with an internal body has no track segment through the body.
3. **Light, exact cases.** On the side-lit Spec 506 pipe at `k` = 0, 100 and 300 1/m, `G` at the cell centres is within 1% of `q` of the exact chord formula. Shadow: a cube of 0.1 m with a cube of 0.02 m at its centre, 5 mm cells without refinement (`surfaceLevel` (0,0)), window on the face x = 0 (the inlet patch), beam along +x, `q` = 100 W/m², `k` = 20 1/m. Cells wholly behind the body (x > 0.06 m, inside its square) have `G = 0`; cells wholly outside its square, and cells in front of the body, follow `q exp(-k x)` within 1% of `q`. Cells behind the body crossed by the edge of its square are left out by that geometric rule alone, never by their error, and are at most 5% of all cells; their number is shown.
4. **Coupled check.** In a cube of `L` = 0.1 m with a uniform velocity `u` = 0.1 m/s along the beam, `q` = 100 W/m² and a seed at `x0` = 0.02 m from the window, exposure is within 1% of `q (exp(-k x0) - exp(-kL))/(ku)` = 26.75 J/m² at `k` = 20 1/m, and of `q (L - x0)/u` = 80 J/m² at `k` = 0. Doubling `nSubCycle` changes it by less than 0.5%.
5. On the tracks of criterion 2 that decide (r/R 0 and 0.5, finest mesh), with `k` = 0, exposure equals `q` times the analytic travel time within the same 5%.
6. A threshold-only rerun preserves tracks and G and changes only derived threshold metrics and provenance. Results distinguish equal doses with different dark spells. A changed geometry, mesh or flow marks tracks, light and exposure stale.

## Required tests

- Offline, on recorded native `vtk` output and synthetic samples with irregular steps. Two seconds at zero, a rise in 1 µs, then one second at 60 W/m² give 60 J/m², mean 20 W/m² and two dark seconds at threshold 60, each within 0.01%. Cover several crossings, a dropped seed, equal seeds, a ray that ends in shadow, a lost ray, a ray cut by the step limit, a track that ends on a wall at zero speed (finite times, partial, light at its last sample), two beams, a stagnant tracer, the step limit, invalid inputs, cancellation, serial and reconstructed parallel U digests, missing legacy digests, post-run tampering, foreign runs and benchmark failure with retained requested results.
- Exercise UI and chat parity, undo, source retention and stage invalidation. Run the public cases with real pinned tools under an isolated data root. Walk from a clean browser at `/` through visible controls, inspect tracks and histories, change and rerun, and see them marked stale after a geometry edit.

## Definition of done

All stages meet the criteria with real solver logs, independent comparisons, browser evidence and review under AGENTS.md. CI passes on the implementation head and the registry reflects the outcome.
