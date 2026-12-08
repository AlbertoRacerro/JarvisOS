# 473 — Process limiting-factor scan: quick bounds on every draft revision

Status: draft
Depends on: none

## Goal

Every Process draft revision gets a deterministic quick-bounds scan that says which constraint binds and by how much,
before any detailed run. The first checks are the tube questions engineers ask first: the longest tube allowed by the
dissolved-oxygen limit, the head the loop needs against the head available, and the tube length the available head allows. Each
check reports its value, its limit, the utilisation (value ÷ limit) and where every input came from. A missing input
makes the check `missing` with the input named, never a pass. The scan is a small registry of checks over a common
result shape, so later checks (carbon balance, heat, light, material per footprint) plug in without changing the view.

## Why

In design conversations the decisive number was almost always a quick balance, and it often came up late, only when
someone thought to compute it. The balances already exist as screening evaluators and pure functions (axial oxygen,
pipe pressure drop, the PBR unit's screening hydraulics), but nothing runs them on the draft the engineer is editing,
and nothing ranks them. This slice connects them to the draft and shows the binding one first.

## Removes or replaces

Nothing. The degrees-of-freedom panel and the run-based limiting-factor map (growth limitation inside a finished
dynamic run) stay; this scan works on the draft before or between runs.

## What you will see

In Process, accanto al pannello dei gradi di libertà, un riquadro "Vincoli" mostra per ogni fotobioreattore la lunghezza massima del tubo prima del limite di ossigeno, la prevalenza richiesta contro quella disponibile e la lunghezza che la prevalenza consente.
Il vincolo più stringente sta in cima, con il margine in percento; un dato mancante appare come "manca" con il nome del dato, mai come rispettato.
Ogni numero dice da dove viene (bozza, ultimo run, ipotesi scritta da me) e il riquadro si aggiorna da solo a ogni modifica della bozza.

## Code facts checked at `7b9c8d32`

- `backend/app/modules/photobioreactor/axial_oxygen.py::max_run_length` gives the plug-flow length at which dissolved oxygen reaches a limit (Molina Grima et al. 2001 form when wall transfer is zero); `backend/app/modules/process_stack/oxygen_tube.py::TubeOxygenBuildupEvaluator` is the registered screening card for the same balance.
- `backend/app/modules/process_stack/pbr_unit.py::hydraulics` computes the screening tube pressure drop and pumping power from the `PhotobioreactorT1` parameters (diameter, length, velocity, baffle friction multiplier) and water properties; finished runs report `pressure_drop` and `pumping_power`.
- `backend/app/modules/process_stack/pbr_unit.py::growth_stoichiometric_rates` gives the oxygen generation rate from the card's `oxygen_yield`; finished runs report `net_biomass_production`, `volume_m3` and `oxygen_saturation_ratio_max`.
- `backend/app/modules/process_stack/draft_models.py` declares `PhotobioreactorT1` (tube_inner_diameter, tube_length, tube_count, liquid_velocity, oxygen_saturation, …) and `Pump` (pressure_increase, efficiency).
- `backend/app/modules/process_stack/draft.py` stores a draft as a canonical JSON document with immutable revisions under the data root; `backend/app/modules/process_stack/draft.py::list_runs` lists a draft's runs.
- `backend/app/modules/process_stack/dof_report.py::dof_report` is the analogous read-only per-draft report, served by `backend/app/modules/process_stack/draft_routes.py::dof` and shown by `frontend/src/components/process/DofPanel.tsx`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` exposes read-only Process views (for example `balance_closure`) to the assistant.

## Scope

In scope:

- **Check registry and result shape.** A pure module with a registry of checks. Each check declares the unit types it
  applies to and returns, per unit, `{check, unit_id, quantity, value, limit, unit, utilisation, margin, verdict,
  inputs, reason}`. `utilisation` is `value / limit` for "must stay below" checks and `limit / value` for "must reach"
  checks, so above 1 always means violated. `margin` is `1 − utilisation`. `verdict` is `ok` (utilisation < 1),
  `exceeded` (≥ 1) or `missing`. `inputs` lists each input with its value, unit and source: `draft` (a parameter or
  stream value of this revision), `run` (the latest succeeded run of this exact revision, with its run id) or
  `assumption` (a scan setting typed by the user). A check with any input missing is `missing` with the missing input
  names and no value; a check whose function refuses its inputs is `missing` with the refusal reason.
- **Ranking.** The scan lists computed checks by utilisation, highest first, and marks the first one as `binding`;
  `missing` checks follow, never ranked above a computed one. When nothing is computed no check is binding.
- **First checks**, for each `PhotobioreactorT1` unit:
  1. `oxygen_length`: the longest tube before dissolved oxygen reaches the limit, from `max_run_length` with no wall
     transfer, compared with the unit's `tube_length` (must stay below). Inputs: velocity and saturation from the
     draft; inlet oxygen fraction and the oxygen limit fraction from scan settings; volumetric oxygen production from
     the latest run of this revision (net biomass production × card oxygen yield ÷ liquid volume) or, when there is
     none, from a typed volumetric productivity assumption × card oxygen yield.
  2. `loop_head`: the screening pressure drop of the unit's tubes from `hydraulics`, compared with the available head
     (must stay below). The available head is the `pressure_increase` of a `Pump` whose outlet stream connects
     directly to the unit's inlet; otherwise a typed available-head assumption; otherwise `missing`.
  3. `head_length`: the tube length at which the screening pressure drop equals the available head (pressure drop is
     linear in length at fixed diameter, velocity and friction factor), compared with `tube_length` (must stay below),
     shown next to `oxygen_length` so the shorter of the two is visible.
- **Scan settings** are a new optional draft object, set by a new typed patch op, holding per-unit or draft-wide
  `inlet_oxygen_fraction`, `oxygen_limit_fraction`, `volumetric_productivity` and `available_head`, each with its unit.
  None has a default. Changing them creates a new draft revision like any other edit. A draft without the object reads
  and digests exactly as before.
- **Automatic.** The scan is computed on read for a given draft revision, with no stored state and no job; the Process
  editor fetches it for the current revision, so it refreshes on every edit. A route under the existing draft routes
  serves it, and the assistant read tool exposes it as a view from the same function.
- **View.** A "Vincoli" panel next to the degrees-of-freedom panel: one row per check, binding first, with value, limit,
  utilisation as a bar and percent margin, verdict, and the inputs with their source chips. Scan settings are edited in
  the same panel; each missing input links to where it is set (unit parameter, scan setting, or "run the draft").

Out of scope (binding non-goals):

- Carbon balance, heat balance, light, material per footprint and further unit types (follow-on checks on the same
  registry).
- Loop topology beyond a pump directly feeding the unit, series or parallel arrangements of several units, and
  minor losses other than the existing baffle friction multiplier.
- Organism tolerance limits as the oxygen limit (spec 471 owns those; a follow-on reads them when present).
- Any default limit, fraction, productivity or head.
- Running a solver, a CFD case or a dynamic run from the scan.
- A SQL table or migration.

## Files likely touched

- New `backend/app/modules/process_stack/quick_bounds.py` (registry, checks, scan), its offline tests
- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py` (scan-settings op
  and validation), `backend/app/modules/process_stack/draft_routes.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` (new view)
- New `frontend/src/components/process/` panel and its `.mjs` test (added to the `build` chain), the Process editor page
- `frontend/src/api/generated` regenerated only through `scripts/generate_frontend_contracts.py`

## Design constraints

- Deterministic code computes every value, utilisation, verdict and order; no model output changes them.
- A missing or refused input is never `ok`.
- Run values are used only from a succeeded run of the exact revision being scanned; an older revision's run is not used.
- Every number in the result carries its source.
- Existing evaluators and functions are called, not reimplemented.

## Acceptance criteria

1. For a `PhotobioreactorT1` unit with velocity, saturation, inlet and limit fractions and a typed productivity, the
   `oxygen_length` value equals `max_run_length` for the same inputs, and the verdict is `exceeded` exactly when
   `tube_length` ≥ that length.
2. With a succeeded run of the same revision, the oxygen production comes from the run (source `run` with run id), and
   a run of an earlier revision is ignored.
3. `loop_head` uses the `pressure_increase` of a pump feeding the unit directly, otherwise the typed head, otherwise is
   `missing` naming `available_head`.
4. `head_length` scales the screening pressure drop linearly to the available head and is compared with `tube_length`.
5. A check with any missing input is `missing` with the input names, carries no value, and is listed after every
   computed check; the computed check with the highest utilisation is `binding`.
6. A draft without scan settings keeps its document digest; setting them creates a new revision and the scan of that
   revision reflects them.
7. The assistant read view returns the same result as the route for the same revision.
8. From a clean browser profile at `/`, visible controls lead to a Process draft with a photobioreactor; the walk sets a
   scan setting, sees the binding check move to the top with its margin and a `missing` check naming its input, and
   records evidence.

## Required tests

- Offline backend tests for acceptance criteria 1–7, using textbook values, including the run-revision rule, the pump
  lookup, the refusal path and ranking ties (equal utilisation keeps the registry order).
- Frontend `.mjs` test for the panel labels, verdicts and source chips.
- The `e2e/` browser walk for the new panel, with its evidence directory, before maintainer review.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; exact-head CI and the browser walk pass; a
severe diff review is addressed; the registry row is updated and the follow-on checks (carbon, heat, light, material per
footprint, organism tolerance limits) are reported.
