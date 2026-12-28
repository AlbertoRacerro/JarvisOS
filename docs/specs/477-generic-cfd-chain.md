# 477 — Generic CAD-to-CFD chain

Status: planned
Depends on: none

Per il maintainer: il percorso dalla geometria disegnata da te alle simulazioni di flusso controllate, confrontate e usate nel processo.

## Goal

Plan one staged path from user-authored CAD geometry to checked OpenFOAM studies, comparison and Process use. The path covers the nineteen direct alpha capabilities selected for the installed OpenFOAM environment. This is a definition, not an implementation contract: each stage needs its own accepted spec, public validation cases and evidence before code changes.

## Why

The earlier geometry-admission proposal refused unsupported bodies, and Specs 462–463 made a single insert shape a product template and the principal validation target. The maintainer instead directed support for user-authored geometry through a generic chain and public validation per capability. A changed geometry must still make an old study visibly stale. An unvalidated setup must still produce its requested run, with its validation result shown beside it.

## Removes or replaces

- Specs 462 and 463 are cancelled: their geometry and pressure-study paths are specific to one insert. Their published correlation may remain one case among several for flow with internal bodies.
- The unmerged Spec 460 branch must be retired; its unsupported-geometry refusal conflicts with the new direction. Retain the useful stale-geometry observation as part of result coverage, without promoting an old study to the current geometry.
- Reuse the smooth-pipe path and its historical run evidence. Extend its owners rather than creating a second CFD result store or a copy of OpenFOAM.

## What the engineer will see

1. In Design → CAD, draw or attach a shape, including internal bodies; in Design → CFD, choose a mesh path and see whether the saved study still matches that geometry.
2. In Design → CFD, edit the native settings for the chosen mesher, solver and post-processing tools, then run a checked public reference case before a new setup and the requested case in the same night.
3. In Results, inspect the requested run beside its reference match, exact settings and sources, logs, limits and any physics or bodies not covered; pass qualified fields to dynamic Process only with that coverage attached.

The maintainer accepted this chain on 2026-12-09; no further direction question is asked for it or its stages. The later browser walks must cover the visible controls of each delivered stage.

## Readiness amendment for `req-6972f01d` — one freeform Fluid journey

The next UI contract should make Design → Modello 3D → Fluido one usable module for a freeform part, following the smooth-pipe Results experience. From the run shown on the part, the engineer selects **Edit settings**, sees the mesh mapping and mesh, flow, solver, limits and post-process settings that produced it, changes any supported native setting (including a visible, optional suggested residual tolerance), and starts the requested study once. The module saves the edited setup, obtains or reuses a *current checked* mesh as appropriate, then launches flow once; it shows each step and any repairable refusal. A second click, remount or retry must not silently queue a duplicate. While active, show real stage, residual or time progress, elapsed time, an ETA only when measured telemetry supports one (otherwise “estimating”), logs and the applicable stop choices. On completion, choose two freeform runs to compare fields and observables on the part, with stale, coverage and convergence warnings beside the values; edit either run and rerun from there.

Current constraints to resolve in that stage contract:

- `DesignProject.tsx` mounts `CfdMeshPanel` on Mesh, `CfdGenericFlowPanel` on Physics, and pipe `FluidSetup` on Results. `FluidSetup` sends freeform shapes back to those two nodes; `LiveRun` and its residual ETA operate on pipe runs, while generic live residuals and stop controls sit in `CfdGenericFlowPanel`. `DesignPartView` paints one selected generic field; the pipe comparison picker and `CfdResultBlocks` read pipe runs. Freeform comparison therefore needs an explicit common selection and field/observable presentation, not a pipe-run cast.
- Mesh face roles, inside point, native mesh settings, limits and reading bands are saved separately from generic solver settings; 3D post-process settings have their own digest and may be changed without invalidating solved flow. Generic flow can start only from a finished, meshed, non-stale mesh run. Preserve these boundaries, the one-enclosure/optional-one-internal-body admission currently implemented, source attribution (`default`, `user`, `chat`, `local_model`), Undo, exact run settings, versions, checks, coverage, errors and logs. A geometry, mesh or solver setup change must keep old runs inspectable but visibly stale; post-process-only changes must not mislabel the solve stale.
- Preserve existing `/design/project?stage=cfd&component=…&node=mesh|physics|results` links, the old `node=studies` alias, Physics `run=…` links, Back/Forward, tree targets and model attachments. Any unified surface must route these links to the corresponding section and selected run. Keep every supported native setting editable and sourced; name any deferred setting and reason in the later implementation spec.

Before readiness, the stage spec must settle the save/mesh/flow sequence and duplicate-start guard, a defensible generic ETA from available events, and how comparable 3D samples are aligned or refused. Its clean-profile browser proof starts at `/`, reaches a user-authored freeform part through visible controls, edits a native mesh and flow setting and the suggested tolerance, starts one mesh/flow sequence, observes live progress/ETA-or-estimating and Stop, then completes two runs, compares them on the part, changes geometry and sees the older result stale. It also opens each legacy deep link and checks settings sources, evidence and logs. Use an isolated data root and real installed solver for behavior that requires execution; offline fake-tool tests cover sequencing, stale states, deep links and refusal paths. This amendment remains a planned definition and authorizes no product change.

## Code facts checked at `1c6e6f87`

- `backend/app/modules/bluecad/cfd_pipe/domain.py::derive_fluid_domain` derives a fluid domain only from one `tube_run`; `FluidDomain` stores a smooth circular bore and inlet, outlet and wall patches.
- `backend/app/modules/workspaces/design_components.py::_current_fluid_domain` reads the attached candidate and derives that narrow domain. `record_study_template` compares it with a typed `PipeStudyContract`, but `start_component_cfd_run` loads a saved contract without comparing it with the currently attached geometry before queuing.
- `backend/app/modules/bluecad/cfd_pipe/mesh_execution.py::prepare_checked_mesh` resolves pinned `blockMesh` and `checkMesh`, writes a case, checks the mesh and records logs. `backend/app/modules/bluecad/cfd_pipe/case_execution.py::execute_pipe_case` runs the checked mesh before the pinned solver.
- Spec 455 already makes current smooth-pipe study settings editable and records exact run settings. Spec 470 is ready to attach physical coverage to CFD results. Neither establishes arbitrary-body CFD.

## Stage order and visible result

Stages are planning groups; their boundaries may be revised after code and public cases are checked. A stage is not done until its controls are usable in Design and its run evidence is visible in Results.

1. **Geometry and meshing.** Preserve CAD bodies and named fluid/solid regions through export, surface checks and mesh. Offer `surfaceFeatureExtract` with `snappyHexMesh`, `createBaffles`, `extrudeMesh` for 2D and axisymmetric screening, `setFields`, `setExprFields` and `topoSet` for initial fields and zones, `gmshToFoam` as a separately installed alternative, and `mapFields` for coarse-to-fine continuation. Every run pins the geometry and mesh digests. A changed geometry marks prior results stale. The UI offers a repairable mesh failure and exact tool logs, not a smooth-tube fallback.
2. **Flow and transport.** Expose steady `simpleFoam`, transient `pimpleFoam` and LES, MRF/SRF rotation, porous media, non-Newtonian viscosity, settling with `driftFluxFoam`, uncoupled particle tracks, and scalar transport. Each solver's native controls and applicability are visible and editable; unsupported combinations are explained before a run. Show pressure, shear, trajectories and scalar fields with the actual domain and settings.
3. **Multiphase, heat and light.** Expose Euler–Euler bubbles with population balance, free surface with `interFoam` or `interIsoFoam`, conjugate heat transfer with external flow, and `fvDOM` light fields. Light absorption must first be checked against Beer–Lambert attenuation in a smooth domain; a mismatch is reported with numbers. Nothing in this stage can silently stand in for an omitted effect.
4. **Post-processing and Process link.** Expose wall shear stress, y+, forces and VTK export. Carry qualified spatial or trajectory outputs into dynamic Process through a versioned, explicit mapping, with units, validity range, skipped effects, settings source and error/log links. The engineer can change a native setting and rerun from the result.

The nineteen directed capabilities are grouped here, not reduced to one solver or one geometry. The six deferred capabilities and four excluded groups in the directive remain outside this plan.

## Validation and overnight sequence

- Each capability gets at least one predeclared public case with source, input range, expected observable, acceptance band and independent result. Use varied shapes for internal-body flow: a pipe alone cannot validate a bend, a cylinder or an insert. Candidate families include pipe friction, backward-facing step or cylinder flow, a rotating reference, a bubble column, a free-surface benchmark, conjugate heat transfer and Beer–Lambert attenuation. The stage spec chooses and checks exact publications before implementation.
- A new geometry or setup without a validated precedent queues a similar published case first and the requested case next in the same night. The case-selection rule, settings that may be tuned, and acceptance criteria must be declared before either result is seen. Store both run identities and their settings. A failed match does not erase the requested result: Results labels it unvalidated and shows the mismatch.
- Validation is evidence for a specific setup and range, not a universal certificate for all geometry. Mesh quality, conservation, convergence and comparison with published values remain separate checks. Model output may propose settings or cases; deterministic code owns execution and the result-validity verdict.
- The result coverage contract from Spec 470 applies throughout. Any required input that is missing or any unmodelled body or physics is adjacent to affected values. Historical smooth-pipe results retain their original scope.

## Boundaries for stage specs

- The native settings supported by each OpenFOAM program must be enumerated as editable controls. A stage spec lists any setting deferred and why; no AI-selectable setting is hidden from the user. Run evidence records exact settings, source, versions, errors and logs, and supports editing and rerunning.
- OpenFOAM and gmsh remain separately installed programs called through the pinned tool runner. No solver code is copied into the product. Tests run offline with fake tools; scientific acceptance runs use the installed programs and isolated data roots.
- Resource and cancellation limits, mesh validity, stale geometry, run identity and coverage are checked before a field is reused in Process. A failed validation or solver run is shown honestly; no synthetic value replaces it.
- Public specs and fixtures contain generic geometry and published cases only.

## Next planning gate

Stage 1 is Spec 478 (geometry and checked meshing). Each next stage contract is written after inspecting the code it changes. Select and verify its public cases before marking it ready. Subsequent stage specs must name their dependent prior stage and their own browser and real-solver evidence. No implementation is authorized by this planned definition.
