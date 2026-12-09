# 469 — Hydrodynamic culture damage along the Process loop, with periodic stress events

Status: planned
Depends on: none

## Maintainer direction (2026-12-09)

The maintainer rejected the "culture damage unavailable" outcome. The alpha must compute cell damage: a
published kinetic model of cell mortality as a function of the hydrodynamic stress of each exposure (for example energy
dissipation rate or shear), with its parameters read from the organism parameter card with their source. It applies to
every unit that stresses the culture (pump, valve, sparger, membrane, nozzle, bends), along the loop and per passage,
and it connects `backend/app/modules/photobioreactor/centrifugal_pump_shear.py`, which has no production caller today. A missing
parameter gives the existing "this data is missing, I cannot calculate it" message, never an unavailable capability.

## Goal

A Process dynamic run computes **hydrodynamic culture damage** along the loop, per unit and per passage, and feeds it
into the culture balance as a loss. Each unit that stresses the culture gets a representative stress from the run's own
hydraulics. The organism card turns that stress into a damaged fraction per passage, and the passage rate through the
unit turns that fraction into a loss rate. Prescribed periodic intervals add to a unit's stress while they last: an
extra pressure drop or wall shear, repeated with the existing schedule recurrence. A missing input gives the existing
"manca, non posso calcolarlo" message naming that input. The capability itself is never "unavailable".

## Model (coordinator decision 2026-12-09, from a literature check)

A literature check found no published fitted law of microalgal death rate against shear or energy dissipation. Three
published pieces exist:

- the passage survival form `N_r/N_0 = (1 − φ)^n` (Michels et al. 2016, DOI 10.1007/s10811-015-0559-8), already
  implemented as `passage_survival`;
- a stress threshold below which viability does not change, and a plateau above it, which gives a sensitive fraction
  (Michels et al. 2010, DOI 10.1007/s00449-010-0415-9; Michels et al. 2016);
- the wall and impeller shear correlations already in `centrifugal_pump_shear.py`.

This spec assembles them, and every result and manifest says it is an assembly of published pieces, not a published
law:

- Per unit `u` and per passage: `φ_u = f_s · p_zone,u · g(S_u)`. `g = 0` below `S_c` and `g = 1` above `S_sat`, linear
  between them. `S_sat = S_c` gives a step, which is what the 2010 data show.
- Loss rate added to the culture balance: `k_shear = f_s · Σ_u r_u · (−ln(1 − p_zone,u · g(S_u)))`, where `r_u` is the
  volumetric flow through `u` divided by the culture volume of its loop. This rests on an assumption, recorded in the
  manifest: sensitivity is a per-cell property that is not inherited at division. The sensitive share therefore stays
  `f_s`, and the loss is first order in the whole culture.
- Organism card parameters go through the existing card value mechanism, each with value, unit, source and validity
  range:
  - `stress_metric`: shear stress in Pa, or energy dissipation rate in W/kg;
  - `S_c` and `S_sat`, in that metric;
  - `f_s`.
- Unit settings are editable and source-tagged on the unit:
  - `p_zone`: the share of a passage that crosses the damaging zone. Default 1 for tubes and bends; no default
    elsewhere.
  - `zone_volume_m3`, where the stress is an average dissipation.
  - An optional user stress value that replaces the computed one.
- Stress per unit:
  - **Tubes and bends:** Blasius wall shear at the solved velocity (`pipe_wall_shear`).
  - **Pump:** impeller tip shear from speed and impeller diameter (`impeller_tip_shear`).
  - **Valve, nozzle, membrane, sparger, and any unit with a pressure drop:** average dissipation
    `ε = Δp · Q / (ρ · V_zone)`.
  - When the card metric and the unit's natural measure differ, convert with the Kolmogorov shear rate
    `τ = μ · sqrt(ε / ν)` and record the conversion.
  - Outside a correlation's validity range the value is still computed. It carries an out-of-range warning (reuse the
    `validity_range` pattern) and is never refused.

## Why

Culture damage in pumps, valves, spargers and bends is one of the questions the design loop must rank before anything
is built. A run that computes damage from its own flows, with every parameter visible and sourced, lets variants be
compared on it. A periodic operation (a valve cycle, a cleaning pass) is the same stress, applied for a while.

## Removes or replaces

It gives `passage_survival`, `pipe_wall_shear` and `impeller_tip_shear` their first production caller, so no second
implementation of these equations is added. It replaces the earlier accepted contract of this spec, in which damage
stayed unavailable. It does not remove the existing loss forms (`loss.first_order`, `loss.light_dark`); the shear loss
adds to them.

## What you will see

In Design → Dynamic, dopo il run vedrai per ogni unità che stressa la coltura lo stress calcolato, la frazione
danneggiata per passaggio e la perdita di coltura che ne risulta, lungo il loop e nel tempo.
Se manca un dato, per esempio la soglia di stress della scheda organismo, vedrai "manca, non posso calcolarlo" con il
nome del dato. Potrai inserirlo, aggiungere eventi periodici di caduta di pressione o di taglio, e rieseguire.

## Code facts checked at `3ad54ee1e28a58eb85a66cd7a9e69bbe3753c88a`

- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` has `pipe_wall_shear`, `impeller_tip_shear`,
  `solve_operating_point` and `passage_survival`. `passage_survival` takes an explicit per-passage damage fraction. No
  module under `backend/app` imports this file.
- `backend/app/modules/bio_models/forms.py` has `loss_first_order` and `loss_light_dark`.
  `backend/app/modules/bio_models/service.py` admits only `loss.first_order` and `loss.light_dark` as the card's loss
  factor, and keeps per-symbol ranges in `_SYMBOL_RANGES`.
- `backend/app/modules/process_stack/pbr_unit.py` resolves the card's loss form into loss parameters for the culture
  balance.
- `backend/app/modules/process_stack/dynamic_engine.py::_flow_hydraulics` computes, for each supported
  `PhotobioreactorT1`, its inlet flow, velocity, pass rate and screening hydraulics. It considers no other unit.
- `backend/app/modules/process_stack/dynamic_engine.py::prepare` expands recurring schedule events, limits them to
  1,000, and orders them. `backend/app/modules/process_stack/dynamic_models.py::Action` has inventory actions only:
  draw, separate, refill, dose and inoculate.
- `backend/app/modules/process_stack/dynamic_engine.py::_result_series` emits per-unit culture and temperature
  channels. `backend/app/modules/process_stack/dynamic_engine.py::_manifest` records pinned inputs, solver settings
  and event logs. Neither has a stress or damage channel.
- `frontend/src/components/dynamic/ScheduleEditor.tsx` and `frontend/src/components/dynamic/RunResultsView.tsx` are
  the schedule and result surfaces.

## Scope

In scope:

- The organism card gains the optional stress-damage parameters above, with source, unit and validity range, through
  the existing value, edit and review flow. An empty value is allowed; a run that needs it says "manca".
- A per-unit stress and damage evaluation in the dynamic engine, for every unit in the culture loop with a culture
  flow through it: PBR tubes, Pump, Valve-like and Splitter/Mixer units with a declared pressure drop, and spargers
  where the unit registry has gas flow and orifice data. It uses the existing shear functions and the passage form;
  `k_shear` enters the culture balance next to the card loss form.
- One typed schedule event on a unit: start, finite duration, optional `every_s` with `count` or `end_s`, an added
  pressure drop in Pa and/or a prescribed wall shear in Pa. While it lasts it adds to that unit's stress input. It
  stays a prescribed input; pressure drop is never relabelled as shear.
- Result series and manifest, per unit:
  - stress and its source (computed, user, or event);
  - `g`, `φ`, passage rate and loss rate;
  - the card parameters used, with their sources;
  - conversions, out-of-range warnings and "manca" items.
  The result view shows these per unit along the loop and over time, and states that the model is assembled.
- Native settings exposed and editable: unit `p_zone`, `zone_volume_m3`, the stress override and the event fields;
  card `stress_metric`, `S_c`, `S_sat` and `f_s`. Each is shown after a run with its source (default, local model,
  chat or user). A user edits one and reruns; the previous run stays readable.

Out of scope:

- Stress from a CFD field (peak instead of average dissipation). It is the follow-on to the CFD chain (Plan 477);
  this slice records the stress source so that a CFD value can replace it later.
- Bubble rupture with a killing volume: no microalgal parameters exist. Gas-velocity first-order death for spargers
  may be added later as a second card form.
- Sublethal effects on growth, and light-history effects.
- Studio procedure authoring of the new event.

## Files likely touched

- `backend/app/modules/bio_models/forms.py`, `backend/app/modules/bio_models/service.py`
- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` (callers only; equations unchanged)
- `backend/app/modules/process_stack/dynamic_models.py`, `backend/app/modules/process_stack/dynamic_engine.py`,
  `backend/app/modules/process_stack/pbr_unit.py`
- `frontend/src/components/dynamic/ScheduleEditor.tsx`, `frontend/src/components/dynamic/RunResultsView.tsx`,
  the unit inspector for `p_zone` and the stress override, and the organism card editor
- `backend/tests/test_process_dynamic_engine.py`, `frontend/tests/173-process-dynamic.mjs`

## Design constraints

- Missing data is never zero damage and never "ok". A missing card parameter, unit geometry or zone volume gives
  "manca, non posso calcolarlo" for that unit, names the input, and the run continues. The culture balance for that
  unit then omits the shear term, and the result says so.
- A value outside a correlation's range is computed and warned, never refused (directive 71fc: in alpha everything
  runs).
- No hidden AI-selectable value: `p_zone`, the zone volume and the stress override are visible unit settings with
  source tags.
- The existing recurrence and its 1,000-event limit stay the authority for events. No second scheduler.
- No schema migration unless the card values cannot hold the new symbols; if one is needed, follow
  `docs/MIGRATIONS.md`.

## Acceptance criteria

1. With a card that has `stress_metric`, `S_c`, `S_sat` and `f_s`, a loop of PBR tubes and a Pump runs. Per unit it
   shows the stress, `φ`, the passage rate and the loss rate, and the culture concentration reflects `k_shear`. The
   numbers match a hand calculation from the same inputs.
2. Removing `S_c` from the card still completes the run. Each stressing unit shows "manca, non posso calcolarlo: S_c";
   damage is not zero and not ok.
3. A Pump without impeller diameter or speed shows "manca" for its stress, unless a stress override is set. With the
   override, `φ` and the loss use it and the source says user.
4. A Valve with a pressure drop and zone volume gives `ε = Δp·Q/(ρ·V_zone)`. When the card metric is shear, the
   recorded Kolmogorov conversion is applied.
5. A periodic event raises that unit's stress, and hence `φ`, only during its intervals. Expansion, ordering and the
   limit behave as for existing events, and inventory actions are unchanged.
6. Every setting listed in scope is editable from visible controls and shown after the run with its source. Editing
   one and rerunning gives a new run; the old one stays readable.
7. The public validation cases below pass offline with expected values written before execution.
8. An AI browser walk from `/` edits a card parameter and a unit `p_zone`, runs, and sees the per-unit damage and one
   "manca" item, before maintainer review.

## Required tests

- Offline unit tests for `g`, `φ` and `k_shear`, the stress source per unit type, the conversion, the out-of-range
  warning, and each "manca" path.
- An engine test for the loss entering the culture balance, and for the regression of existing loss forms and
  inventory actions.
- Event tests for interval boundaries, overlap and the recurrence limit.
- Frontend source-pattern tests for the new controls and labels, and the browser walk.

## Public validation reference

- **Stress, tubes:** Michels et al. 2016 report the wall shear in their 43.6 mm loop at 2.0 m³/h (0.57 Pa) and
  3.6 m³/h (1.60 Pa), with ρ = 1024 kg/m³ and η = 1.8·10⁻³ Pa·s. The engine's tube stress must reproduce these within
  the rounding of the paper.
- **Passage form:** with `φ = 0.01` and 360 passages the same paper gives about 3 % survivors (`0.99^360 = 0.027`).
  The run's survival over the matching passage count must agree.
- **Threshold and plateau:** a card with `S_c = S_sat = 1.3 Pa` and `f_s = 0.4`, from the Michels 2010 plateau, must
  give no loss for a tube below 1.3 Pa and a loss approaching 40 % of the culture at high passage count above it.
  This checks the arithmetic of the assembly, not its biological truth; fitting to these numbers is not validation of
  the model.

## Definition of done

The applicable test, CI, review and browser-walk gates in `AGENTS.md` and `docs/PROCESS.md`. Readiness requires an
adversarial review of this rewrite, with the code facts above re-checked.
