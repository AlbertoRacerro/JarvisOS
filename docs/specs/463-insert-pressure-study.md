# 463 — INSERT-PRESSURE-STUDY-1

Status: cancelled — superseded by Spec 477 after the maintainer required generic CFD validation across geometry families.
Depends on: none

## Goal

Design → CFD runs a coarse, single-phase pressure-drop study on a straight tube with a continuous or segmented
twisted-tape insert authored in CAD. The run uses the actual bore-minus-insert fluid volume, records the geometry and
settings used, and reports pressure drop per metre beside the smooth-tube result. This is the first CFD calculation on
insert geometry; later slices add oxygen transport, cell trajectories, bubble population balance and the dynamic Process
link required for alpha.

## Why

The current pipe study meshes a smooth bore with `blockMesh`. Applying it to an inserted tube would silently answer a
different geometry. Spec 460 makes that fail safely; Spec 462 supplies a parametric insert. This slice creates the
bounded OpenFOAM study needed before any derived insert result can inform a process decision. It does not claim that
pressure drop alone completes the directed comparison.

## Removes or replaces

For inserted tubes, replace the smooth-bore-only case generation and pressure measurement with an explicit insert
domain and checked mesh path. Preserve the existing smooth-tube path and its historical run contracts. No general
arbitrary-geometry CFD framework is added: the supported insert kind is explicit and other bodies still fail admission.

## What you will see

- In Design → CAD, scegli un tubo liscio o un tubo con nastro continuo o segmentato e salvi la geometria.
- In Design → CFD, imposti i parametri dello studio, avvii il run e vedi la mesh e il calcolo riferiti alla geometria salvata, con errori e registro del solutore.
- In Design → CFD → Results, confronti la perdita di pressione per metro dei tre tubi; ogni numero indica il run, la geometria e le impostazioni da cui viene.

## Code facts checked at `873ee8af`

- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` accepts exactly one smooth `tube_run` and
  refuses every other part kind; `FluidDomain` contains only the circular bore dimensions and three patches.
- `backend/app/modules/bluecad/cfd_pipe/contract.py::PipeStudyContract` describes a smooth tube and validates the
  developed-flow pressure stations at fixed length fractions; those assumptions cannot simply be reused for a tape.
- `backend/app/modules/bluecad/cfd_pipe/mesh_execution.py::prepare_checked_mesh` generates a `blockMesh` case and
  requires `checkMesh` cell count to equal the analytical block plan.
- `backend/app/modules/bluecad/cfd_pipe/mesh_check.py::evaluate_mesh` enforces the present mesh quality limits,
  including that block-plan cell-count equality; snappyHexMesh changes the count.
- `backend/app/modules/bluecad/cfd_pipe/case_execution.py::execute_pipe_case` runs checked meshing before the pinned
  `simpleFoam` solver and grants no publication authority.
- `backend/app/modules/bluecad/cfd_pipe/study_from_runs.py::_load` reads immutable run contracts and measured pressure
  gradients; publication additionally requires a mesh study.
- `backend/app/modules/bluecad/cfd_pipe/run_quality.py::run_quality` derives a run verdict from mesh, convergence and
  measurement evidence, with mesh independence not evaluated for an individual run.
- `backend/app/modules/bluecad/registry.py::resolve_tool` and `::run_tool` resolve pinned external tools from
  registry data; `cfd_pipe/mesh_execution.py` resolves `openfoam_blockmesh` and `openfoam_checkmesh` and
  `cfd_pipe/solver_execution.py` the solver and parallel tools by id. No `snappyHexMesh` or `surfaceFeatureExtract`
  id exists yet.

## Scope

Two slices, each its own PR; the spec is done when both are merged.

**Slice A — backend, mesh and validation (real-run evidence).**

- A versioned insert fluid-domain contract derived from the exact canonical CAD geometry: the fluid is the bore minus
  every tape piece, exported from the CAD solid the user sees as one closed surface with named regions (bore wall,
  tape wall, periodic ends) and a recorded digest. `derive_fluid_domain` stays an explicit allowlist (`tube_run`,
  the 462 inserted tube); any other or invalid body refuses admission, no body is skipped. The mesh path itself takes
  a generic "watertight fluid solid + named regions" input, so it is not a tape-specific mesher.
- Domain: a full 360° periodic segment (`cyclic` ends) of one 180° twist length H for the continuous tape and one
  segment-plus-gap module for the segmented tape, driven at the declared volumetric flow rate by the stock
  `meanVelocityForce` option in `simpleFoam`. This matches the fully developed basis of the reference and keeps the
  coarse budget. No inlet/outlet insert domain in this spec. The quarter-domain smooth path is unchanged and is the
  smooth reference; the report says the smooth and insert domains differ.
- Mesh: pinned `blockMesh` background → `surfaceFeatureExtract` → `snappyHexMesh` with feature-edge snapping and
  wall layers → `checkMesh`, through the existing tool registry, runner, logs, cancellation and immutable run
  evidence. Tape-to-bore contact is zero clearance (462); the clipped tape leaves right-angle corners, not tangent
  lines. Require a declared minimum number of cells across the tape thickness. A separate mesh-quality record for
  snapped meshes keeps the non-orthogonality, skewness and aspect-ratio limits, records actual cells and patches, and
  drops the block-plan cell-count equality only for that record; smooth runs keep it. Cell and time budgets are
  enforced before and after meshing (`MeshPolicy.max_cells` stays the ceiling).
- Measurement: pressure gradient from the `meanVelocityForce` driving gradient, cross-checked by area-averaged
  pressure (`surfaceFieldValue`) on planes a whole number of periods apart. A post-run `yPlus` check must fall inside
  the chosen wall-treatment window; the analytical y+ estimate does not apply to snapped layers. Refuse an
  unconverged or invalid result.
- Three-mesh check: the background cell size is scaled by a constant ratio with the same refinement levels and the
  same layer specification relative to cell size, so the refinement is systematic. If the discretisation uncertainty
  cannot be computed or exceeds the cap below, the result is marked unusable.
- Validation against the predeclared reference below. A failed comparison is recorded and shown as "not validated";
  it is never hidden or retuned. Segmented runs carry an exploratory label in `run_quality` and the report.

**Slice B — comparison in Design → CFD (browser walk).**

- The three geometries are three Design components, each with its own saved CAD and study. A read-only comparison,
  keyed by run IDs across components, shows pressure drop per metre, validation state and the settings difference.
  The headline ratio to the smooth tube is shown only when flow rate, fluid and solver controls are identical;
  otherwise the settings difference is shown instead of a ratio.
- Inlet flow, fluid, turbulence/wall treatment, mesh and solver controls stay editable through the study form; every
  run stores exact settings and their source, tool versions (including `snappyHexMesh` and `surfaceFeatureExtract`),
  geometry digest, mesh checks, residuals, y+, errors and logs.

Out of scope (binding non-goals):

- Oxygen scalar transport, light-history particles, shear-damage qualification, gas bubbles or dynamic Process input.
  They remain required in later alpha slices and may not be inferred from pressure drop.
- Arbitrary CAD bodies in admission, bends, manifolds, inlet/outlet developing-flow insert domains, multiphase or
  rotating-zone CFD. `cfMesh` and `gmsh` are not adopted: `snappyHexMesh` is already installed and sufficient.
- Automatic promotion of a coarse result to a validated model or a neural surrogate.

## Design constraints

- A run never starts on a domain that differs from the currently attached saved CAD geometry. The run's immutable
  contract remains the account of what was actually queued if CAD changes later.
- `snappyHexMesh` and the solver remain separately installed programs. Do not copy or bundle OpenFOAM code; the
  OpenFOAM `snappyHexMesh` and cyclic `meanVelocityForce` tutorials are the templates.
- Mesh or solver failure is a failed run with the actual log, never a smooth-tube fallback or a pressure value.
- Existing smooth-pipe studies, reduced-model publication and historical reads retain their meaning.

## Acceptance criteria

1. (A) The inserted geometry produces a closed fluid surface whose digest matches the saved CAD solid; the snapped
   mesh has the named patches, no cells inside the tape, the declared cells across the tape, and passes a real
   `checkMesh`. A deliberately invalid, open or stale surface is refused before solver execution.
2. (A) Continuous and segmented periodic runs complete under pinned OpenFOAM v2412 at the predeclared points within
   the coarse budget; changing pitch, thickness, segment or gap changes the digest and needs a newly saved study.
3. (A) Smooth and continuous results are compared with the predeclared references and band; the report gives both
   signed deviations, the source, `U_mesh` and y+. A failed comparison stays failed. Segmented runs are exploratory.
4. (A) Fake-tool tests prove the exact command sequence, that snapped-mesh records alone drop the cell-count
   equality, and that tool versions include the new tools.
5. (B) From a clean browser profile at `/`, visible controls reach the three Italian outcomes above and show a
   result for each geometry with its run, geometry and settings, without hidden input files or a smooth fallback.

## Required tests and evidence

- Offline contract/domain/admission tests for smooth, continuous, segmented, stale, open and invalid geometry;
  fake-tool tests for the OpenFOAM command sequence, named regions, cyclic ends, mesh refusal and immutable
  provenance.
- Real installed OpenFOAM runs on an isolated data-root copy: three meshes per point for the continuous tape, the
  segmented tape at the finest accepted mesh, and the smooth reference. Record wall time and peak memory; a coarse run
  must fit the directed minutes-to-hour budget or the study is not accepted as coarse.
- Slice B: frontend build and a browser walk with screenshots and per-run evidence. Exact-head CI and severe diff
  review for both slices.

## Reference and predeclared validation

Fixed before any Jarvis insert result exists; changing a point or band after seeing results voids the comparison.

- **Continuous tape reference.** Manglik & Bergles, J. Heat Transfer 115 (1993) 890–896, isothermal turbulent
  correlation for a tight-fitting full-length tape, Fanning form
  `f = 0.0791 Re^-0.25 · (π/(π−4δ/d))^1.75 · ((π+2−2δ/d)/(π−4δ/d))^1.25 · (1 + 2.752/y^1.29)`, with `Re = ρUd/μ` on
  the empty-tube diameter `d` and mean velocity, `δ` tape thickness and `y = H/d` (H = 180° twist length). Checked
  against two independent secondary sources (an open-source chemical-engineering library implementation and a
  published CFD validation that quotes the Darcy form `0.3164·…`, "relevant for Re > 10 000", expected error ±10 %).
  Data in the turbulent paper reach Re ≈ 30 000; flow below about 10 000 is transitional for these tapes.
- **Velocity basis.** `U = Q/(πd²/4)`, the empty-tube mean velocity, the same basis as
  `contract.py::PipeStudyContract.mean_velocity_m_s`. Derivation (inferred from the formula, not quoted from the
  paper): the blockage factor carries exponent 1.75 = 2 − 0.25 and the `(π+2−2δ/d)/(π−4δ/d)` factor equals
  `d/d_h`, which is exactly the Blasius law on the blocked-area velocity and hydraulic diameter re-expressed on the
  empty-tube velocity and `d`. The study input is the volumetric flow rate Q; the reference is computed from Q.
- **Range.** The original paper's tested `y` and `δ/d` were not obtained. Slice A starts by reading them from the
  paper; if a point below lies outside, no insert run is made until the coordinator re-declares the point in this
  spec.
- **Smooth reference.** The existing `probe_results.py` Blasius and smooth-Colebrook references, unchanged.
- **Points.** Water at 20 °C (ρ 998.2 kg/m³, μ 1.002 mPa·s), `d` 50 mm, tape `δ/d` 0.04, `y` 4.0, Re 15 000 and
  30 000 (U ≈ 0.30 and 0.60 m/s). The correlation gives 80.2 and 269.9 Pa/m for the tape and the smooth Blasius value
  25.9 and 87.1 Pa/m (ratio 3.10); the run report recomputes these from the code, and a unit test pins the code's
  reference function to these four values.
- **Pass band.** A point passes when `|CFD − reference| / reference ≤ 10 % + U_mesh`, where `U_mesh` is the
  fine-mesh discretisation uncertainty from the three-mesh check, and `U_mesh` itself is at most 5 %. A larger
  deviation or a larger `U_mesh` is reported as a failed comparison, not retuned. The band is the correlation's stated
  error, not a fit to Jarvis.
- **Tools.** The installed conda-forge OpenFOAM v2412 ships `snappyHexMesh`, `surfaceCheck` and
  `surfaceFeatureExtract` beside `blockMesh`, `checkMesh` and `simpleFoam`; `snappyHexMesh -help` runs under the
  package environment (checked 2026-12-08). They are added to the pinned registry, not called by path.

This former ready contract is historical. The maintainer rejected an insert-specific study path; Spec 477 supersedes it with public validation cases across geometry families. The predeclared twisted-tape reference may be one such case, after its source and range are checked. The earlier adversarial review does not authorize implementation.
