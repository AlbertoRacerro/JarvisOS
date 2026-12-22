# 503 — Static Structural FEM Through FreeCAD (`FREECAD-STATIC-FEM-1`)

Status: ready
Depends on: 492, 501
Per il maintainer: Esegue un'analisi strutturale statica di una parte da Design e dalla chat, con FreeCAD installato a parte, impostazioni visibili, modificabili e rilanciabili.

## Goal

After this slice the engineer can run a linear static structural FEM analysis on a part from Design → Motion/Mechanics and
from an ordinary chat turn. FreeCAD (FEM workbench, Gmsh or Netgen mesher, CalculiX solver) is a separately installed
program that Jarvis drives headless through one small fixed worker exchanging files and JSON; Jarvis does not embed,
link or re-implement FreeCAD. Jarvis adds the interface: a typed settings contract whose controls map one-to-one to
FreeCAD FEM objects and properties (material from the Materials Library, fixed constraints, forces, pressures,
self-weight, mesh size, solver settings); results shown in Jarvis (displacement, von Mises, reactions, equilibrium
check); the exact settings of every run with their source (`default`, `local_model`, `chat`, `user`); the solver log and
typed errors; and change-and-rerun. The Spec 501 closed-form screening runs first as an advisory pre-filter and is
shown beside the FEM peak as a 10× cross-check. Geometry parameters come from the Spec 492 named-parameter sheet.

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
stay: the worker is told to use exactly those hash-pinned binaries.

## What you will see

1. In Design → Motion/Mechanics, sotto la verifica rapida, compare la sezione **Analisi statica (FreeCAD)** con lo stato di FreeCAD, il documento scelto, il materiale dalla libreria Materiali e i parametri nominati della parte.
2. Imposti vincoli fissi, forze, pressioni, peso proprio, dimensione della mesh e opzioni del solutore, ognuno con la sua sorgente (predefinito, assistente, utente); lanci l'analisi e vedi spostamento, von Mises, reazioni, controllo di equilibrio, confronto 10× con la verifica rapida, log ed errori.
3. Cambi un'impostazione o un parametro della parte e rilanci; dalla chat chiedi la stessa analisi e vedi le stesse impostazioni con etichetta «chat».

## Code facts checked at `374cc03f`

- `backend/app/modules/bluecad/fem_adapter.py::solve_static_analysis` writes a CalculiX deck from an `AnalysisSpec` and runs the registry-resolved `ccx`; its only callers are `loop.py`, `engineering/bench.py` and `fem_verification_runner.py`.
- `backend/app/modules/bluecad/mesh_adapter.py::mesh_analysis_spec` meshes `AnalysisSpec` geometry with Gmsh through the registry.
- `backend/app/modules/bluecad/models.py::_AnalysisSpecWithoutGeometry` is the v0 analysis contract: static only, `fixed` boundary conditions and `pressure`/`force_total` loads on port labels, no gravity, mm-N-tonne-MPa units.
- `backend/app/modules/bluecad/registry.py::resolve_tool` and `::run_tool` resolve a hash-pinned tool and run it with limits; `configs/bluecad_tools.yaml` has `gmsh` and `calculix` entries and no FreeCAD entry.
- `backend/app/modules/bluecad/fem_adapter_base.py::_parse_native_frd` and `backend/app/modules/bluecad/fem_reactions.py::_parse_reactions` parse CalculiX `.frd`/`.dat` into displacement, stress and reactions.
- `backend/app/modules/bluecad/fem_verification_battery.py::evaluate_cantilever` is the existing cantilever evidence (10×10 mm section, 200 mm span, 100 N tip force, 200 GPa, 2 % tolerance).
- `backend/app/modules/bluecad/freecad_bridge.py::validate_spreadsheet_edits` and `backend/app/modules/bluecad/freecad_params.py::apply_spreadsheet_params` are the Spec 492 validated, source-labelled named-parameter edits against a live GUI document over the loopback bridge; the bridge has no save/export or FEM method.
- `backend/app/modules/materials/service.py::to_calculix_material` returns an `_AnalysisMaterial`-shaped dict from a Materials Library card.
- `backend/app/modules/bluecad/structural_screening.py::run_workspace_structural_screening` is the Spec 501 engine; its `fem_x10_check` (`_evaluate_fem_x10_check`) compares a persisted FEM run's geometry, supports, load case, units and sample location and reports `not_evaluated` on any gap.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::GENERIC_FLOW_SETTINGS_VERSION` and `backend/app/modules/workspaces/design_generic_cfd.py::GenericCfdSetupSet` are the Spec 491 pattern this spec copies: one typed settings contract with native bounds, per-field source and refused-with-reason deferred settings.
- `frontend/src/pages/DesignMotionPanel.tsx::DesignMotionPanel` renders the Design → Motion/Mechanics stage that already hosts the Spec 501 screening section.

## Capability map entries touched

- `backend/app/modules/bluecad/freecad_fem/` (new, with `module.toml`): `wired` via the routes below, `DesignMotionPanel.tsx` and the Hermes tool.
- `GET /workspaces/{workspace_id}/bluecad/freecad-fem/status`, `GET .../settings-contract`, `GET`/`PUT .../setup`, `POST .../setup/inspect`, `POST .../runs`, `GET .../runs`, `GET .../runs/{run_id}`: new, `wired` (called through `frontend/src/api/client.ts` by the new FEM section).
- `backend/app/modules/agents/hermes/freecad_fem_tool.py`: new, `wired` (`jarvis_freecad_fem_read`, `jarvis_freecad_fem_act`).
- `backend/app/modules/bluecad/fem_adapter.py` and siblings: unchanged, stay `backend-only` with their existing reason.

## Scope

In scope:
1. **Worker and execution.** One fixed script `freecad_fem/worker/freecad_fem_worker.py`, started with FreeCAD's headless
   command-line program (`FreeCADCmd`), no GUI and no network. It reads one `job.json` and writes `result.json`, solver
   files and a log into a per-run directory under the data root; it imports nothing from the app and executes nothing
   taken from the job (no free-form Python or CalculiX cards). Jarvis resolves the FreeCAD command, `ccx` and `gmsh`
   through `registry.py` (new `freecad` entry, LGPL, boundary C, hash-pinned, disabled by default) and passes the
   resolved `ccx`/`gmsh` paths in the job; the worker sets FreeCAD's solver and mesher preferences to exactly those
   binaries, so the evidence names the binaries that ran. Run limits (timeout, memory) come from `RunLimits`.
2. **Operations** (each one worker call, each returns typed JSON): `probe` (versions, available mesher and solver,
   property-contract drift check below); `inspect` (list solids and faces of the chosen document: face index, surface
   type, area, centroid, normal when planar; and the Spec 492 aliases); `run`.
3. **Input model.** The part is an `.FCStd` file the user already registered (Spec 327 references) or the file behind
   an open document; the worker always works on a copy in the run directory and never writes the source. Spec 492 named
   parameters enter the job as `parameter_overrides` (`{alias, expression, source}`), validated with
   `validate_spreadsheet_edits`, applied to the copy and followed by `doc.recompute()`; a failed recompute fails the run
   with its typed code. The live GUI document is not touched.
4. **Settings contract** (`freecad_fem/settings.py`, versioned like Spec 491): one typed object for UI, chat and worker;
   each field has native bounds, a unit, its FreeCAD target (object type and property), a default and a per-field source
   in `default | local_model | chat | user`. A value outside bounds or a deferred setting is refused with a reason for
   user and AI alike. Editable now:
   - **Material** (`Fem::MaterialCommon` on the solid): chosen by Materials Library id, mapped with
     `to_calculix_material` (Young's modulus, Poisson ratio, density); missing property returns "manca il dato" and
     blocks the run. Yield strength is used only for the utilisation shown in Jarvis, not by the solver.
   - **Fixed** (`Fem::ConstraintFixed`): list of face references.
   - **Force** (`Fem::ConstraintForce`): face references, magnitude (N), direction vector, reversed flag.
   - **Pressure** (`Fem::ConstraintPressure`): face references, magnitude (MPa), reversed flag.
   - **Self-weight** (`Fem::ConstraintSelfWeight`): gravity vector (m/s², default 9.81 along the chosen down axis; off by default).
   - **Mesh** (`Fem::FemMeshGmsh` or Netgen mesh object): mesher choice, maximum and minimum characteristic length (mm),
     element order 1 or 2 (default 2), 2D/3D algorithm from FreeCAD's enumerations, per-face refinement as relative length.
   - **Solver** (`Fem::SolverCcxTools`): matrix solver type (from FreeCAD's enumeration), number of CPUs (bounded by the
     host ceiling used in Spec 491), timeout; analysis type is fixed `static`.
5. **Not yet editable, each with its reason** (refused for user and AI, listed by the contract endpoint and shown in the UI):
   - geometric and material nonlinearity, iterations and time-step controls: need convergence handling and a second validation case;
   - prescribed displacement, symmetry/roller and transform constraints: needed for the thick-cylinder case, which therefore stays out of this slice's validation;
   - contact, tie, spring, centrifugal, temperature and heat-flux constraints, thermo-mechanical and modal solvers: outside the static single-part scope;
   - beam, shell and fluid-section element geometries: solid parts only;
   - arbitrary extra CalculiX keyword cards and Gmsh script text: free text would reopen arbitrary execution;
   - mesh remeshing options not listed above (optimisation passes, recombination, curvature sizing): no verified effect on the validation case yet;
   - multiple materials per part and assemblies: one solid, one material.
6. **Results** (`results.py`): parse the solver's `.frd`/`.dat` with the existing parsers; return maximum displacement and its
   location, maximum von Mises and its location, reaction force and moment per fixed constraint, applied-versus-reaction
   equilibrium residual (relative; run flagged `warning` above 0.1 %), mesh counts and minimum element quality, element
   type, solver version, the full log, and a decimated surface scalar field (displacement magnitude, von Mises) for the
   existing 3D viewer. Nothing is a "pass" when the equilibrium check or mesh-quality check is `not_evaluated`.
7. **Run record.** The run directory keeps the analysed `.FCStd` copy with its FreeCAD Analysis container (material,
   constraints, mesh, solver object and result), so the engineer can open the same analysis in FreeCAD and inspect or
   change it there; the UI offers it for download. Reading edits made in the FreeCAD GUI back into the Jarvis setup is a
   follow-up (PARK item). Each run stores the full settings with sources, the part file hash, the parameter overrides with
   sources, tool versions and binary hashes, the screening result, results, log and typed errors, as JSON beside the
   artifacts under the data root (prefer no SQLite migration; if a table proves necessary the High-risk migration rules
   in `docs/MIGRATIONS.md` apply). It exposes the metadata Spec 501 `fem_x10_check` already compares, so that check can
   accept a FreeCAD run id; the change in the 501 module is limited to run lookup.
8. **Spec 501 integration.** Before a run, if the setup maps onto the 501 domain (straight uniform circular span, one
   cantilever or two-end support, uniform load), Jarvis calls `run_workspace_structural_screening` and shows its verdict
   as advisory; it never blocks the solve and a non-applicable case shows "non applicabile", not an error. After the
   run the `fem_x10_check` badge compares the FEM peak with the screening estimate. Self-weight now exists in the FEM
   path, which covers the gravity item of `docs/FUTURE_IMPROVEMENTS.md` F43; the bore-surface port part stays open.
9. **Frontend.** A "Analisi statica (FreeCAD)" section in `DesignMotionPanel.tsx` (separate component file): status, part
   and parameter selection (492 aliases), face table from `inspect`, controls for every editable field with source
   badges, run, results cards, log and error panel, run history and a settings diff between two runs for
   change-and-rerun; `frontend/tests/freecad_static_fem.test.mjs` registered in `package.json`; walk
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

- `backend/app/modules/bluecad/freecad_fem/` (new: `module.toml`, `settings.py`, `execution.py`, `results.py`, `service.py`, `worker/freecad_fem_worker.py`)
- `backend/app/modules/bluecad/registry.py`, `configs/bluecad_tools.yaml` (`freecad` entry)
- `backend/app/modules/bluecad/routes.py`, `backend/app/modules/bluecad/structural_screening.py` (run lookup only)
- `backend/app/modules/agents/hermes/freecad_fem_tool.py` (new) and the five Hermes wiring files named in 492/501, `backend/app/modules/ai/thread_service.py`
- `frontend/src/pages/DesignMotionPanel.tsx`, `frontend/src/components/design/FreecadStaticFemPanel.tsx` (new), `frontend/src/api/`
- `backend/tests/test_freecad_static_fem_503.py`, `backend/tests/test_freecad_static_fem_real_503.py` (new)
- `frontend/tests/freecad_static_fem.test.mjs`, `e2e/freecad_static_fem_walk.mjs`, `docs/FUTURE_IMPROVEMENTS.md`, `docs/MODULES.md` (generated)

## Design constraints

- Fixed worker script, closed operation set, JSON in and out; the job carries data only. No arbitrary code, no network, no secrets, no host paths in responses.
- FreeCAD never owns state: the run record in Jarvis is the truth; a worker result is a proposal until the deterministic checks (equilibrium, mesh quality, bounds) pass.
- **Settings-contract drift check.** The declared FreeCAD object types and property names are pinned to the installed FreeCAD version. `probe` lists the property names of each object type the contract uses; a test fails when a declared property is missing, and the UI shows `probe` mismatches as a blocking typed error instead of running with silently ignored settings.
- Units are explicit at the boundary (screening SI; BLUECAD v0 mm-N-tonne-MPa; FreeCAD quantities in mm, N, MPa); a conversion test covers each.
- Every editable setting reachable by the AI is visible and editable in the UI (AGENTS.md); the contract endpoint is the single list both read.
- Pre-filter and cross-check never gate or alter the solver result.
- Risk **High** (external program execution, binary hash pinning, possible migration, run limits). Needs a second full-diff review and the real run on installed FreeCAD below.

## Validation case (public, predeclared before the first real run)

Case A, **end-loaded rectangular cantilever**, the dimensions and material of the existing battery
(`evaluate_cantilever`): 10 × 10 mm section, 200 mm span, 200 GPa, ν 0.3, tip force 100 N, one face fixed, force on the
opposite face. Closed form: Euler–Bernoulli tip deflection δ = F L³ / (3 E I) = 1.600 mm and σ = M c / I (Roark's
*Formulas for Stress and Strain*, 8th ed., Table 8.1 case 1a; Timoshenko & Goodier, *Theory of Elasticity*), with the
Timoshenko shear term (κ = 5/6) giving +0.2 %. Bands, fixed now and not widened after the run:

| Quantity (second-order tetrahedra, mesh ladder h, h/2, h/4) | Band |
| --- | --- |
| Tip displacement, finest mesh vs Timoshenko value | within ±2 % |
| Change in tip displacement between the two finest meshes | below 1 %, monotonic |
| Axial bending stress at mid-span, outer fibre (St-Venant region, away from the clamp) vs M c / I | within ±5 % |
| Sum of reactions vs applied force | within 0.1 % |
| Same case through the existing direct `solve_static_analysis` path | the two tip displacements agree within 2 % |

Case B, **circular tube cantilever under uniform load** inside the 501 domain: the load comes from self-weight with the
gravity vector scaled so the FEM distributed load equals the net weight-minus-buoyancy line load that 501 reports
(`g_eff = q_net / (ρ A)`; buoyancy itself is not modelled in FEM, and the run record says so). Closed form δ = q L⁴ / (8 E I),
M_max = q L² / 2. Bands: tip displacement within ±3 % of 501 `static_bending` and of the closed form; maximum bending stress
at mid-span (not at the clamp, which has a stress singularity) within ±5 %; 501 `fem_x10_check` evaluates (not
`not_evaluated`) and reports a ratio below 1.1. Thick-walled pressurised cylinder (Lamé) is deferred until symmetry
constraints are editable.

If a band is missed, the result is reported as a failure with the numbers; the band is not changed to pass.

## Acceptance criteria

1. The contract endpoint and Hermes read tool return the same editable and not-yet-editable lists as sections 4–5, with reasons; a test fails when the two lists, the UI controls or the worker's accepted fields differ.
2. For every editable field, a value outside its bounds, a non-finite number, an unknown face index, a deferred setting and any unknown field are refused for `source="user"` and `source="chat"` alike with a typed code; HTTP never accepts `source` from the body.
3. The job contains no free text that the worker executes; the worker script is fixed and its hash is recorded in the run record.
4. The registry entry fails closed when FreeCAD, `ccx` or `gmsh` is absent, disabled or hash-mismatched; the typed error reaches the UI and the chat tool; the app and CI run without FreeCAD.
5. A run record shows settings with per-field source, part hash, overrides, tool versions and hashes, log, errors and results; changing one field and rerunning produces a second record and a visible settings diff.
6. Results report displacement, von Mises, reactions and the equilibrium residual with locations and units; a missing equilibrium or mesh-quality result prevents `pass`.
7. A Spec 492 parameter change plus rerun changes the geometry in the copy, never in the source file or the live document; a failed recompute fails the run with a typed code.
8. On the installed FreeCAD, Case A and Case B meet every band above and the run records are attached as evidence; the `probe` drift check passes on that version.
9. `fem_x10_check` accepts a FreeCAD run id and evaluates Case B; an unrelated or cross-workspace run stays `not_evaluated`.
10. Design → Motion/Mechanics shows the section from a clean browser profile at `/` using visible controls only; `e2e/freecad_static_fem_walk.mjs` covers setup, run, results, error state and rerun; an assistant turn uses `jarvis_freecad_fem_read` and `_act` and the UI shows its settings labelled `chat` with Undo.
11. `scripts/gen_modules.py` reports no orphans; ruff, mypy ratchet, frontend build and CI pass.

## Required tests

- Offline backend tests with a fake worker (a script that emits canned `result.json` and `.frd`/`.dat` fixtures and malformed variants): contract bounds and sources, deferred-setting refusals, unit conversion, job construction (no host paths, no free text), registry fail-closed paths, parameter overrides through the 492 validator, equilibrium and mesh-quality gating, run record contents, settings diff, 501 pre-filter shown as advisory and as non-applicable, `fem_x10_check` with a FreeCAD run, routes and Hermes tool dispatch with `confirm` tier and Undo, `source` forced server-side.
- `backend/tests/test_freecad_static_fem_real_503.py`: skipped with an explicit reason when FreeCAD is not registered; otherwise runs Case A and Case B on the installed version and asserts the bands and the drift check. Skipping is allowed only for absence, never for failure.
- Frontend `.mjs` test for markup, source badges and not-yet-editable list; the browser walk named above, against the fake worker.
- A recorded real run on the installed FreeCAD version (version, binary hashes, band table with measured values) attached to the PR; no fabricated values.

## Risks

- FreeCAD FEM property names and enumerations change between releases: pinned version plus drift check; upgrades go through `probe`.
- No FreeCAD is installed on the Linux side today (`gmsh` and `ccx` are). The user's Windows FreeCAD is reached only
  through the Spec 492 GUI add-on relay, which has no FEM, save or batch method; driving it headless would need a
  Windows-side worker and Windows `ccx`/`gmsh` hashes. This slice registers a Linux FreeCAD only. Installing it is a
  maintainer decision (copyleft external program, `req-2a089d24`); until then everything except acceptance criterion 8
  is built and tested against the fake worker, and criterion 8 stays open.
- FreeCAD's own solver-run helpers may write into the document or user preferences: the worker uses a copy, a per-run profile directory and sets preferences only for the binaries.
- Face selection by index is fragile when a parameter change reorders faces: the setup records the face centroid and area it was made on and refuses to run on a mismatch (stale-setup check, as in Spec 491).
- Equal-looking results from two engines are not proof: bands and the mesh ladder are predeclared, and the second reference is the independent direct path.

## Open questions (recommended answers)

1. **Part source: registered `.FCStd` file or the open GUI document?** Recommend the registered file only; the live document needs a save method on the 492 bridge, a separate High-risk change.
2. **Face selection UI.** Recommend a face table from `inspect` with area, centroid and normal, plus selection by clicking in the existing 3D viewer if it already exposes face ids; otherwise table only in this slice.
3. **Run storage.** Recommend JSON files and artifacts under the data root with no migration; reconsider only if run listing becomes slow.
4. **Design stage placement.** Recommend a section in Motion/Mechanics under the 501 screening (`req-40d31d8a`: no new top-level clutter); if the panel gets too long, a sub-tab, not a new stage.
5. **Should `run` need confirmation from chat?** Recommend `confirm` tier: it spends local compute and an external program, though it mutates no engineering record.
6. **Netgen alongside Gmsh?** Recommend contract support for both only if both are installed and pass Case A; otherwise Gmsh only and Netgen listed as not yet editable.
7. **Fate of the direct path.** Recommend deciding in the follow-up spec after Case A agreement between both paths is on record; this slice deletes nothing.

## Delivery

Two PRs against this spec: (1) worker, settings contract, registry entry, results, run record, routes, Hermes tools and
offline tests; (2) the Design section, frontend test and browser walk. The real Case A/B run (criterion 8) lands in
whichever PR is open when FreeCAD is installed, or in a third evidence PR.

## Definition of done

Test gate green (`AGENTS.md`), acceptance criteria met including the recorded real run and the browser walk on the exact
head, one full-diff High-risk review by a second session, `docs/specs/STATUS.md` updated, `docs/FUTURE_IMPROVEMENTS.md`
PARK item for the direct-path decision added, summary written.
