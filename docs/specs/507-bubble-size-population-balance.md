# 507 — Bubble size: IATE on the Euler–Euler path

Status: draft
Depends on: 502
Per il maintainer: fa cambiare dimensione alle bolle nel gas-liquido e mostra il diametro medio calcolato, con parametri modificabili e confronto con misure pubbliche.

## Goal

Spec 502 runs `twoPhaseEulerFoam` with a prescribed bubble diameter. After this slice the user can choose the native IATE (interfacial area transport) diameter model on the same checked meshes, edit every IATE coefficient and source, rerun, and see the resulting Sauter-mean diameter field with its mean and spread. A second slice (class-method population balance) is named only as a next step.

## Why

Bubble size sets interfacial area, drag and gas transfer, so a constant diameter limits airlift and sparged-reactor results (Spec 477 Stage 3). OpenFOAM v2412 ships IATE for the solver 502 already drives, so the smallest useful step reuses the 502 pipeline and adds no solver, dependency or SQLite migration.

## Removes or replaces

Nothing. The `constant` and `isothermal` diameter models stay. This lifts the 502 refusal of `IATE` (`DEFERRED_SETTINGS`) for that one key only; `populationBalance`, `velocityGroup`, `coalescence` and `breakup` stay refused.

## What you will see

1. In Design → CFD → Physics scegli il modello di diametro "IATE" e modifica coefficienti e sorgenti di coalescenza e rottura.
2. Nei risultati vedi il diametro medio di Sauter, la sua distribuzione nel gas e dove le bolle crescono o si rompono.
3. Cambi un parametro e rilanci, oppure chiedi in chat di leggere gli stessi valori.

## Code facts checked at `854b4a44`

Code facts marked "ref" are read from `origin/impl/502-generic-cfd-euler-euler` at `854b4a44ca4fad77353e53d624a3df1c12985968`; 502 is not on master yet. Re-check against master once 502 merges.

- ref: `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::SETTING_FIELDS` has `diameter_model` as an enum of `constant` and `isothermal` only, `bubble_diameter_m` in [1e-4, 0.05] m (default 0.004), applying to `twoPhaseEulerFoam`.
- ref: `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::DEFERRED_SETTINGS` refuses `populationBalance`, `IATE`, `velocityGroup`, `coalescence`, `breakup` with a "dedicated population-balance validation contract" message, and refuses `reactingTwoPhaseEulerFoam` and `multiphaseEulerFoam`.
- ref: `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py::generic_flow_setting_active` and `EULER_FIELD_NAMES` decide which settings the Euler solver consumes.
- ref: `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::_phase_properties` renders `diameterModel constant` or `isothermal` for `air`, with the liquid phase fixed at `constant d 1e-4` and isothermal `p0 1e5` fixed.
- ref: `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::euler_euler_dictionaries` renders all case dictionaries; `_fv_schemes` and `_fv_solution` render the numerics; `_postprocess_dict` defines the function objects (a comment there records that v2412 `volFieldValue` aborts `postProcess` when a `weightField` is missing at a written time).
- ref: `backend/app/modules/bluecad/cfd_pipe/euler_euler_execution.py::parse_euler_observables` returns the fixed key set (`mean_gas_holdup`, `max_gas_holdup`, ..., `dispersion_gas_holdup`); no diameter key exists. `euler_coverage` states "prescribed bubble diameter" as a covered validity range.
- ref: `backend/app/modules/agents/hermes/generic_cfd_tool.py::dispatch_generic_cfd_read_tool` and `dispatch_generic_cfd_act_tool` are the chat read and act tools; `backend/app/modules/workspaces/design_generic_cfd.py` backs Design → CFD.
- Installed OpenFOAM v2412 (conda env `cfd`, headers read only, nothing run): `include/OpenFOAM-2412/src/phaseSystemModels/twoPhaseEuler/twoPhaseSystem/lnInclude/` holds `constantDiameter.H`, `isothermalDiameter.H`, `IATE.H`, and the IATE sources `wakeEntrainmentCoalescence.H`, `randomCoalescence.H`, `turbulentBreakUp.H`. These are the only three IATE sources in that directory.
- Installed: `IATE.C` reads `dMax`, `dMin`, `residualAlpha` and a `sources` list from `IATECoeffs`, reads the field `kappai.air` with `MUST_READ`, and computes `d = max(6/max(kappai, 6/dMax), dMin)`; `kappai` is solved each step from a transport equation that includes a dilatation term `(1/3)/max(avg(alpha), residualAlpha) * (ddt(alpha) + div(alphaPhi))` plus the sources. It writes `d.air` and `kappai.air` (`AUTO_WRITE`).
- Installed: source coefficients are `Cwe` (wake entrainment), `Crc`, `C`, `alphaMax` (random coalescence), `Cti`, `WeCr` (turbulent breakup), all dimensionless (`wakeEntrainmentCoalescence.C`, `randomCoalescence.C`, `turbulentBreakUp.C`).
- Installed tutorial `tutorials/multiphase/twoPhaseEulerFoam/laminar/bubbleColumnIATE`: `constant/phaseProperties` sets `dMax 1e-2`, `dMin 1e-4`, `residualAlpha 1e-6`, `Cwe 0.002`, `Crc 0.04`, `C 3`, `alphaMax 0.75`, `Cti 0.085`, `WeCr 6`; `0.orig/kappai.air` is uniform 2000 m^-1 (= 6/3 mm) with `fixedValue` at the inlet, `inletOutlet` at the outlet and `zeroGradient` on walls; `system/fvSchemes` has `div(phi.air,kappai.air) Gauss vanLeer`; `system/fvSolution` solves `"(U|kappai).*"` with `smoothSolver`/`symGaussSeidel`. It is a 2-D laminar case, `application twoPhaseEulerFoam`. Not run here.
- Installed: `velocityGroup.H` and `populationBalanceModel.H` exist only under `phaseSystemModels/reactingEuler`, not under `twoPhaseEuler` or `multiphaseEuler`. `multiphaseEuler` has no `IATE.H`. The only shipped population-balance tutorial is `tutorials/multiphase/reactingTwoPhaseEulerFoam/RAS/bubbleColumnPolydisperse` (`type populationBalanceTwoPhaseSystem`, `diameterModel velocityGroup`, a `sizeDistribution` function object). So class-method population balance needs `reactingTwoPhaseEulerFoam`, a different binary and phase system; `multiphaseEulerFoam` does not offer it. Whether `reactingMultiphaseEulerFoam` does: not checked.
- Not checked: that the shipped `twoPhaseEulerFoam` binary links the three IATE sources at run time (the tutorial ships, but no run was made); whether `sources ();` (empty) is accepted.
- Research input `625-pbm/findings.md` claims were re-checked as above; its literature claims (page numbers, dataset contents, data availability) are not checked and are not relied on.

## Capability map entries touched

- `backend/app/modules/bluecad` (generic CFD settings, Euler execution, observables): stays `wired`, one more diameter model and its observables.
- `backend/app/modules/workspaces` (`design_generic_cfd.py`) and `backend/app/modules/agents` (`jarvis_generic_cfd_read`): stay `wired`; they show and read the new settings and observables.

## Scope

In scope (slice 1, IATE on `twoPhaseEulerFoam` only):
- `diameter_model` gains `IATE`. All IATE native settings listed under Design constraints are editable by user and AI, with source (default, local model, chat, user), generated dictionaries, errors and logs visible, change and rerun, and undo for assistant edits (as 502).
- `bubble_diameter_m` is the inlet and initial diameter; the backend writes `kappai.air = 6/d` from it (uniform initial and inlet value) and shows both.
- Observables: global Sauter-mean diameter (gas-fraction-weighted, from `alpha.air` and `d.air` over cell volumes, parsed by the backend, not a `weightField` function object), min and max `d.air`, and a gas-volume-weighted histogram of `d.air`. The histogram describes the spread of the local mean diameter across the domain. IATE tracks one mean per cell, so it is not a bubble size distribution and the UI says so.
- Spec 470 coverage: IATE replaces "prescribed bubble diameter" in the `validity_range` entry; unmodelled effects stay listed.
- Chat: the read tool returns the diameter observables, settings and sources with the same units.

Next step, not in scope (named only): a class-method population balance (`velocityGroup` size groups with a fixed coalescence and breakup set) through a separate adapter for `reactingTwoPhaseEulerFoam`, which also gives a real size distribution. It is decided only if (a) the slice 1 acceptance below shows IATE cannot reach the measured Sauter mean within the band, or the user needs a size distribution, and (b) a preflight shows the shipped `bubbleColumnPolydisperse` runs on the installed v2412 and the 502 inputs map onto its phase system. Until then `populationBalance`, `velocityGroup`, `coalescence`, `breakup`, `reactingTwoPhaseEulerFoam` and `multiphaseEulerFoam` stay refused.

Out of scope (binding non-goals):
- Cell light history and microorganism populations along light paths: this is Spec 504 (stage 2 onward) and is excluded here.
- OpenQBMM, QMOM/DQMOM, a Jarvis-owned population-balance solver, nucleation, evaporation, heat and mass transfer.
- Changing the numerics of `kappai` (scheme, linear solver): shown read-only, see below.

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing.

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_settings.py`, `euler_euler_execution.py`
- `backend/app/modules/workspaces/design_generic_cfd.py`, `backend/app/modules/agents/hermes/generic_cfd_tool.py`
- `frontend/src/pages/CfdGenericFlowPanel.tsx`, `frontend/src/api/generated` (generated), `frontend/tests/`
- `backend/tests/test_507_*.py`, `e2e/` walk, `docs/MODULES.md` (generated)

## Design constraints

- Editable native settings (AGENTS rule): `diameterModel IATE`; `dMax`, `dMin`, `residualAlpha`; per source an on/off switch; `Cwe`; `Crc`, `C`, `alphaMax`; `Cti`, `WeCr`; the inlet and initial diameter via `bubble_diameter_m`. Defaults are the values in the installed `bubbleColumnIATE` tutorial. Numeric ranges: not checked, to be fixed from the preflight and recorded in the schema with unit and domain; no value is guessed here.
- Not editable yet, shown read-only with reason: the `kappai.air` scheme (`vanLeer`) and linear solver, because no validation of alternatives exists; the number and kinds of sources beyond the three installed ones, because the headers list no others; the liquid-phase diameter model (fixed in 502).
- Reject `dMin >= dMax` and an inlet diameter outside `[dMin, dMax]` (the model clamps `d` to that range, which would silently change the inlet value). Report an empty-sources run as such.
- No arbitrary dictionaries or executable input. No SQLite migration. Output stays under the data root. The solver stays a separate subprocess (GPL boundary as in 502).
- Results show source and value of every IATE setting, the written `kappai.air` and `d.air` identities, and the Spec 470 omissions beside the values. Runs with a changed diameter model are different setups: stale-mesh and setup-digest checks of 502 apply unchanged.
- A benchmark outside its band must still allow the run, label it unvalidated, keep both results and show the numbers.

## Acceptance criteria

1. **Limit check, offline.** With IATE selected and sources off, the rendered `phaseProperties` contains the expected `IATECoeffs` and `kappai.air` equals `6/bubble_diameter_m` at the inlet and inside. Asserted on the generated text.
2. **Limit check, solver.** On a short, shallow checked case with all three sources off, the Sauter mean stays at the inlet diameter apart from the dilatation term of `IATE.C`. Expected value: bubble volume follows isothermal ideal-gas pressure, so `d_out/d_in = (p_in/p_out)^(1/3)`. Observed and expected are shown side by side. The proposed band is 1% of that expected ratio; the preflight confirms or replaces it before ready. This is a consistency check of the source-off path, not an IATE validation.
3. **Consistency (not validation).** Deen et al. (2001) bubble column (502 Case 1) with IATE and the tutorial coefficients completes under the 502 conservation bands (liquid drift, alpha bounds). Deen 2001 reports no bubble size measurement (per the 502 Case 1 criteria and the research note; not re-opened), so this checks only that the run is stable.
4. **Measured size acceptance.** One public case with measured bubble sizes on the installed solver, with the band fixed in this file by a commit that contains no run result: global Sauter mean from IATE within the band of the measured Sauter mean. Reference status: preflight needed before ready, see below. The band is derived from the dataset's own spread across its repeated or neighbouring conditions and its stated measurement uncertainty, whichever is larger; its number is not set here. If the case cannot be meshed or the data cannot be read, the spec stays `planned`.
5. **Visible and reproducible.** The Design → CFD panel and the read tool show the same diameter observables and settings; a rerun with one coefficient changed stores both runs and shows the changed value and its source.

### Candidate references for criterion 4 (none verified)

Checked by one web search each; contents and licences not read in full.

- 4TU.ResearchData "Experimental data: electrolyte effects on hydrodynamics in an airlift bubble column" (`https://doi.org/10.4121/15087255.v1`). The search result describes a pseudo-3D airlift with high-speed-imaging bubble size distributions, gas fraction and bubble velocity, listed as CC0. Best fit for a CAD airlift of the 502 Case 2 kind: a flat airlift is plausible as an enclosure plus internal draft body, but its dimensions, operating points and whether a Sauter mean can be derived: not checked. Preflight: read the dataset files, record licence and conditions, and mesh the geometry through the 478 path.
- Liao, Rzehak, Lucas and Krepper (2015), Chem. Eng. Sci. 122:336–349, validated against vertical pipe flow data. Source confirmed by the HZDR publication page; the abstract names the MTLoop database, with TOPFLOW listed as facility. It is a bare pipe, and the generic mesh path accepts exactly two solids (`region_mapping.py::native_candidate_solids`, per Spec 504), so a single pipe is not reachable on a checked mesh without extending that path. Whether the data are public: not checked; HZDR bubble-column datasets seen in the same search were access-restricted. Not selected.
- Besagni and Inzoli (2016), Exp. Thermal Fluid Sci. 74:27–48 (tall annular-gap column, image-based bubble sizes). From the research note only; not checked. A 5 m tall column is a poor fit for a checked CAD mesh at the 502 cell budget. Not selected.
- Deen et al. (2001): no bubble size data. Consistency check only (criterion 3).

If the preflight finds no dataset that is public, licensed for repository-free use and reachable on a checked mesh, the reference is "preflight needed before ready" and criterion 4 stays open; no value is invented.

## Required tests

All offline, fake pack, no solver.

- Settings admission: `IATE` accepted; each IATE setting validated for type, range, unit and source; `dMin >= dMax` and inlet diameter outside `[dMin, dMax]` rejected with the reason; `populationBalance`, `velocityGroup`, `reactingTwoPhaseEulerFoam` still refused with the 502 messages.
- Rendering: `_phase_properties` for `IATE` matches an expected `IATECoeffs` text, including source switches and values; `kappai.air` field file equals `6/d` with the inlet, outlet and wall conditions of the tutorial; `fvSchemes` and `fvSolution` contain the `kappai.air` entries; `constant` and `isothermal` output is byte-identical to 502.
- Observables: parse a synthetic `alpha.air`/`d.air` pair with known cell volumes and get the exact weighted Sauter mean, min, max and histogram; missing or non-finite `d.air` gives a named error, not a zero.
- Coverage: the IATE `validity_range` text replaces the prescribed-diameter text only for `IATE`.
- API and tool: schema, read tool and Design → CFD payload expose identical settings and observables with units; assistant edits of IATE settings carry source "chat" and can be undone; generated TypeScript contracts show no drift.
- Frontend static tests for the new labels and the "mean per cell, not a size distribution" note; the new test file is added to the `build` chain.
- Browser walk from `e2e/` on the changed panel from a clean profile.
- Real-solver checks (criteria 2 to 4) run in a validation walk like the 502 ones, not in the offline suite.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria 1 to 5 met or criterion 4 honestly left open with the spec kept `planned`, spec status updated, summary written. Risk: High (external solver and new setting surface), same evidence as 502.
