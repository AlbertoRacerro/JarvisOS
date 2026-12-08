# 469 — Process exposure history and bounded periodic events

Status: draft
Depends on: none

## Goal

A Process dynamic run can record a time ordered, per-unit exposure history across repeated passages. A user can schedule bounded pressure, shear, or light exposure intervals on participating units using the existing schedule recurrence, inspect the prescribed events beside quantities the simulator actually calculated, and see an explicit unavailable or bounded biological effect when no accepted damage model applies. The first slice is a simulation and evidence capability; it does not claim that a scheduled stress caused culture damage.

## Why

Repeated exposure is a property of a culture's path through units, not of one component or one project. A per-unit history makes repeated passages, duration, units, and provenance inspectable before any damage inference is added. Reusing the existing bounded schedule and run artifacts keeps the capability aligned with Process dynamic runs.

## Removes or replaces

Replaces the implicit practice of reading a pressure or shear spike as a culture survival estimate, and replaces ad hoc notes about repeated passages with run-linked exposure records. It does not remove existing inventory actions, recurrence, or the pump-shear formula.

## What you will see

In Process, apri lo scenario e scegli le unità; nella pianificazione aggiungi un'esposizione periodica con durata e limite di ripetizioni.
Avvia la simulazione, poi apri i risultati e consulta la cronologia delle esposizioni per ogni unità e passaggio.
Accanto a pressione, taglio e luce vedi origine, impostazioni usate e limiti del calcolo; il danno resta non disponibile senza un modello valido.

## Code facts checked at `d4805cef18baa545aa4b1454924e38ec81f5da8d`

- `backend/app/modules/process_stack/dynamic_models.py::ScheduleEvent` has `every_s`, `count`, and `end_s`, bounded by `MAX_EVENTS`; its event types omit exposure.
- `backend/app/modules/process_stack/dynamic_models.py::Action` contains draw, separate, refill, dose, and inoculate inventory actions, with no pressure, shear, or light action.
- `backend/app/modules/process_stack/dynamic_engine.py::prepare` expands recurring schedule events, rejects over 1,000 expanded events, and orders them by time, declared order, and repeat index.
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

- Add one typed exposure event to Process schedules, targeted at a participating unit, with kind, native unit, finite magnitude, start, duration, and optional existing `every_s` plus `count` or `end_s`. The supported declarations are a pressure excursion in Pa relative to the unit's baseline, a nonnegative local shear stress in Pa, and a nonnegative incident PAR intensity in µmol/m²/s. The first slice records these as prescribed exposures; it does not silently alter hydraulics, PAR forcing, or culture kinetics. A pressure excursion is not a pressure drop or a shear stress.
- Record each expanded occurrence with unit, kind, start/end, repeat index, declared order, requested magnitude, native unit, and source. Define deterministic ordering and overlap reporting, including coincident events and events that end at the scenario boundary. Reject invalid duration, unit, magnitude, or expansion beyond the existing limits before the worker starts.
- Present a per-unit chronological history and scheduled occurrence count, and relate intervals to existing calculated series where a valid channel exists. A separately labeled circulation-passage estimate may use validated flow and volume. Preserve time resolution and distinguish a prescribed event from a calculated physical quantity; never substitute one for the other.
- Expose every supported native setting on the schedule/scenario UI for this capability: exposure kind, target, magnitude/unit, start, duration, recurrence interval/count/end, participating units, output cadence, relevant circulation and light inputs, and solver settings. Any setting an AI can propose must be editable by the user in the same form. Mark each setting `default`, `local model`, `chat`, or `user` as applicable; the run manifest must retain the exact resolved values, units, origin tags, pinned revision, and event expansion used, plus errors and logs. A user can edit a setting and rerun from the results path.
- Show calculated light exposure from the existing per-unit PAR/optics channels only where those channels and their provenance support it. Show scheduled occurrence count and exposure duration from schedule times and, where validated flow and volume exist, the corresponding circulation-passage estimate. Reuse an existing hydraulic correlation only within its validated input and flow regime, identifying the predicted wall or impeller shear separately from pressure drop. If required inputs or validation are absent, show unavailable with a reason.

Out of scope (binding non-goals):

- No second scheduler, unbounded repetition, equipment commands, telemetry claim, new solver dependency, or project-specific component logic.
- No automatic culture death, viability, yield penalty, pressure damage, shear threshold, or light injury calculation. The per-passage damage fraction in `passage_survival` is an input, not a threshold model; no default zero damage or inferred fraction is allowed. A future accepted model may add a separately qualified estimate with explicit parameters and evidence.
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

- The history must key by unit and occurrence, not by component type. A culture's repeated passages remain separate records, including repeated events at the same unit. Do not equate event count with actual hydraulic circulation count.
- A prescribed pressure/shear spike is an input or scenario annotation. Actual wall or impeller stress requires the corresponding geometry, fluid properties, flow regime, and a valid model; actual culture damage further requires an accepted damage relation. Display these three levels separately.
- Existing time-triggered recurrence and `MAX_EVENTS` remain the authority for expansion. Do not create a parallel repeat engine or bypass scenario duration and output limits.
- Use explicit null/unavailable and reason codes for unsupported calculations; never encode missing damage as zero or infer a safe outcome from missing data. Keep numeric series finite and define interval boundaries in the manifest if exposure history is stored outside numeric series.
- Run evidence must include exact settings and source tags even when defaults were resolved, plus the solver and model version, input digests, event order, errors, and logs. Source tags describe who set a value; they do not imply scientific validation.
- Editable native settings in this slice are the three declared exposure quantities and units, target, time and duration, existing recurrence fields, and the scenario's existing flow, volume-related, light, output, and solver inputs. The physical geometry and fluid-property settings of an existing hydraulic model remain editable at their owning Process unit when that model is used; the exposure editor must link to those settings and record their exact resolved values. A biological damage fraction or threshold is unavailable because no accepted relation maps the declared stress and culture to it; no hidden AI-selectable value may fill that gap.
- No schema migration is required unless implementation demonstrates a concrete query or retention need that run artifacts cannot meet. If a migration becomes necessary, follow `docs/MIGRATIONS.md` and the migration discipline gate.
- New UI controls must be reachable from Process through visible controls, and their native values must remain editable after a run for rerun.

## Acceptance criteria

1. A user can save one exposure event on any participating culture unit, repeat it with `every_s` and a finite `count` or `end_s`, start a run, and see each occurrence in a per-unit history with its exact time, duration, kind, unit, magnitude, source, and repeat identity.
2. Invalid target, unsupported units, nonfinite or invalid magnitude/duration, occurrence outside the scenario, and expanded schedules over 1,000 are refused before execution with specific errors. Existing inventory actions and Studio compiled schedules retain their behavior.
3. Results distinguish prescribed pressure/shear/light events from calculated light or hydraulic quantities. Unsupported stress and biological damage show unavailable or a stated explicit bound with a reason. Pressure drop is never displayed as wall shear; no missing damage value appears as zero.
4. The visible editor and run results expose all supported settings, exact run-time resolved values, units, default/local model/chat/user source tags, pinned input identity, errors, and logs. Editing a setting and rerunning yields a new pinned run and history; the prior run remains readable.
5. Multi-unit and repeated-passage runs retain separate, deterministically ordered histories. Coincident and overlapping intervals have explicit semantics and do not duplicate or silently merge occurrences.
6. A public, generic validation case exercises two units and multiple passages, checks event expansion and history against hand-calculated times and durations, and verifies that a pressure spike does not produce a damage estimate. Its expected values are sourced and stated, not invented from implementation output.
7. An AI browser walk from `/` reaches schedule editing, runs the public validation case, opens results, and verifies the three Italian lines above with evidence before maintainer review.

## Required tests

- Offline model/engine tests for recurrence boundaries, order, limits, target and native-unit refusal, multi-unit histories, overlap semantics, and existing inventory-action regression.
- Offline artifact/API tests for exact resolved settings and source tags, pinned run identity, unavailable reasons, and historical results after an edited rerun.
- Frontend source-pattern tests for the new controls and result labels, plus one browser walk over the changed screens using a temporary data-root copy and proof port.
- One public validation fixture with generic unit tags and explicit hand-worked schedule expectations; a separate negative case must show a pressure event with no inferred wall shear or culture damage.

## Definition of done

This document remains `draft` for coordinator review and the direction check. Implementation begins only after the coordinator accepts the contract, updates the registry, and obtains the required direction response. Then the applicable test, CI, review, and browser-walk gates in `AGENTS.md` and `docs/PROCESS.md` apply.
