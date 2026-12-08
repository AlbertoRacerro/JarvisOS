# 471 — Organism tolerance entries with range and reliability, first consumer dissolved oxygen

Status: draft
Depends on: none

## Goal

A biological parameter set in the Biology model library can hold **tolerance entries** for the organism (upper
dissolved-oxygen limit, wall shear stress limit, pH range, salinity range), each as a single value or a low–high
range with its source, a reliability tier and the conditions under which it was measured. A dynamic Process run whose
culture unit pins a model card compares that unit's dissolved-oxygen series with the pinned set's oxygen tolerance and
reports `within`, `exceeded`, `range-dependent` (the verdict differs between the low and high end of the range) or
`tolerance missing`. A missing tolerance is never shown as a pass. This is the first slice of a generic parameter-card
family; materials, components and the search request triggered by a missing card are follow-on work.

## Why

Organism tolerances decide many design questions (how long a tube can be before oxygen accumulates too far, how much
shear a pump or insert may impose, which pH and salinity a dosing strategy must hold). Today the library holds only the
growth-form symbols, so a tolerance either lives in a user's head or is typed into each calculation separately, with
no source or reliability. Connecting one tolerance to an existing run output proves the path end to end without a new
store, and the result family it uses (per-unit dissolved oxygen in every dynamic run) is already present.

## Removes or replaces

Replaces the practice of supplying an oxygen or shear limit by hand per calculation without a recorded source; the
existing per-evaluation inputs (for example the wall oxygen card's `max_saturation_fraction`) stay as they are in this
slice. Nothing is deleted.

## What you will see

In Process → Biologia, nel set di parametri dell'organismo aggiungo i limiti di tolleranza (ossigeno disciolto, taglio, pH, salinità) come valore o intervallo, con fonte e affidabilità.
Dopo un run dinamico vedo per ogni unità di coltura se l'ossigeno disciolto resta entro il limite, lo supera, dipende dall'estremo dell'intervallo, oppure se il limite manca.
Un limite mancante appare come "manca", mai come "ok", e posso aggiungerlo e rieseguire.

## Code facts checked at `6ae2e544`

- `backend/app/modules/bio_models/service.py::edit_set_value` accepts only symbols declared by a growth form (`_SYMBOL_UNITS` and indexed nutrient symbols) and stores one canonical point value with unit, `basis_ref`, species, strain, conditions and `validity_range`; it has no range value and no reliability tier.
- `backend/app/modules/bio_models/service.py::verify_value` and `backend/app/modules/bio_models/service.py::review_value` move a value from `candidate` to `source_verified` (exact literature record comparison) and then to `expert_reviewed`.
- `backend/app/modules/bio_models/service.py::duplicate_set` resets copied values to `candidate`.
- `backend/app/modules/bio_models/service.py::resolve_growth_model` resolves an immutable card pin to the exact parameter-set revision and digest and returns its parameters; `backend/app/modules/bio_models/service.py::pbr_model_findings` reports candidate symbols as information.
- `backend/app/modules/process_stack/dynamic_engine.py::_result_series` emits per-unit culture series including dissolved oxygen (`O2`) for `PhotobioreactorT1` units in SI mass concentration.
- `backend/app/modules/process_stack/dynamic_engine.py::_manifest` records each culture unit's pinned `card_revision`, and the card revision fixes its parameter-set revision through `backend/app/modules/bio_models/service.py::resolve_growth_model`.
- `backend/app/modules/process_stack/results_view.py::missing` represents an absent value in the Process results view.
- `backend/app/modules/process_stack/wall_oxygen.py::WallOxygenTransferEvaluator` takes `max_saturation_fraction` as a per-evaluation input, not from an organism record.
- `backend/app/modules/photobioreactor/axial_oxygen.py::max_run_length` and `backend/app/modules/photobioreactor/centrifugal_pump_shear.py::passage_survival` need an oxygen limit or a per-passage damage input respectively and have no product caller.
- `frontend/src/components/process/BiologyModelLibrary.tsx` is the parameter-set editor; `frontend/src/components/dynamic/RunResultsView.tsx::RunResultsView` is the dynamic run results surface.

## Scope

In scope:

- A small declared catalogue of tolerance symbols, separate from growth-form symbols, each with a canonical unit and
  physical domain: dissolved oxygen upper limit as a mass concentration (canonical kg/m³, the unit of the dynamic `O2`
  series; any mass-concentration unit such as mg/L is accepted and converted), wall shear stress limit (Pa), pH low and
  high, salinity low and high. Entry as % of air saturation or in molar units is not offered in this slice, because
  its conversion needs temperature, salinity or molar mass that the entry would have to carry. The catalogue is data in one place, so later tolerances (temperature survival, light) are added there.
- Each tolerance entry stores either a point value or a `low`/`high` range in the canonical unit, the source
  (`basis_ref` as today, or a free-text source when no literature record exists), the conditions of the measurement,
  species and strain, and a **reliability tier**: `measured`, `literature_full_text`, `read_from_graph`,
  `abstract_only`, `company_claim`, `assistant_estimate`, `user_decided`. The tier is required and editable by the user.
  The existing `candidate` → `source_verified` → `expert_reviewed` states apply unchanged; a `read_from_graph` or
  `abstract_only` entry can be source-verified only against the record it cites.
- Tolerance entries live in the existing revisioned parameter-set document and follow its revision, digest,
  duplicate and history rules. Growth-model resolution ignores them; adding one creates a new set revision, so a card
  pinned to an older revision keeps reading the older tolerances.
- After a dynamic run, for each `PhotobioreactorT1` unit with a pinned card, compare its whole `O2` series with the
  pinned set's oxygen tolerance and record the verdict in the run result: the maximum value and its time, the limit with
  its tier and source, and the fraction of simulated time above the limit. With a range, evaluate both ends and report
  `range-dependent` when they differ. With no tolerance, report `tolerance missing` with the action to add it.
- Show tolerance entries in the Biology library editor (add, edit, range or point, tier, source, conditions) and the
  per-unit oxygen verdict in the dynamic run results, next to the oxygen series, with the tier visible.

Out of scope (binding non-goals):

- Material and component cards, and any shear, pH or salinity comparison against run outputs (the entries are stored and
  shown, but no consumer is added for them in this slice).
- Starting a search job when a tolerance is missing (depends on spec 467) and computing bounds from similar entries.
- Any culture damage, viability or growth penalty derived from a tolerance; changing growth kinetics or the solver.
- Default tolerance values, or seeding values for any organism. The core ships no organism data.
- Using a tolerance in steady Process results, CFD, Studies or the axial oxygen length calculation.
- A new store, table or migration.

## Files likely touched

- `backend/app/modules/bio_models/service.py`, `backend/app/modules/bio_models/models.py`,
  `backend/app/modules/bio_models/routes.py`
- `backend/app/modules/process_stack/dynamic_engine.py` or a small sibling module for the comparison
- `frontend/src/api/bioModels.ts`, `frontend/src/components/process/BiologyModelLibrary.tsx`,
  `frontend/src/components/dynamic/RunResultsView.tsx`
- `backend/tests/` tests for bio models and dynamic results; relevant `frontend/tests/*.mjs`
- `frontend/src/api/generated` regenerated only through `scripts/generate_frontend_contracts.py`

## Design constraints

- Tolerance symbols never enter `resolve_growth_model` parameters or any growth form; a growth symbol cannot be stored
  as a tolerance and the reverse.
- The verdict reads the tolerance from the exact parameter-set revision pinned by the run's card, never from the
  library head. Changing the library after a run does not change that run's verdict.
- A missing tolerance, a unit that does not convert to the series unit or a
  missing oxygen series gives `tolerance missing` or `not evaluated` with the reason; never `within`.
- The comparison is deterministic code. A model may propose an entry in chat only through the existing write paths and
  it lands as `candidate` with tier `assistant_estimate` unless the user changes it.
- Every field the comparison uses (limit, unit, tier, source, conditions) is visible and editable by the user in the
  Biology library; the run result shows the exact values used.
- No organism-specific text, names or numbers in code, tests or fixtures; tests use generic names.

## Acceptance criteria

1. A user can add, edit and remove a point or range tolerance entry for each catalogue symbol; invalid units, a low
   above high, a missing tier or a growth symbol used as a tolerance are refused with a clear message.
2. Adding a tolerance creates a new set revision; a card pinned to an earlier revision resolves the same growth
   parameters as before and a run using it reports the tolerances of that earlier revision.
3. A dynamic run with a pinned card and an oxygen tolerance reports, per culture unit, `within` or `exceeded` with the
   maximum oxygen, its time, the fraction of time above the limit, and the limit's tier and source.
4. A range tolerance whose ends give different verdicts reports `range-dependent` with both comparisons.
5. A run with no oxygen tolerance reports `tolerance missing` for each culture unit and shows no pass label.
6. Duplicating a set copies tolerance entries as `candidate`, as for other values.
7. From a clean browser profile at `/`, visible controls lead to the Biology library tolerance editor and to the oxygen
   verdict of a finished dynamic run; the browser walk covers the three Italian lines above and records evidence.

## Required tests

- Offline backend tests for tolerance validation, revisioning, duplication, pinning isolation from growth parameters,
  and each verdict (`within`, `exceeded`, `range-dependent`, `tolerance missing`, `not evaluated`), using a synthetic
  oxygen series and generic set names.
- Frontend `.mjs` tests for the editor fields (tier, range or point, source) and the verdict labels, including that a
  missing tolerance never renders a pass label.
- The `e2e/` browser walk for the changed surfaces, with its evidence directory, before maintainer review.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; exact-head CI and the browser walk pass; a
severe diff review is addressed; the registry row is updated and the remaining parameter-card slices (materials,
components, missing-card search, bounds from similar entries, shear/pH/salinity consumers) are reported.
