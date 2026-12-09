# 469 — Hydrodynamic culture damage along the Process loop, with periodic stress events

Status: planned
Depends on: none

## Direction and goal

Directive L20261209133919-d5e0 requires the alpha to calculate culture damage from hydrodynamic exposure per unit and per passage, using sourced organism-card parameters, including pump, valve, sparger, membrane, nozzle and bends. Connect `backend/app/modules/photobioreactor/centrifugal_pump_shear.py`. Missing data must be reported as “manca, non posso calcolarlo”, naming the input; the capability is not unavailable. Results must identify the model as an assembly, not claim that its entire kinetic law is published.

A dynamic run evaluates each exposure on the culture stream and applies its loss to the culture balance. The user can inspect inputs, provenance, damage and omissions over time, edit inputs and rerun. Existing card loss forms remain additive.

## Population model

Use a homogeneous, independently renewed per-passage probability, an explicit modelling assumption, not a persistent sensitive subpopulation. For exposure `u`, `φ_u = f_s p_zone,u g(S_u)`. Here `f_s` is a dimensionless scale for susceptibility per passage, not a fraction of permanently sensitive cells. `g` is zero for `S < S_c`, one for `S >= S_sat`, and linear between when `S_sat > S_c`; when equal it is a step at the threshold. Require finite `0 <= f_s,p_zone <= 1` and `0 <= S_c <= S_sat`. No organism constants are supplied by default.

For `0 <= φ_u < 1`, `k_u = r_u [-ln(1 − φ_u)]` in s⁻¹, `r_u = Q_u/V_owner` in s⁻¹, using culture flow in m³/s and the current owner volume in m³. Thus at constant conditions `X(t)/X(0) = exp(−Σ k_u t) = Π (1 − φ_u)^(r_u t)` in the absence of other terms. Call `passage_survival` for the passage check; do not implement a second passage equation. At `φ = 1`, the logarithmic continuous-rate approximation is singular: apply the exact zero-survival passage boundary with an explicit discrete event or report the balance incomplete with the named singular boundary; never silently clamp, report a finite rate, or call it zero damage. Zero flow gives zero exposures and loss, without evaluating the logarithmic singularity. Invalid physical values are reported with their names, distinct from a correlation validity warning.

The formula is a phenomenological interpolation and constant-probability approximation. Michels et al. 2016 (DOI 10.1007/s10811-015-0559-8) use the passage survival form for sensitive cells; Michels et al. 2010 (DOI 10.1007/s00449-010-0415-9) report a viability plateau. Neither establishes this whole-culture law or supplies a universal threshold or susceptibility. This model does not reproduce a permanent resistant population or a long-time survival plateau. Show that limitation and the parameter sources in every result and manifest.

The current RHS applies `(mu − loss) X / 3600`, with card rates in h⁻¹. Add `−X Σk_u` in s⁻¹ to the owning state, once, alongside the existing reaction term; do not convert twice or also multiply the stream concentration by survival. Integrate time-varying flow, volume and events over solver intervals.

## Topology and accounting

Extend the registry and dynamic topology to represent culture-carrying Valve, Sparger, Membrane, Nozzle and Bend, as well as existing Pump, Mixer, Splitter and PBR tubes. The latter four named new types do not exist in the present registry. Define their culture ports and pass-through behaviour; a membrane with multiple culture outlets uses their actual culture flows and must not invent retention or separation. A sparger has separate gas and culture ports; gas flow is not culture flow. Include any other culture-carrying unit explicitly configured with a stress exposure or pressure drop. A missing required port, flow or model input yields a named missing item, not an omitted unit.

Each exposure has a stable unit/exposure ID and exactly one owner: the immediately upstream volume-bearing PBR or HoldupTank whose well-mixed culture feeds it, following algebraic culture streams. Each physical exposure is evaluated once per traversing culture stream; sum flows through the same exposure only when their owner and stress inputs agree. Branch flow is the solved flow in that branch, not total loop flow. PBR tube exposure is owned by that PBR. At a mixer, streams from different owners retain their separate flow contributions through downstream exposures; charge each contribution once to its own owner, using that owner's volume. Do not count an exposure both at its unit and at an adjacent volume. If owner, stream routing, flow, or volume cannot be determined uniquely, report the affected exposure and balance incomplete; do not guess an owner. This well-mixed owner approximation and the individual owner/stream/flow assignments are recorded in the manifest. Tests cover branches, a mixer, recirculation and a unit between two tanks.

## Stress and editable inputs

The card owns `stress_metric`, thresholds `S_c`, `S_sat`, and `f_s`. Metrics are distinct: wall shear stress (Pa), impeller tip shear stress (Pa), mean dissipation (W/kg), and estimated Kolmogorov-scale viscous stress (Pa). A card selects exactly one; thresholds have that metric and unit. Equal dimensions do not make wall, impeller and Kolmogorov stresses interchangeable. A direct user-supplied stress must declare its metric and unit. If the available metric does not match the card, report both and the missing compatible stress; do not silently convert or use it.

- Straight PBR tubes: use `pipe_wall_shear` S04 wall result, solved culture flow, internal diameter, density and dynamic viscosity. Its smooth, turbulent straight-pipe correlation is not a bend model.
- Pump: use `impeller_tip_shear`, speed, impeller diameter, density and viscosity; identify the result as local impeller tip stress.
- Valve, membrane, nozzle and bend: use a user-supplied compatible stress, or mean dissipation `ε = Δp Q/(ρ V_zone)` from culture-side pressure loss, culture flow, density and the exposed liquid zone volume. A bend must not be labelled with straight-pipe wall stress. The same dissipation path is available for explicitly configured Mixer, Splitter and other pressure-loss exposures.
- Sparger: use a user-supplied compatible culture stress, or the same dissipation estimate only when the user supplies a culture-side dissipated power as `Δp Q` and liquid zone volume. Gas flow and orifice data alone do not establish culture-side energy transfer; do not infer it. Bubble rupture mortality is outside this model.

For a turbulent dissipation estimate only, `τ_K = μ sqrt(ε/ν)`, `ν = μ/ρ`, is an estimated Kolmogorov-scale viscous stress, not wall or impeller shear. Calculate it only for a card selecting that metric and record the homogeneous turbulence assumption and inputs. It cannot convert wall shear to bulk dissipation or establish a wall stress. Show incompatible metrics as missing compatible input.

Expose and persist all inputs below in visible card, unit, stream or event editors, and pin the exact values, units, actor origin (default, local model, chat or user), scientific `basis_ref` where supplied, and validity range separately in the result and manifest. Derived values identify their input sources and calculation. Existing settings remain editable; add missing fields to their stated owners. No AI-selectable physical setting is hidden.

| Owner | Editable native inputs and units |
| --- | --- |
| Organism card | metric; `S_c`, `S_sat` (Pa or W/kg as selected); `f_s` (1); value provenance, literature basis and validity range |
| Culture stream / fluid | culture flow and selected stream/branch (m³/s); density (kg/m³); dynamic viscosity (Pa·s); inlet and outlet pressure (Pa) when used |
| Volume-bearing unit | current culture volume (m³), initial value and its source; ownership follows the topology rule above |
| Each exposure unit | `p_zone` (1; default 1 for straight tubes only), compatible stress override and metric (Pa or W/kg); culture-side pressure drop (Pa), zone volume (m³), and pressure-drop source when dissipation is used |
| PBR tubes | internal diameter and length (m); flow and fluid properties above |
| Pump | impeller speed (rev/s), impeller diameter (m); flow and fluid properties above |
| Valve | pressure-drop mode/value (Pa), or outlet-pressure mode and inlet/outlet pressures (Pa); in the latter compute `Δp = P_in − P_out` and report missing inlet pressure, or invalid negative drop |
| Bend, nozzle, membrane | culture-side pressure drop and zone volume, or metric-matched stress override; geometry dimensions (m) when used to establish a supplied value, with its source; no unsupported geometry correlation is implied |
| Sparger | gas flow (m³/s), orifice diameter (m) and count (1), culture-side pressure loss (Pa), culture flow and liquid zone volume, or metric-matched stress override; gas data are descriptive and do not substitute for the culture-side energy input |
| Schedule event | target exposure ID, start and duration (s), recurrence `every_s` (s) and count or end (s), added culture-side pressure drop (Pa) or added wall shear (Pa), and provenance |

A supplied override replaces the baseline computed stress for its declared metric; it does not erase the baseline inputs from the record. A missing override is optional, never a default kinetic value. Density, viscosity, flow, volume, geometry and pressures may be taken from existing solved values only when their source and units are known; otherwise they are editable missing inputs. Out-of-range correlations still compute with a warning and range in alpha: adapt the existing pure functions or their interface, which currently refuse Reynolds numbers outside their ranges. Preserve rejection of nonfinite or physically invalid inputs; distinguish that from extrapolation.

## Periodic exposures and incomplete results

Extend the existing typed schedule and recurrence expansion, ordering and 1,000-event limit. Intervals are half-open `[start, start + duration)`; integrate at every start and end. Overlapping events add their pressure drops to the baseline pressure drop before computing dissipation, or add wall-shear increments to a wall-shear baseline or matching override. Pressure and wall shear are never added to each other. A pressure event requires the dissipation path and its inputs; a wall-shear event requires a wall-shear baseline or override. An incompatible event makes that exposure incomplete during its interval. Negative, nonfinite or ambiguous event inputs are named invalid inputs. Inventory actions remain unchanged.

When a required value, compatible metric, routing or singular-boundary treatment is missing, continue the run and show “manca, non posso calcolarlo: <input>” for each affected unit and interval. Known contributions may be integrated, but label the aggregate damage and every affected downstream culture series **incomplete**, enumerate omitted exposures and inputs in both view and manifest, and do not present those numbers as a complete damage comparison or as zero loss. Preserve previous runs and their completeness and exact input snapshots.

## Code facts checked at `3ad54ee1e28a58eb85a66cd7a9e69bbe3753c88a`

- `centrifugal_pump_shear.py` provides `pipe_wall_shear`, `impeller_tip_shear`, `solve_operating_point` and `passage_survival`; it has no production import under `backend/app`. Its two shear functions currently refuse out-of-range Reynolds numbers.
- `bio_models/forms.py` defines `loss_first_order` and `loss_light_dark`; `bio_models/service.py` admits those two loss forms and maintains `_SYMBOL_RANGES`. `process_stack/pbr_unit.py` resolves card loss parameters.
- `_flow_hydraulics` in `dynamic_engine.py` evaluates PBR hydraulics only. PBRs and HoldupTanks hold dynamic volume; Pump, Mixer and Splitter are algebraic; Valve is not currently in the algebraic network. Registry Pump lacks speed and impeller diameter; Valve has pressure drop only in one mode. The registry lacks Sparger, Membrane, Nozzle and Bend.
- `prepare` expands and orders recurring events with a 1,000-event limit; `Action` currently contains inventory actions. `_result_series` has culture and temperature channels, while `_manifest` records input identifiers and digests, solver settings and event logs, not exact pinned values. Neither records damage. `ScheduleEditor.tsx` and `RunResultsView.tsx` are the relevant frontend surfaces.

## Acceptance and independent fixtures

All numeric inputs below are synthetic arithmetic fixtures, not biological constants. Expected values are fixed before execution; use relative tolerance 1e-5 unless stated. All tests run offline.

1. Straight tube: diameter 0.0436 m, density 1024 kg/m³, viscosity 0.0018 Pa·s and flows 2.0 and 3.6 m³/h give S04 wall stresses 0.5721120 and 1.6003241 Pa. These reproduce the rounded 0.57 and 1.60 Pa values in Michels et al. 2016. `passage_survival(0.01, 360)` gives 0.02683305.
2. Pump: speed 10 rev/s, diameter 0.1 m, density 1000 kg/m³, viscosity 0.001 Pa·s give local Reynolds number 100000 and tip stress 19.92235 Pa using the existing 6.30 coefficient. Missing speed or diameter names the input; a compatible override works and records its origin.
3. Dissipation: `Δp = 1000 Pa`, `Q = 0.01 m³/s`, `ρ = 1000 kg/m³`, `V_zone = 0.01 m³` give `ε = 1 W/kg`; with `μ = 0.001 Pa·s`, `ν = 10⁻⁶ m²/s`, estimated `τ_K = 1 Pa`. A wall-shear card cannot consume either as wall shear. Test valve outlet-pressure mode and missing inlet pressure, and sparger gas inputs without culture energy transfer.
4. Balance: `f_s = 0.4`, `p_zone = 0.5`, `g = 0.5`, `Q = 0.01 m³/s`, `V_owner = 1 m³` give `φ = 0.1`, `r = 0.01 s⁻¹`, `k = 0.00105360516 s⁻¹`. With initial `X = 1`, no growth or other loss and constant conditions, `X(100 s) = 0.9`. Two identical exposures give `X(100 s) = 0.81`; branch and mixer tests independently verify one charge per stream and owner. At `φ = 1`, test the specified singular boundary and zero-flow case.
5. Event: dissipation baseline in fixture 3, with added 1000 Pa during `[10,20)` and another 1000 Pa during `[15,25)`, produces ε of 1, 2, 3, 2, 1 W/kg on `[0,10)`, `[10,15)`, `[15,20)`, `[20,25)`, `[25,30)` respectively. Verify exact boundaries, recurrence, override precedence, incompatible wall-shear events, and the 1,000-event limit.
6. Exercise each named unit and compatible override, absent geometry and flow, incompatible metrics, out-of-range warning, invalid physical values, and incomplete aggregate and downstream results. Verify existing loss forms and inventory actions. Each physical input in the table is visibly editable, sourced and retained in the old run after editing and rerunning.
7. A browser walk from `/` reaches Dynamic using visible controls, edits a card parameter and unit `p_zone`, runs a complete case and an incomplete case, and observes per-unit damage and the named missing item. Attach evidence before maintainer review.

## Implementation and completion

Likely changes include bio-model card validation and editing, Process registry, dynamic models and engine, PBR balance, unit inspector, schedule editor, result view and focused backend/frontend tests. Add no second scheduler or duplicate shear equations. Follow migration discipline if storage changes; do not edit generated files by hand or frozen conformance tests.

Completion requires applicable tests, CI and severe review under `AGENTS.md` and `docs/PROCESS.md`, including the browser walk. The assembled model needs organism-specific, sourced inputs and experimental validation before its results can be interpreted as measured mortality; missing data remains visible in alpha.
