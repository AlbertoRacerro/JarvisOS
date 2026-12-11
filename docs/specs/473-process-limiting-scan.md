# 473 — Process limiting-factor scan: quick bounds on every draft revision

Status: in_review
Depends on: none

## Goal

Every Process draft revision gets a deterministic quick-bounds scan that says which constraint binds and by how much,
before any detailed run. The first two checks are the tube questions engineers ask first: the tube length against the
longest length allowed by the dissolved-oxygen limit, and the tube pressure drop against the head available, with the
length that head allows. Each check reports the actual value, the allowed limit, the utilisation and where every input
came from. A missing input makes the check `missing` with the input named, never a pass. The scan is a small registry
of checks over one result shape, so later checks (carbon, heat, light, material per footprint, run-derived rates, pump
curves) plug in without changing the view.

## Why

In design conversations the decisive number was almost always a quick balance, and it often came up late, only when
someone thought to compute it. The balances already exist as screening functions (axial oxygen, the PBR unit's
screening hydraulics), but nothing runs them on the draft the engineer is editing, and nothing ranks them. This slice
connects them to the draft and shows the binding one first.

## Removes or replaces

Nothing. The degrees-of-freedom panel and the run-based limiting-factor map (growth limitation inside a finished
dynamic run) stay; this scan works on the draft before or between runs.

## What you will see

In Process, accanto al pannello dei gradi di libertà, un riquadro "Vincoli" mostra per ogni unità di coltura a tubi la lunghezza del tubo contro la lunghezza massima prima del limite di ossigeno, e la perdita di carico contro la prevalenza disponibile, con la lunghezza che quella prevalenza consente.
Il vincolo più stringente sta in cima, con il margine in percento; un dato mancante appare come "manca" con il nome del dato, mai come rispettato.
Ogni numero dice da dove viene (bozza, scheda del modello biologico, ipotesi scritta da me) e il riquadro si aggiorna da solo a ogni modifica della bozza.

## Code facts checked at `7b9c8d32` (re-checked at `fe460d2b`)

- `backend/app/modules/photobioreactor/axial_oxygen.py::max_run_length` gives the plug-flow length at which dissolved oxygen reaches a limit (Molina Grima et al. 2001 form when wall transfer is zero); `backend/app/modules/process_stack/oxygen_tube.py::TubeOxygenBuildupEvaluator` is the registered screening card for the same balance.
- `backend/app/modules/process_stack/pbr_unit.py::hydraulics` computes the screening tube pressure drop and pumping power from the `PhotobioreactorT1` parameters (diameter, length, velocity, baffle friction multiplier) and water properties; finished runs report `pressure_drop` and `pumping_power`.
- `backend/app/modules/process_stack/pbr_unit.py::build_growth` takes `oxygen_yield` (kg O₂ per kg biomass) from the pinned card's biomass stoichiometry or its `oxygen_yield` value; `backend/app/modules/process_stack/pbr_unit.py::_resolve` refuses with `PBR_REQUIRES_MODEL_CARD` when the unit has no pinned card. The draft's `oxygen_saturation` is a mass concentration (kg/m³).
- `backend/app/modules/process_stack/pbr_unit.py::hydraulics` needs `temperature_mean`, `liquid_velocity`, `tube_inner_diameter`, `tube_length` and `baffle_friction_multiplier`, calls CoolProp for water properties, may return no pressure drop in the transitional regime, may raise `PbrFailure`, and follows the unit's CFD reduced-model pin when one is set. Tubes are parallel at the same velocity, so `tube_count` does not enter the per-tube pressure drop.
- Runs report 24-hour means (`backend/app/modules/process_stack/pbr_unit.py`, means of the final orbit over 24 h), which understate the daytime oxygen production that sets tube length; this slice therefore does not use run values.
- `backend/app/modules/process_stack/draft_models.py` declares `PhotobioreactorT1` (tube_inner_diameter, tube_length, tube_count, liquid_velocity, oxygen_saturation, …) and `Pump` (pressure_increase, efficiency).
- `backend/app/modules/process_stack/draft.py` stores a draft as a canonical JSON document whose digest is a sha256 of its canonical form, with immutable revisions under the data root; `backend/app/modules/process_stack/draft.py::results_state` decides whether runs are current from process fingerprints that read the draft objects only.
- `backend/app/modules/process_stack/dof_report.py::dof_report` is the analogous read-only per-draft report, served by `backend/app/modules/process_stack/draft_routes.py::dof` and shown by `frontend/src/components/process/DofPanel.tsx`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` exposes read-only Process views (for example `balance_closure`) through `_ALLOWED_VIEWS_ORDER` and a per-view argument table.

## Scope

In scope:

- **Check registry and result shape.** A pure module with a registry of checks. Each check declares the unit types it
  applies to and returns, per unit, `{check, unit_id, quantity, value, limit, unit, utilisation, margin, verdict,
  inputs, derived, reason}`. `value` is always the actual quantity and `limit` the allowed one; `utilisation` is
  `value / limit`, `margin` is `1 − utilisation`. `verdict` is `ok` when `value ≤ limit`, `exceeded` when
  `value > limit`, `missing` otherwise. `inputs` lists each input with its value, unit and source: `draft` (a unit
  parameter of this revision), `model_card` (the unit's pinned card, with id and revision) or `assumption` (a scan
  setting). `derived` holds informational numbers that are not ranked. A check with any input missing is `missing`
  with the missing input names in `reason` and no value; a check whose function refuses or fails is `missing` with the
  refusal code and message. The API values (`ok`, `exceeded`, `missing`, source names) are stable English strings;
  the panel shows Italian labels for them.
- **Ranking.** Computed checks are listed by utilisation, highest first, ties in registry order; the first is
  `binding`. `missing` checks follow and are never binding. With nothing computed no check is binding.
- **Units.** Every check is computed in SI mass units: lengths in m, concentrations in kg/m³, rates in kg/(m³·s),
  pressures in Pa. Scan settings carry an explicit unit from an allowed list per setting and are converted on read
  with the existing process unit handling.
- **First checks**, for each `PhotobioreactorT1` unit:
  1. `oxygen_length`: `value` = `tube_length`, `limit` = `max_run_length(c_in, c_out, u, R)` with no wall transfer,
     where `u` = `liquid_velocity`, `c_in` = `inlet_oxygen_fraction × oxygen_saturation`,
     `c_out` = `oxygen_limit_fraction × oxygen_saturation`, and
     `R` = `peak_volumetric_productivity [kg/(m³·d)] ÷ 86400 × Y_O2`, so `limit` = `u·(f_lim − f_in)·c_sat / R`.
     `Y_O2` is the pinned card's oxygen yield, resolved as the PBR unit does; no pin gives `missing: model_card`.
     The productivity is a typed assumption labelled as the daytime peak rate; run values are not used in this slice.
  2. `loop_head`: `value` = the per-tube screening pressure drop from one `hydraulics` call for the unit's parameters
     (and its CFD reduced-model pin when set, with that model's validity notes passed through), `limit` = the typed
     `available_head`, meaning the pressure the circulation pump can deliver across the tubes. `derived` holds
     `allowed_length` = `tube_length × available_head ÷ pressure_drop`, valid because the pressure drop is linear in
     length at fixed diameter, velocity, temperature and friction factor; it is shown next to `oxygen_length` and is not
     ranked, since its utilisation equals the head check's. A transitional-regime result without pressure drop, a
     `PbrFailure` or a CoolProp failure gives `missing` with the reason.
- **Scan settings** are a new optional top-level draft key `scan_settings`, set by a new typed patch op added to the draft
  op union, holding per-unit (by unit id) or draft-wide `inlet_oxygen_fraction`, `oxygen_limit_fraction`,
  `peak_volumetric_productivity` and `available_head`, each a finite number with its unit; a per-unit value wins over
  the draft-wide one. Validation: fractions not negative (a limit above saturation is allowed) with the effective limit above the effective inlet for every affected unit, productivity and head positive, unit
  from the allowed list, unit ids must exist. None has a default. The op never writes an empty object and removes the
  key when the last setting is cleared; `empty_document`, the content projection defaults and `COMPILER_VERSION` are
  unchanged, so an existing draft keeps its digest. A settings edit creates a new revision but does not change process
  fingerprints, so existing runs stay current. Fork and restore carry the key like any other document content. Scan
  settings are user edits, not assistant proposals, in this slice.
- **Automatic.** The scan is computed on read for a given draft revision, with no stored state and no job, within the
  existing `hydraulics` deadline; the Process editor fetches it for the current revision, so it refreshes on every
  edit. A route under the existing draft routes serves it, and the assistant read tool exposes it as a new `process`
  view (added to the allowed views and the argument table with `workspace_id` and `draft_id`) from the same function.
- **View.** A "Vincoli" panel next to the degrees-of-freedom panel: one row per check, binding first, with value, limit,
  utilisation as a bar and percent margin, verdict, the derived allowed length, and the inputs with their source
  chips. Scan settings are edited in the same panel; each missing input links to where it is set (unit parameter,
  Biology card pin, or scan setting).

Out of scope (binding non-goals):

- Carbon balance, heat balance, light, material per footprint and further unit types (follow-on checks on the same
  registry).
- Production rates taken from runs (needs a daytime-peak output, follow-on), pump curves or pump units as the head
  source, loop topology, series arrangements, and minor losses beyond the existing baffle friction multiplier.
- Organism tolerance limits as the oxygen limit (spec 471 owns those; a follow-on reads them when present).
- Any default limit, fraction, productivity or head.
- Running a solver, a CFD case or a dynamic run from the scan.
- A SQL table or migration.

## Files likely touched

- New `backend/app/modules/process_stack/quick_bounds.py` (registry, checks, scan) and its offline tests
- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py` (scan-settings op
  and validation), `backend/app/modules/process_stack/draft_routes.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` (new view)
- New panel under `frontend/src/components/process/` with its `.mjs` test (added to the `build` chain), the Process
  editor page
- `frontend/src/api/generated` regenerated through `scripts/generate_frontend_contracts.py`; `docs/MODULES.md`
  regenerated through `scripts/gen_modules.py` if module entrypoints change

## Design constraints

- Deterministic code computes every value, utilisation, verdict and order; no model output changes them.
- A missing, refused or failed input is never `ok`.
- Every number in the result carries its source.
- Existing functions (`max_run_length`, `hydraulics`, the card resolution) are called, not reimplemented.

## Acceptance criteria

1. With u = 0.5 m/s, c_sat = 0.008 kg/m³, inlet fraction 1.0, limit fraction 3.0, peak productivity 1.2 kg/(m³·d) and
   Y_O2 = 1.4, `oxygen_length.limit` equals u·(3.0 − 1.0)·c_sat ÷ (1.2 ÷ 86400 × 1.4) ≈ 411.4 m within 1e-9 relative,
   and equals `max_run_length` for the same inputs; the verdict is `exceeded` only when `tube_length` > that length.
2. A unit without a pinned card gives `oxygen_length` `missing` naming `model_card`; a missing scan setting gives
   `missing` naming that setting.
3. `loop_head.value` equals the `hydraulics` pressure drop for the same parameters, `limit` equals the typed head,
   `derived.allowed_length` equals `tube_length × head ÷ pressure_drop` within 1e-9 relative, and a transitional or
   failed `hydraulics` result gives `missing` with its reason.
4. Computed checks are ordered by utilisation with ties in registry order; the first is `binding`; `missing` checks
   follow and are never binding.
5. A draft without scan settings keeps its document digest; setting one creates a new revision that leaves existing
   runs current; clearing the last one removes the key.
6. The assistant read view returns the same result as the route for the same revision.
7. From a clean browser profile at `/`, visible controls lead to a Process draft with a photobioreactor; the walk sets
   scan settings, sees the binding check at the top with its margin and a `missing` check naming its input, and
   records evidence.

## Required tests

- Offline backend tests for acceptance criteria 1–6, including per-unit over draft-wide settings, unit conversion of
  settings, validation refusals and the ranking tie.
- Frontend `.mjs` test for the panel labels, verdicts and source chips.
- The `e2e/` browser walk for the new panel, with its evidence directory, before maintainer review.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; exact-head CI and the browser walk pass; a
severe diff review is addressed; the registry row is updated and the follow-on checks (carbon, heat, light, material per
footprint, run-derived peak rates, pump head, organism tolerance limits) are reported.
