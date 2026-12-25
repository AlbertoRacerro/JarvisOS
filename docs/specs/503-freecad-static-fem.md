# 503 — Static Structural FEM Through FreeCAD (`FREECAD-STATIC-FEM-1`)

Status: ready
Depends on: 492, 501
Per il maintainer: Esegue un'analisi strutturale statica di una parte da Design e dalla chat, con FreeCAD installato a parte, impostazioni visibili, modificabili e rilanciabili.

## Goal

After this slice the engineer can run a linear static structural FEM analysis on a part from Design → Motion/Mechanics and
from an ordinary chat turn. FreeCAD (FEM workbench, Gmsh mesher, CalculiX solver) is a separately installed
program that Jarvis drives headless through one small fixed worker exchanging files and JSON; Jarvis does not embed,
link or re-implement FreeCAD. Jarvis adds the interface: a typed settings contract whose controls map one-to-one to
FreeCAD FEM objects and properties (material from the Materials Library, fixed constraints, forces, pressures,
self-weight, mesh size, solver settings); results shown in Jarvis (displacement, von Mises, reactions, equilibrium
check); the exact settings of every run with their source (`default`, `local_model`, `chat`, `user`); the solver log and
typed errors; and change-and-rerun. Geometry parameters come from the Spec 492 named-parameter sheet.

## Why

`L20261220080156-42df` Step 4 builds FEM on FreeCAD's FEM workbench instead of growing the in-house CalculiX deck
writer; `AGENTS.md` (External engineering tools) requires every native setting to be visible and editable by user and AI
alike; `docs/ARCHITECTURE.md` lists solvers and meshers as replaceable external mechanics that own no project state.
Today static FEM (`fem_*`) has no Design screen, no route and no chat tool: it runs only from the BLUECAD repair loop and
the bench, on the bounded `GeometrySpec` vocabulary, with port-label boundary conditions (`module.toml` marks it
"in development"). Hand-modelled FreeCAD parts (the Spec 492 boundary) cannot be analysed at all.

## Removes or replaces

Nothing is deleted here. The direct path (`fem_adapter.py::solve_static_analysis`, `mesh_adapter.py::mesh_analysis_spec`,
`fem_pressure_integration.py` deck writer, `fem_reactions.py`, `fem_adapter_base.py` parsers) is not dead: it has live
callers (`loop.py`, `engineering/bench.py`, `fem_verification_runner.py`) and its cantilever and Lamé battery is frozen
evidence. This spec reuses its result parsers and its cantilever case as an independent second reference. After this
spec merges and the real validation passes, the deck writer and Gmsh `AnalysisSpec` meshing become redundant **for
user-driven analysis only**; whether the repair loop and bench move onto the FreeCAD worker, and what is then deleted, is a
follow-up spec recorded in `docs/FUTURE_IMPROVEMENTS.md` as a PARK item. The checked-in `ccx` and `gmsh` registry entries
stay.

## What you will see

1. In Design → Motion/Mechanics, sotto la verifica rapida, compare la sezione **Analisi statica (FreeCAD)** con lo stato di FreeCAD, il documento scelto, il materiale dalla libreria Materiali e i parametri nominati della parte.
2. Imposti vincoli fissi, forze, pressioni, peso proprio, dimensione della mesh e opzioni del solutore, ognuno con la sua sorgente (predefinito, assistente, utente); lanci l'analisi e vedi spostamento, von Mises, reazioni, controllo di equilibrio, log ed errori.
3. Cambi un'impostazione o un parametro della parte e rilanci; dalla chat chiedi la stessa analisi e vedi le stesse impostazioni con etichetta «chat».

## Code facts checked at `374cc03f`

- `backend/app/modules/bluecad/fem_adapter.py::solve_static_analysis` writes a CalculiX deck from an `AnalysisSpec` and runs the registry-resolved `ccx`; its only callers are `loop.py`, `engineering/bench.py` and `fem_verification_runner.py`.
- `backend/app/modules/bluecad/mesh_adapter.py::mesh_analysis_spec` meshes `AnalysisSpec` geometry with Gmsh through the registry.
- `backend/app/modules/bluecad/models.py::_AnalysisSpecWithoutGeometry` is the v0 analysis contract: static only, `fixed` boundary conditions and `pressure`/`force_total` loads on port labels, no gravity, mm-N-tonne-MPa units.
- `backend/app/modules/bluecad/registry.py::resolve_tool` and `::run_tool` resolve a hash-pinned tool and run it with limits; `configs/bluecad_tools.yaml` has `gmsh` and `calculix` entries and no FreeCAD entry.
- `backend/app/modules/bluecad/freecad_bridge.py::_configured_runtime` is the one hash-pinned FreeCAD Python runtime (`JARVISOS_FREECAD_PYTHON_PATH` and `_SHA256`), Linux or Windows `.exe`; `backend/app/modules/bluecad/freecad_references.py::_run_freecad` already runs a fixed headless script with it on a file, converting paths with `wslpath` for a Windows runtime.
- `backend/app/modules/bluecad/fem_adapter_base.py::_parse_native_frd` and `backend/app/modules/bluecad/fem_reactions.py::_parse_reactions` parse CalculiX `.frd`/`.dat` into displacement, stress and reactions.
- `backend/app/modules/bluecad/fem_verification_battery.py::evaluate_cantilever` is the existing cantilever evidence (10×10 mm section, 200 mm span, 100 N tip force, 200 GPa, 2 % tolerance).
- `backend/app/modules/bluecad/freecad_bridge.py::validate_spreadsheet_edits` and `backend/app/modules/bluecad/freecad_params.py::apply_spreadsheet_params` are the Spec 492 validated, source-labelled named-parameter edits against a live GUI document over the loopback bridge; the bridge has no save/export or FEM method.
- `backend/app/modules/materials/service.py::to_calculix_material` returns an `_AnalysisMaterial`-shaped dict from a Materials Library card.
- `backend/app/modules/bluecad/structural_screening.py::run_workspace_structural_screening` is the Spec 501 engine. Its `fem_x10_check` (`_evaluate_fem_x10_check`) needs a `simulation_runs` row, a `fem_static_v0` evidence record and BLUECAD v0 geometry, supports and loads; it cannot read a FreeCAD run without a rewrite, so that link is out of this slice.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::GENERIC_FLOW_SETTINGS_VERSION` and `backend/app/modules/workspaces/design_generic_cfd.py::GenericCfdSetupSet` are the Spec 491 pattern this spec copies: one typed settings contract with native bounds, per-field source and refused-with-reason deferred settings.
- `frontend/src/pages/DesignMotionPanel.tsx::DesignMotionPanel` renders the Design → Motion/Mechanics stage that already hosts the Spec 501 screening section.

## Capability map entries touched

- `backend/app/modules/bluecad/freecad_fem/` (new, with `module.toml`): `backend-only` after PR 1 (reason: UI and chat tools follow in PR 2), `wired` after PR 2 via the routes below, `DesignMotionPanel.tsx` and the Hermes tool. The external runtime worker is `backend/workers/freecad_fem_worker.py`.
- `GET /workspaces/{workspace_id}/bluecad/freecad-fem/status`, `GET .../settings-contract`, `GET`/`PUT .../setup`, `POST .../setup/inspect`, `POST .../runs`, `GET .../runs`, `GET .../runs/{run_id}`: new, `wired` (called through `frontend/src/api/client.ts` by the new FEM section).
- `backend/app/modules/agents/hermes/freecad_fem_tool.py`: new, `wired` (`jarvis_freecad_fem_read`, `jarvis_freecad_fem_act`), shipped together with the UI section.
- `backend/app/modules/bluecad/fem_adapter.py` and siblings: unchanged, stay `backend-only` with their existing reason.

## Scope

In scope:
1. **Worker and execution.** One fixed script `backend/workers/freecad_fem_worker.py`, started with FreeCAD's headless
   Python runtime already configured for Spec 327/492 (`_configured_runtime`, same hash pin; no second FreeCAD
   configuration), no GUI and no network. **This slice supports a Linux runtime only**: a Windows `.exe` runtime is
   refused with a typed `FREECAD_FEM_RUNTIME_UNSUPPORTED` error, because its bundled solver and mesher cannot be
   hash-pinned or held to `RunLimits` from WSL (PARK item). It reads one
   `job.json` and writes `result.json`, solver files and a log into a per-run directory under the data root; it imports
   nothing from the app and executes nothing taken from the job (no free-form Python or CalculiX cards). Jarvis resolves
   `ccx` and `gmsh` through the existing hash-pinned registry entries and passes their paths in the job; the worker sets
   FreeCAD's solver and mesher preferences to exactly those binaries, and every run records their paths, versions and
   SHA-256. The worker process, and the solver and mesher it starts, run in one Linux process session under `RunLimits`
   (timeout, memory), killed as a group on timeout.
2. **Operations** (each one worker call, each returns typed JSON): `probe` (versions, available mesher and solver,
   property-contract drift check below); `inspect` (list solids and faces of the chosen document: face index, surface
   type, area, centroid, normal when planar; and the Spec 492 aliases); `run`.
3. **Input model.** The part is an `.FCStd` file the user already registered (Spec 327 references); the worker always works on a copy in the run directory and never writes the source. Spec 492 named
   parameters enter the job as `parameter_overrides` (`{alias, expression, source}`), validated with
   `validate_spreadsheet_edits`, applied to the copy and followed by `doc.recompute()`; a failed recompute fails the run
   with its typed code; a new
   value whose unit dimension differs from the one it replaces is refused (`FREECAD_ALIAS_UNIT_MISMATCH`; a plain number is
   accepted). The live GUI document is not touched. A solid inside
   an `App::Part` or behind an `App::Link` is inspected and analysed where FreeCAD places it: the analysis refers to a
   global copy of it (`JarvisFemSolid`), so the run's analysis container does not follow later edits of the original in
   those two cases. Folders, link-array elements and a FEM mesh already in the file are not candidate solids.
4. **Settings contract** (`freecad_fem/settings.py`, versioned like Spec 491): one typed object for UI, chat and worker;
   each field has native bounds, a unit, its FreeCAD target (object type and property), a default and a per-field source
   in `default | local_model | chat | user`. A value outside bounds or a deferred setting is refused with a reason for
   user and AI alike. Editable now:
   - **Material** (`Fem::MaterialCommon` on the solid): chosen by Materials Library id; Young's modulus, Poisson ratio
     and density are read from the card (a missing one returns "manca il dato" and blocks the run). Yield strength is
     used only for the utilisation shown in Jarvis; when missing, utilisation shows "manca il dato" and the run is not
     blocked (`to_calculix_material` raises on missing yield, so it is not called as is).
   - **Fixed** (`Fem::ConstraintFixed`): list of face references.
   - **Force** (`Fem::ConstraintForce`): face references, magnitude (N), direction vector, reversed flag.
   - **Pressure** (`Fem::ConstraintPressure`): face references, magnitude (MPa), reversed flag.
   - **Self-weight** (`Fem::ConstraintSelfWeight`): gravity vector in m/s², any direction, magnitude 0 to 100 (default
     9.81 along −Z; off by default).
   - **Mesh** (`Fem::FemMeshGmsh`): maximum and minimum characteristic length (mm), element order 1 or 2 (default 2),
     2D/3D algorithm from FreeCAD's enumerations.
   - **Solver** (`Fem::SolverCcxTools`): matrix solver type (from FreeCAD's enumeration), number of CPUs (bounded by the
     host ceiling used in Spec 491), timeout; analysis type is fixed `static`.
5. **Not yet editable, each with its reason** (refused for user and AI, listed by the contract endpoint and shown in the UI):
   - geometric and material nonlinearity, iterations and time-step controls: need convergence handling and a second validation case;
   - prescribed displacement, symmetry/roller and transform constraints: needed for the thick-cylinder case, which therefore stays out of this slice's validation;
   - contact, tie, spring, centrifugal, temperature and heat-flux constraints, thermo-mechanical and modal solvers: outside the static single-part scope;
   - beam, shell and fluid-section element geometries: solid parts only;
   - arbitrary extra CalculiX keyword cards and Gmsh script text: free text would reopen arbitrary execution;
   - Netgen mesher, per-face refinement and other Gmsh options (optimisation passes, recombination, curvature sizing): no verified effect on the validation cases yet;
   - multiple materials per part and assemblies: one solid, one material;
   - matrix solvers `pastix` and `pardiso`: the verified CalculiX 2.21 build is not linked with either;
   - Gmsh `HighOrderOptimize` (`Optimization` for second-order meshes), `Mesh.Optimize` (on), `Mesh.OptimizeNetgen` (off)
     and thread count (follows `solver_cpus`): fixed, and listed in every run record also when the run fails. Gmsh works
     in the run directory and its output is part of the run log; a Gmsh error fails the run (`FREECAD_FEM_MESH_FAILED`);
   - equation-solver threads, fixed at 1: with 8 SPOOLES threads the distribution's CalculiX 2.21 returned wrong displacements with exit code 0 in 2 of 12 identical runs (one of them 25 % off, one 0.1 %), with one thread in none of 24. `solver_cpus` drives meshing, matrix assembly and stresses only.
6. **Results** (`results.py`): parse the solver's `.frd`/`.dat` with the existing parsers; return maximum displacement and its
   location, maximum von Mises and its location, reaction force and moment per fixed constraint, applied-versus-reaction
   equilibrium residual (relative to the sum of the magnitudes of the individual applied loads, so that opposed loads
   which cancel do not refuse a correct run; forces only, moments are reported and not checked; run flagged `warning`
   above 0.1 % and refused above 10 %, `FREECAD_FEM_RESULT_UNBALANCED`).
   CalculiX's `RF` is the internal nodal force, so the reaction (force and moment) is `RF` minus the external load on the
   same node, rebuilt from the mesh and load cards of the written deck (`*CLOAD`, self-weight and pressure lumped with the
   solver's own quadrature), never from the applied total. A node held by two fixed constraints is counted once, in the
   first. A deck holding anything the rebuild does not know gives no reactions and equilibrium `not_evaluated` with the
   reason, mesh counts and minimum element quality, element
   type, solver version and the full log. Nothing is a "pass" when the equilibrium check or mesh-quality check is `not_evaluated`.
7. **Run record.** The run directory keeps the analysed `.FCStd` copy with its FreeCAD Analysis container (material,
   constraints, mesh, solver object and result), so the engineer can open the same analysis in FreeCAD and inspect or
   change it there; the UI offers it for download. Reading edits made in the FreeCAD GUI back into the Jarvis setup is a
   follow-up (PARK item). Each run stores the full settings with sources, the part file hash, the parameter overrides with
   sources, tool versions and binary hashes, results, log and typed errors, as JSON beside the
   artifacts under the data root, with no SQLite migration. A saved setup that cannot be read is reported (`FREECAD_FEM_SETUP_CORRUPT`), never
   replaced by defaults. The record is written as `running` before the worker starts; a
   run the backend no longer owns reads as `interrupted`, and a read or write error ends as `failed`.
8. **Spec 501.** The 501 screening section stays where it is, above the new section; this slice does not link the two.
   Letting `fem_x10_check` read a FreeCAD run is a PARK item in `docs/FUTURE_IMPROVEMENTS.md` (it needs the 501 geometry,
   support and load matching rewritten, not a run lookup).
9. **Frontend.** A "Analisi statica (FreeCAD)" section in `DesignMotionPanel.tsx` (separate component file): status, part
   and parameter selection (492 aliases), face table from `inspect`, controls for every editable field with source
   badges, run, results cards, log and error panel, and run history showing each run's settings for change-and-rerun; `frontend/tests/freecad_static_fem.test.mjs` registered in `package.json`; walk
   `e2e/freecad_static_fem_walk.mjs`.
10. **Hermes tools.** `jarvis_freecad_fem_read` (`status`, `settings_contract`, `setup`, `list_runs`, `get_run`) and
    `jarvis_freecad_fem_act` (`set_setup`, `run`). The chat proposes settings with `source="chat"` fixed server-side,
    through the same validation as the UI; `set_setup` returns a one-click Undo (Spec 500 pattern), `run` is a
    `confirm`-tier action. Wiring as in 492/501: `thread_service.py`, `broker_mcp.py`, `supervisor.py`,
    `worker_shim.py`, `tool_disclosure.py` (`cad_fem`), `provenance.py`.

Out of scope (binding non-goals):
- Modal, thermal, buckling, nonlinear and transient analysis; assemblies and contact.
- The Qt desktop host / embedding FreeCAD in a Jarvis window (later item); driving the live GUI document for FEM; any change to the Spec 492 bridge allowlist.
- Re-implementing FreeCAD's meshing, deck writing or solver, or vendoring FreeCAD code or GPL/LGPL libraries into the repository.
- Moving the repair loop or bench onto the worker; deleting the direct CalculiX path.
- Mesh convergence automation, optimisation, fatigue from FEM results, and any project-specific geometry or default.

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing.

- `backend/app/modules/bluecad/freecad_fem/` (new: `module.toml`, `settings.py`, `execution.py`, `results.py`, `service.py`); `backend/workers/freecad_fem_worker.py` (external runtime worker)
- `backend/app/modules/bluecad/freecad_bridge.py` (shared runtime helper reused, not duplicated)
- `backend/app/modules/bluecad/routes.py`
- `backend/app/modules/agents/hermes/freecad_fem_tool.py` (new) and the five Hermes wiring files named in 492/501, `backend/app/modules/ai/thread_service.py`
- `frontend/src/pages/DesignMotionPanel.tsx`, `frontend/src/components/design/FreecadStaticFemPanel.tsx` (new), `frontend/src/api/`
- `backend/tests/test_freecad_static_fem_503.py`, `backend/tests/test_freecad_static_fem_real_503.py` (new)
- `frontend/tests/freecad_static_fem.test.mjs`, `e2e/freecad_static_fem_walk.mjs`, `docs/FUTURE_IMPROVEMENTS.md`, `docs/MODULES.md` (generated)

## Design constraints

- Fixed worker script, closed operation set, JSON in and out; the job carries data only. No arbitrary code, no network, no secrets, no host paths in responses.
- FreeCAD never owns state: the run record in Jarvis is the truth; a worker result is a proposal until the deterministic checks (equilibrium, mesh quality, bounds) pass.
- **Settings-contract drift check.** The declared FreeCAD object types and property names are pinned to the installed FreeCAD version. `probe` lists the property names of each object type the contract uses; a test fails when a declared property is missing, and the UI shows `probe` mismatches as a blocking typed error instead of running with silently ignored settings.
- Units are explicit at the boundary (Materials Library SI; FreeCAD quantities in mm, N, MPa, tonne/mm³); a conversion test covers each.
- Every editable setting reachable by the AI is visible and editable in the UI (AGENTS.md); the contract endpoint is the single list both read.
- Risk **High** (external program execution, binary hash pinning, run limits). Needs a second full-diff review and the real run on installed FreeCAD below.

## Validation case (public, predeclared before the first real run)

Case A, **end-loaded rectangular cantilever**, the dimensions and material of the existing battery
(`evaluate_cantilever`): 10 × 10 mm section, 200 mm span, 200 GPa, ν 0.3, tip force 100 N, one face fixed, force on the
opposite face. Closed form: Euler–Bernoulli tip deflection δ = F L³ / (3 E I) = 1.600 mm and σ = M c / I (Roark's
*Formulas for Stress and Strain*, 8th ed., Table 8.1 case 1a; Timoshenko & Goodier, *Theory of Elasticity*), with the
Timoshenko shear term (κ = 5/6) giving +0.2 % (1.603 mm); mid-span outer-fibre stress 60.0 MPa. Mesh ladder: maximum
characteristic length h = 5 mm, 2.5 mm, 1.25 mm. Bands, fixed now and not widened after the run:

| Quantity (second-order tetrahedra, mesh ladder h, h/2, h/4) | Band |
| --- | --- |
| Tip displacement, finest mesh vs Timoshenko value | within ±2 % |
| Change in tip displacement between the two finest meshes | below 1 %, monotonic |
| Axial bending stress at mid-span, outer fibre (St-Venant region, away from the clamp) vs M c / I | within ±5 % |
| Sum of reactions vs applied force | within 0.1 % |
| Same case through the existing direct `solve_static_analysis` path | the two tip displacements agree within 2 % |

Case B, **circular tube cantilever under self-weight** (exercises the self-weight constraint and a curved surface):
outer diameter 60 mm, wall 3 mm, span 1000 mm, E 200 GPa, ν 0.3, density 7850 kg/m³, gravity 9.81 m/s² normal to the
axis, one end face fixed. Line load q = ρ A g = 0.04137 N/mm (A = 537.2 mm², I = 218 780 mm⁴); Euler–Bernoulli tip
deflection q L⁴ / (8 E I) = 0.1182 mm, Timoshenko shear term (thin tube, κ = 0.5) +0.85 %, so 0.1192 mm; bending stress
at mid-span, where M = q L² / 8, 0.709 MPa at the outer fibre; total reaction 41.37 N. Same mesh-ladder rules with
h = 10, 5, 2.5 mm. Bands: tip displacement on the finest mesh within ±3 % of 0.1192 mm; change between the two finest
meshes below 1 %; mid-span outer-fibre axial stress within ±5 % (not at the clamp, a stress singularity); reaction sum
within 0.1 % of 41.37 N. Thick-walled pressurised cylinder (Lamé) is deferred until symmetry constraints are editable.

If a band is missed, the result is reported as a failure with the numbers; the band is not changed to pass.

## Acceptance criteria

1. The contract endpoint and Hermes read tool return the same editable and not-yet-editable lists as sections 4–5, with reasons; a test fails when the two lists, the UI controls or the worker's accepted fields differ.
2. For every editable field, a value outside its bounds, a non-finite number, an unknown face index, a deferred setting and any unknown field are refused for `source="user"` and `source="chat"` alike with a typed code; HTTP never accepts `source` from the body.
3. The job contains no free text that the worker executes; the worker script is fixed and its hash is recorded in the run record.
4. The FEM runner fails closed when the FreeCAD runtime is absent, hash-mismatched or a Windows runtime, or when the registry `ccx`/`gmsh` is absent or hash-mismatched; the typed error reaches the UI and the chat tool; the app and CI run without FreeCAD.
5. A run record shows settings with per-field source, part hash, overrides, tool versions and hashes, log, errors and results; changing one field and rerunning produces a second record whose settings are shown beside the first.
6. Results report displacement, von Mises, reactions and the equilibrium residual with locations and units; a missing equilibrium or mesh-quality result prevents `pass`.
7. A Spec 492 parameter change plus rerun changes the geometry in the copy, never in the source file or the live document; a failed recompute fails the run with a typed code.
8. On the installed FreeCAD, Case A and Case B meet every band above and the run records are attached as evidence; the `probe` drift check passes on that version.
9. Design → Motion/Mechanics shows the section from a clean browser profile at `/` using visible controls only; `e2e/freecad_static_fem_walk.mjs` covers setup, run, results, error state and rerun; an assistant turn uses `jarvis_freecad_fem_read` and `_act` and the UI shows its settings labelled `chat` with Undo.
10. `scripts/gen_modules.py` reports no orphans; ruff, mypy ratchet, frontend build and CI pass.

## Required tests

- Offline backend tests with a fake worker (a script that emits canned `result.json` and `.frd`/`.dat` fixtures and malformed variants): contract bounds and sources, deferred-setting refusals, unit conversion, job construction (no host paths, no free text), runtime fail-closed paths, parameter overrides through the 492 validator, equilibrium and mesh-quality gating, run record contents, routes and Hermes tool dispatch with `confirm` tier and Undo, `source` forced server-side.
- `backend/tests/test_freecad_static_fem_real_503.py`: skipped with an explicit reason when no FreeCAD runtime is configured; otherwise runs Case A and Case B on the installed version and asserts the bands and the drift check. Skipping is allowed only for absence, never for failure.
- Frontend `.mjs` test for markup, source badges and not-yet-editable list; the browser walk named above, against the fake worker.
- A recorded real run on the installed FreeCAD version (version, binary hashes, band table with measured values) attached to the PR; no fabricated values.

## Risks

- FreeCAD FEM property names and enumerations change between releases: pinned version plus drift check; upgrades go through `probe`.
- The configured runtime today may be the user's Windows FreeCAD, which this slice refuses (scope item 1). No FreeCAD
  is installed on the Linux side (`gmsh` and `ccx` are), so criterion 8 needs a Linux FreeCAD. Installing it is a maintainer decision (copyleft external program, `req-2a089d24`); until then
  everything except criterion 8 is built and tested against the fake worker, and the spec cannot reach `merged`.
- FreeCAD's own solver-run helpers may write into the document or user preferences: the worker uses a copy, a per-run profile directory and sets preferences only for the binaries.
- Face selection by index is fragile when a parameter change reorders faces: the setup records the face centroid and area it was made on and refuses to run on a mismatch (stale-setup check, as in Spec 491).
- Equal-looking results from two engines are not proof: bands and the mesh ladder are predeclared, and the second reference is the independent direct path.

## Open questions (recommended answers)

1. **Part source: registered `.FCStd` file or the open GUI document?** Recommend the registered file only; the live document needs a save method on the 492 bridge, a separate High-risk change.
2. **Face selection UI.** Recommend a face table from `inspect` with area, centroid and normal, plus selection by clicking in the existing 3D viewer if it already exposes face ids; otherwise table only in this slice.
3. **Run storage.** Recommend JSON files and artifacts under the data root with no migration; reconsider only if run listing becomes slow.
4. **Design stage placement.** Recommend a section in Motion/Mechanics under the 501 screening (`req-40d31d8a`: no new top-level clutter); if the panel gets too long, a sub-tab, not a new stage.
5. **Should `run` need confirmation from chat?** Recommend `confirm` tier: it spends local compute and an external program, though it mutates no engineering record.
6. **Fate of the direct path.** Recommend deciding in the follow-up spec after Case A agreement between both paths is on record; this slice deletes nothing.

## Delivery

Two PRs against this spec: (1) worker, settings contract, runtime reuse, results, run record, all routes listed above
including `POST .../runs`, and offline tests; (2) the Design section, the Hermes tools (shipped with the UI so the AI never sets a value the
user cannot see), frontend test and browser walk. The real Case A/B run (criterion 8) lands in
whichever PR is open when FreeCAD is installed, or in a third evidence PR.

## Definition of done

Test gate green (`AGENTS.md`), acceptance criteria met including the recorded real run and the browser walk on the exact
head, one full-diff High-risk review by a second session, `docs/specs/STATUS.md` updated, `docs/FUTURE_IMPROVEMENTS.md`
PARK items for the direct-path decision, the 501 `fem_x10_check` link to FreeCAD runs and reading GUI edits back added, summary written.
