# 469 — Process exposure history and bounded periodic events

Status: planned
Depends on: none

## Maintainer direction (2026-12-09)

The maintainer rejected the "culture damage unavailable" outcome. The alpha must compute cell damage: a
published kinetic model of cell mortality as a function of the hydrodynamic stress of each exposure (for example energy
dissipation rate or shear), with its parameters read from the organism parameter card with their source. It applies to
every unit that stresses the culture (pump, valve, sparger, membrane, nozzle, bends), along the loop and per passage,
and it connects `backend/app/modules/photobioreactor/centrifugal_pump_shear.py`, which has no production caller today. A missing
parameter gives the existing "this data is missing, I cannot calculate it" message, never an unavailable capability.
Back to `planned` for a rewrite of goal, scope and acceptance.

## Goal

A Process dynamic run can record time ordered, per-unit **prescribed** pressure-drop and wall-shear intervals using the existing schedule recurrence. For a `PhotobioreactorT1` with an explicitly specified culture-loop circulation and valid screening hydraulics, an added pressure drop changes the unit-local screening pressure drop and its screening pumping-power estimate over the interval; specified flow is held fixed. No actual Pump operating point or total plant pressure is inferred. The run shows those calculated diagnostics beside the prescribed events and says culture damage is unavailable without an accepted model. The first slice makes no claim that a tracked culture passage occurred during an interval.

## Why

Periodic operations can impose a temporary hydraulic load or shear condition on many kinds of Process unit. A per-unit timeline makes their declared timing and effects inspectable before any culture-damage inference. Reusing the existing bounded schedule and run artifacts keeps the capability aligned with Process dynamic runs.

## Removes or replaces

Replaces the implicit practice of reading a pressure or shear spike as a culture survival estimate, and replaces ad hoc notes about repeated passages with run-linked exposure records. It does not remove existing inventory actions, recurrence, or the pump-shear formula.

## What you will see

In Design → Dynamic aggiungerai a un’unità un intervallo ripetuto di caduta di pressione o taglio.
Dopo il run vedrai gli intervalli prescritti e, quando il modello lo consente, la stima locale della potenza; il danno biologico resterà indisponibile.
Potrai modificare i valori e rieseguire, conservando i risultati precedenti.

## Code facts checked at `d4805cef18baa545aa4b1454924e38ec81f5da8d`

- `backend/app/modules/process_stack/dynamic_models.py::ScheduleEvent` has `every_s`, `count`, and `end_s`, bounded by `MAX_EVENTS`; its event types omit exposure.
- `backend/app/modules/process_stack/dynamic_models.py::Action` contains draw, separate, refill, dose, and inoculate inventory actions, with no pressure, shear, or light action.
- `backend/app/modules/process_stack/dynamic_engine.py::prepare` expands recurring schedule events, rejects over 1,000 expanded events, and orders them by time, declared order, and repeat index.
- `backend/app/modules/process_stack/dynamic_engine.py::_flow_hydraulics` computes baseline pressure drop, pumping power, inlet flow and pass-rate only for supported `PhotobioreactorT1` units in dynamic runs; it warns when a pinned steady CFD model is not used.
- `backend/app/modules/process_stack/pbr_unit.py::hydraulics` uses the PBR unit's flow geometry and `pump_efficiency` to calculate unit-local screening tube pressure drop and power, with refusal outside supported hydraulic conditions; its caveat says this is not outlet pressure. The separate `Pump` unit has its own pressure and efficiency settings in `draft_models.UNIT_REGISTRY`; `_flow_hydraulics` does not use them.
- `backend/app/modules/studio/procedure.py::compile_procedure` compiles recurring steps into `Schedule` action events; its action contract has no exposure kind.
- `backend/app/modules/process_stack/dynamic_state_layout.py::StateLayout` names per-unit culture, growth integral, optional thermal, and optional carbon states, but no exposure state.
- `backend/app/modules/process_stack/dynamic_engine.py::_result_series` emits per-unit culture and temperature channels, optional absorbed-light channels, and event phase for inventory actions; it has no per-unit stress history.
- `backend/app/modules/process_stack/dynamic_engine.py::_manifest` records pinned inputs, solver settings, and event logs; it does not identify a damage model for exposure events.
- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py::passage_survival` computes survival only when flow, volume, exposure time, and an explicit per-passage damage fraction are supplied. Process dynamic run code does not call it.
- `backend/app/modules/process_stack/draft.py::dynamic_content` stores typed scenarios, schedules, and controllers in the revisioned draft document; `backend/app/modules/process_stack/draft.py::_validate_dynamic_refs` validates those references.
- `backend/app/modules/process_stack/dynamic_jobs.py::_write_artifacts` writes numeric series and a manifest as run artifacts, with no dedicated exposure-history artifact or SQLite table.
- `frontend/src/components/dynamic/ScheduleEditor.tsx::ScheduleEditor` exposes recurrence and the inventory action fields in the schedule timeline.
- `frontend/src/components/dynamic/ScenarioEditor.tsx::ScenarioEditor` exposes participating culture units, schedule selection, solver settings, and current scenario fields.
- `frontend/src/components/dynamic/RunResultsView.tsx::RunResultsView` is the run results surface; exposure history is not currently a result view.

## Scope

In scope:

- Add one typed event to Process schedules, targeted at a participating unit, with a start, finite duration, and optional existing `every_s` plus `count` or `end_s`. Its two declarations are **additional pressure drop across that unit** in Pa at the scenario's fixed flow, and **prescribed local wall shear stress** in Pa. Both are nonnegative and may be present together. These are imposed scenario inputs, not measured conditions or a claim that culture passed the unit.
- Record each expanded occurrence with unit, kind, start/end, repeat index, declared order, magnitude, native unit, and setting source. Define deterministic ordering and overlap handling, including coincident intervals and events ending at the scenario boundary. Reject invalid duration, unit, magnitude, or expansion beyond existing limits before the worker starts.
- Only for a `PhotobioreactorT1` in a specified culture loop with valid screening hydraulics, calculate the **unit-local screening tube pressure drop** as its baseline plus the prescribed added drop and the **screening pumping-power increment** as `solved PBR inlet flow × added_pressure_drop / PBR pump_efficiency`. The solved PBR inlet flow is the sum of incoming stream flows from the snapshot flow balance, and is the same flow used to derive that PBR's screening velocity in a specified loop. It can differ from the Pump outlet flow when the loop branches. The existing 1% warning compares this derived velocity against the PBR's user-declared velocity; retain that warning and do not treat it as a different pump-flow mismatch or change the power input. Hold solved flow fixed for this diagnostic. The PBR `pump_efficiency` is the input authority for this screening estimate; the separate Process `Pump` unit efficiency and pressure are not consumed, and no actual pump operating point, outlet pressure or total plant demand is claimed. For any other unit or invalid baseline, retain the prescribed event and mark diagnostics unavailable with a reason.
- Show a per-unit chronological timeline of **scheduled occurrences**, prescribed pressure drop and shear, calculated PBR-local screening pressure drop/power where valid, and explicit unavailable culture damage. Do not label the timeline a passage history or equate recurrence count with culture passages. Existing flow/pass-rate estimates may be shown separately with their own model limits.
- Expose the new event's native settings in the schedule UI: target, start, duration, added pressure drop, wall shear, units, recurrence interval/count/end, and setting source (`default`, `local model`, `chat`, or `user`). The owning scenario and unit controls remain the edit surface for existing flow, hydraulic, efficiency and solver settings; the result links to them and records the exact values used from the pinned input snapshot. A user can edit and rerun; the previous run stays readable.

Out of scope (binding non-goals):

- No second scheduler, unbounded repetition, equipment commands, telemetry claim, new solver dependency, or project-specific component logic.
- No automatic culture death, viability, yield penalty, pressure damage or shear threshold calculation. The per-passage damage fraction in `passage_survival` is an input, not a threshold model; no default zero damage or inferred fraction is allowed. A future accepted model may add a separately qualified estimate with explicit parameters and evidence.
- No light-history model or actual culture-transport/pass-tracking in this slice. These require their own physical evidence and are not implied by scheduled intervals.
- No conversion of pressure drop in Pa into wall shear stress in Pa. Equal units do not make those different physical quantities interchangeable.
- No Studio procedure exposure authoring in the first slice: its current compiler accepts inventory actions only. Imported procedure schedules must continue to behave as before; broader Studio authoring needs its own contract and UI acceptance.

## Files likely touched

- `backend/app/modules/process_stack/dynamic_models.py`
- `backend/app/modules/process_stack/dynamic_engine.py`
- `backend/app/modules/process_stack/dynamic_jobs.py`
- `frontend/src/components/dynamic/dynamicLogic.ts`
- `frontend/src/components/dynamic/ScheduleEditor.tsx`
- `frontend/src/components/dynamic/ScenarioEditor.tsx`
- `frontend/src/components/dynamic/RunResultsView.tsx`
- `frontend/tests/173-process-dynamic.mjs`
- `backend/tests/test_process_dynamic_engine.py`

## Design constraints

- The history keys by unit and scheduled occurrence, not by component type. It does not record individual culture passages. Do not equate event count with hydraulic circulation count.
- A prescribed additional pressure drop is a temporary load at fixed flow; a prescribed wall-shear stress is a separate scenario input. Calculated PBR-local screening pressure drop/power, predicted local stress, and actual culture damage are different result fields with distinct availability reasons. Neither pressure drop nor pump head is renamed wall shear merely because all use Pa.
- Existing time-triggered recurrence and `MAX_EVENTS` remain the authority for expansion. Do not create a parallel repeat engine or bypass scenario duration and output limits.
- Use explicit null/unavailable and reason codes for unsupported calculations; never encode missing damage as zero or infer a safe outcome from missing data. Keep numeric series finite and define interval boundaries in the manifest if exposure history is stored outside numeric series.
- Run evidence must include exact new event settings and their source tags, the pinned solved PBR inlet flow, its circulation constraint and PBR settings actually used by the screening calculation, solver and model version, input digests, event order, errors, and logs. Source tags describe who set a value; they do not imply scientific validation. This slice does not retrofit origin tags onto unrelated scenario fields.
- Editable native settings in this slice are the declared added pressure drop and wall shear with their units, target, time and duration, and existing recurrence fields. Existing circulation setting and PBR geometry, fluid properties, PBR screening pump efficiency, output and solver inputs remain editable through their owning Process controls and are linked from the result. A biological damage fraction or threshold is unavailable because no accepted relation maps the declared stress and culture to it; no hidden AI-selectable value may fill that gap.
- No schema migration is required unless implementation demonstrates a concrete query or retention need that run artifacts cannot meet. If a migration becomes necessary, follow `docs/MIGRATIONS.md` and the migration discipline gate.
- New UI controls must be reachable from Process through visible controls, and their native values must remain editable after a run for rerun.

## Acceptance criteria

1. A user can save one prescribed event on any participating unit, repeat it with `every_s` and a finite `count` or `end_s`, start a run, and see each scheduled occurrence in a per-unit timeline with its exact time, duration, kind, unit, magnitude, source, and repeat identity. No passage count is inferred from that recurrence.
2. Invalid target, unsupported units, nonfinite or invalid magnitude/duration, occurrence outside the scenario, and expanded schedules over 1,000 are refused before execution with specific errors. Existing inventory actions and Studio compiled schedules retain their behavior.
3. Results distinguish prescribed added pressure drop and shear from calculated PBR-local baseline/total screening tube pressure drop and screening pumping power. For a supported PBR in a specified culture loop, the screening power increment matches `Q_PBR,in × Δp / η_PBR` at fixed flow and uses the PBR efficiency, never a separate Pump unit's settings. Unsupported cases, including no specified loop, absent solved PBR inlet flow or invalid baseline, show unavailable with a reason. The diagnostic makes no actual pump or plant-head claim. Damage remains unavailable, never zero by default, and pressure drop is never shown as wall shear.
4. The visible editor and run results expose all new event settings and source tags, the exact pinned solved PBR inlet flow, circulation constraint and PBR inputs used in the diagnostic, errors and logs. Editing a setting and rerunning yields a new pinned run and timeline; the prior run remains readable.
5. Multi-unit runs retain separate, deterministically ordered scheduled occurrences. Coincident and overlapping intervals have explicit semantics and do not duplicate or silently merge occurrences.
6. The public DOE case below checks the power equation independently of the Process unit's validity domain; a separate integrated case uses a supported specified-loop PBR, its own efficiency and solved inlet flow, and independently calculated schedule times and screening power increment. Neither case claims to validate culture damage or wall shear.
7. An AI browser walk from `/` reaches schedule editing, runs the public validation case, opens results, and verifies the three Italian lines above with evidence before maintainer review.

## Required tests

- Offline model/engine tests for recurrence boundaries, order, limits, target and native-unit refusal, multi-unit histories, overlap semantics, and existing inventory-action regression.
- Offline artifact/API tests for exact resolved settings and source tags, pinned run identity, unavailable reasons, and historical results after an edited rerun.
- Frontend source-pattern tests for the new controls and result labels, plus one browser walk over the changed screens using a temporary data-root copy and proof port.
- A pure calculation fixture from the public DOE case below and an integrated specified-loop PBR schedule fixture, including a branch where Pump outlet flow differs from PBR inlet flow, with explicit hand-worked timing and power expectations, plus an unsupported-unit fixture; a separate negative case must show a pressure event with no inferred wall shear or culture damage.

## Public validation reference

The U.S. Department of Energy's [Pumping Systems Tip Sheet #10](https://www.energy.gov/sites/prod/files/2014/05/f16/control_valves_pumping_ts10.pdf) states that pressure losses across valves and fittings add pumping energy in proportion to flow and head loss; its fluid-horsepower formula is `Q_gpm × H_ft × SG / 3960`. The DOE [*Improving Pumping System Performance* sourcebook, Tip Sheet #3 worked example](https://www1.eere.energy.gov/manufacturing/tech_assistance/pdfs/pump.pdf#page=112) supplies 15,000 gpm, 150 ft head, specific gravity 1.0 and 81% pump efficiency. Applying its equation to that head as an **additional** load at fixed flow gives `15000 × 150 / (3960 × 0.81) = 701.459 bhp` (about 523 kW using the source's rounded horsepower conversion). This adaptation validates only the arithmetic of added power at fixed flow; the DOE example itself compares pump efficiencies, and its values are not an operating point for the Process unit. The integrated fixture must use supported unit inputs and predeclare its expected values from the same equation before execution. No result from the implementation may supply an expected value.

## Definition of done

An earlier version was accepted after adversarial review. The maintainer changed its direction on 2026-12-09 (see top); it is planned again. Then the applicable test, CI, review, and browser-walk gates in `AGENTS.md` and `docs/PROCESS.md` apply.
