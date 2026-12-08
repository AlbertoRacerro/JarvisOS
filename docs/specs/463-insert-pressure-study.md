# 463 — INSERT-PRESSURE-STUDY-1

Status: planned
Depends on: 460, 462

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

## Code facts checked at `e3aad0a3`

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
- `backend/app/modules/bluecad/registry.py::resolve_tool` and `::run_tool` own pinned external tool resolution and
  execution; the present CFD path registers `blockMesh`, `checkMesh` and `simpleFoam`, but no snappyHexMesh invocation.

## Scope

In scope:

- A versioned insert fluid-domain contract derived from the exact canonical CAD geometry, with named bore wall, tape
  wall, inlet and outlet. The fluid region is the bore excluding every tape piece. An unsupported or invalid solid
  refuses admission; no body is skipped.
- A bounded, pinned OpenFOAM `blockMesh` background mesh → `snappyHexMesh` insert mesh → `checkMesh` → steady
  incompressible solver path. Reuse the existing tool registry, process runner, logs, cancellation and immutable run
  evidence. The surface export must come from the CAD solid that the user sees, with a recorded digest; refuse a
  missing, stale or non-watertight surface.
- A separate mesh-quality record for the snapped mesh. Keep applicable non-orthogonality, skewness and aspect-ratio
  limits; record the actual cell count and surface patches instead of asserting equality to the old block plan. Set a
  bounded cell/time budget in the contract and enforce it before and after meshing.
- Inlet, outlet, fluid, turbulence/wall treatment, mesh and solver controls remain editable through the study form;
  every run stores the exact settings, source, tool versions, geometry digest, mesh checks, residuals, errors and logs.
- A pressure-drop-per-metre result from a defined inlet/outlet measurement region, with the station locations recorded.
  Refuse an unsteady, unconverged or invalid measured result; keep comparison rows tied to run IDs.
- A smooth-tube reference run through the existing path and a continuous-insert reference against a published
  pressure-drop correlation or dataset. Declare the comparison conditions and tolerances before running the validation;
  use the literature only inside its stated geometry and Reynolds range. Segment results are exploratory until their
  own external validation exists.

Out of scope (binding non-goals):

- Oxygen scalar transport, light-history particles, shear-damage qualification, gas bubbles or dynamic Process input.
  They remain required in later alpha slices and may not be inferred from pressure drop.
- Arbitrary CAD bodies, bends, manifolds, multiphase or rotating-zone CFD.
- Automatic promotion of a coarse result to a validated model or a neural surrogate.

## Design constraints

- A run never starts on a domain that differs from the currently attached saved CAD geometry. The run's immutable
  contract remains the account of what was actually queued if CAD changes later.
- The three geometries are separate runs with their own settings and digests. A comparison shows differences in
  settings; it does not imply a controlled geometry comparison when inlet, fluid, regime or solver controls differ.
- `snappyHexMesh` and the solver remain separately installed programs. Do not copy or bundle OpenFOAM code.
- Mesh or solver failure is a failed run with the actual log, never a smooth-tube fallback or a pressure value.
- Existing smooth-pipe studies, reduced-model publication and historical reads retain their meaning.

## Acceptance criteria

1. The inserted geometry produces a fluid domain with the full bore and tape surface boundaries; the resulting mesh
   has the named patches, no tape cells in the fluid and passes a real `checkMesh`. A deliberately invalid or stale
   surface is refused before solver execution.
2. Continuous and segmented inserts run under the selected pinned OpenFOAM version. Changing pitch, thickness,
   segment or gap changes the geometry digest and requires a newly saved study; no old template silently runs.
3. Smooth and continuous reference pressure drops are compared numerically with independent published data or
   correlation at predeclared conditions and tolerance; the report includes both deviations and source. A failed
   comparison stays failed. Segmented runs carry an exploratory label.
4. A three-mesh refinement check demonstrates pressure-drop convergence or clearly marks the result unusable. Runs
   record actual cells, mesh checks, residuals, wall treatment, tool versions and complete native settings.
5. From a clean browser profile at `/`, visible controls reach the three Italian outcomes above and show a result for
   each geometry without hidden input files or a smooth-tube fallback.

## Required tests and evidence

- Offline contract/domain/admission tests for smooth, continuous, segmented, stale and invalid geometry; fake-tool
  tests for exact OpenFOAM command sequence, named surfaces, mesh refusal and immutable provenance.
- One real installed OpenFOAM run per geometry on an isolated data-root copy, including a mesh-refinement study and
  numerical comparison with the published reference. Record wall time and memory use on the target machine; a coarse
  run must fit the directed minutes-to-hour budget or the study is not accepted as coarse.
- Frontend build and a browser walk with screenshots and per-run evidence. Exact-head CI and severe diff review.

## Reference and predeclared validation

Fixed before any Jarvis insert result exists; changing a point or band after seeing results voids the comparison.

- **Continuous tape reference.** Manglik & Bergles, J. Heat Transfer 115 (1993) 890–896, isothermal turbulent
  correlation for a tight-fitting full-length tape, Fanning form
  `f = 0.0791 Re^-0.25 · (π/(π−4δ/d))^1.75 · ((π+2−2δ/d)/(π−4δ/d))^1.25 · (1 + 2.752/y^1.29)`, with `Re = ρUd/μ` on
  the empty-tube diameter `d` and mean velocity, `δ` tape thickness and `y = H/d` (H = 180° twist length). Checked
  against two independent secondary sources (an open-source chemical-engineering library implementation and a
  published CFD validation that quotes the Darcy form `0.3164·…`, "relevant for Re > 10 000", expected error ±10 %).
  Data in the turbulent paper reach Re ≈ 30 000; flow below about 10 000 is transitional for these tapes. The
  original paper's tested `y` and `δ/d` ranges were not obtained: the implementer reads them from the paper and, if
  the points below fall outside, moves `y` or `δ/d` into range before the first insert run and records why.
- **Smooth reference.** The existing `probe_results.py` Blasius and smooth-Colebrook references, unchanged.
- **Points.** Water at 20 °C (ρ 998.2 kg/m³, μ 1.002 mPa·s), `d` 50 mm, tape `δ/d` 0.04, `y` 4.0, Re 15 000 and
  30 000 (U ≈ 0.30 and 0.60 m/s). The correlation gives 80.2 and 269.9 Pa/m for the tape and the smooth Blasius value
  25.9 and 87.1 Pa/m (ratio 3.10); the run report recomputes these from the code, not from this table.
- **Pass band.** A point passes when `|CFD − reference| / reference ≤ 10 % + U_mesh`, where `U_mesh` is the
  fine-mesh discretisation uncertainty from the three-mesh check, and `U_mesh` itself is at most 5 %. A larger
  deviation or a larger `U_mesh` is reported as a failed comparison, not retuned. The band is the correlation's stated
  error, not a fit to Jarvis.
- **Tools.** The installed conda-forge OpenFOAM v2412 ships `snappyHexMesh`, `surfaceCheck` and
  `surfaceFeatureExtract` beside `blockMesh`, `checkMesh` and `simpleFoam`; `snappyHexMesh -help` runs under the
  package environment (checked 2026-12-08). They are added to the pinned registry, not called by path.

Build stays blocked by Specs 460 and 462 and the maintainer's answer to the three lines above.
