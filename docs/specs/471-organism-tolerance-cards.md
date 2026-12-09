# 471 — Organism tolerance entries with range and reliability, first consumer dissolved oxygen

Status: planned
Depends on: none

## Maintainer direction (2026-12-09)

The maintainer replaced this organism-only contract with one generic capability: an optional lower and upper
limit on any quantity of any unit, material, stream or card (for example material temperature, pressure, dissolved
oxygen, shear, pH, salinity). Limits are empty by default; a result outside a set limit gives a warning. For organism
cards, where limits are always expected, a missing limit gives a red "limit not entered: tolerance not checked"
warning and the run still continues. It reuses the existing `bio_models` validity-range and out-of-range patterns; no
parallel mechanism. Back to `planned` for a rewrite under that scope (the identity may be renamed in the rewrite).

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
- `backend/app/modules/bio_models/service.py::create_card` copies the set's revision and digest into the card; `backend/app/modules/bio_models/service.py::_get_set_revision` reads one exact set revision.
- `backend/app/modules/process_stack/dynamic_engine.py::prepare` resolves each culture unit's card into `unit["model"]` and builds the snapshot; its `snapshot_digest` excludes the `units` list, so card identity is carried by `card_refs` instead.
- `backend/app/modules/process_stack/dynamic_jobs.py::start` runs `prepare` synchronously, writes the snapshot to the job input and records `identity.card_refs` (card id, revision, digest and parameter-set digest per unit); `backend/app/modules/process_stack/dynamic_jobs.py::read_manifest` is the dynamic results read path.
- `backend/app/modules/bio_models/service.py::_decorate_staleness` and `backend/app/modules/bio_models/service.py::_reset_stale_values` walk only `values`.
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
  The tier is independent of the review state. The existing `candidate` → `source_verified` → `expert_reviewed`
  states apply with the existing rules: verification needs an exact literature `basis_ref` whatever the tier, so an
  entry with only a free-text source stays `candidate` and verification is refused with that reason.
- Tolerance entries live in the existing revisioned parameter-set document under their own key (`tolerances`), never in
  `values`, so growth resolution, its parameters and its candidate-symbol findings are unchanged. The key is part of the
  revision digest and follows the set's revision, duplicate and history rules; a set document without the key reads as
  having no tolerances (no migration: the sets are JSON revision files). Adding a tolerance creates a new set revision.
- **Tolerance pin.** In `prepare`, once per run start, for each `PhotobioreactorT1` unit with a pinned card, the card's
  parameter set id with its **current head** revision and digest is read and stored on the snapshot unit beside
  `unit["model"]`. `dynamic_jobs.start` adds it to that unit's `identity.card_refs`, and `_manifest` only copies it
  (`tolerance_set_id`, `tolerance_set_revision`, `tolerance_set_digest`). Like the card refs it stays outside
  `snapshot_digest`. Reading the head never fails the run: if it cannot be read, the pin records the failure reason,
  which later becomes `not evaluated`. A head without a `tolerances` key is the normal empty case. This is
  separate from the growth pin, which stays the card's own set revision. So a user who adds a tolerance and reruns gets a
  verdict without re-pinning the card, and an earlier run keeps the tolerances it was run with. The results show both
  revisions when they differ.
- **Verdict**, derived on read by a small sibling module in `process_stack` from the stored `{tag}_O2` series and the
  tolerance pin, and returned on the dynamic results read path (`dynamic_jobs.read_manifest` and its route). The
  tolerances come from the pinned revision's own document through `_get_set_revision` with its digest checked, never from
  the decorated head; no verdict is stored, so a library change after the run cannot alter it. Rules:
  - The series is taken in row order, including rows before and after an event at the same time. The maximum and its
    time come from all rows. The time above the limit is integrated over the piecewise-linear series between
    consecutive rows, with zero-length intervals contributing nothing; the fraction divides by the run duration.
  - A value is above the limit when strictly greater than it.
  - A point value is a range with `low` = `high`. Each end is compared: `within` when the maximum does not exceed
    either end, `exceeded` when it exceeds both, `range-dependent` when it exceeds `low` but not `high`. The payload
    reports maximum, time of maximum, and per end the limit and fraction of time above it, plus tier, source and
    the stored review `state` of the pinned document; a live source-change flag, if shown, is a separate labelled field.
  - `tolerance missing`: the pinned set revision has no oxygen tolerance; the action text says to add it in the Biology
    library and rerun.
  - `not evaluated`, with the reason: no `O2` series, no pinned card, a run that predates tolerance pins, or a pinned
    set revision that cannot be read or fails its digest.
- Tolerance entries with a `basis_ref` get the same source-change handling as values: `_decorate_staleness`,
  `_reset_stale_values` and `_undecorated` are extended to the `tolerances` key, so a changed source shows and resets
  them like values and the decoration never enters a committed document or its digest.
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
- `backend/app/modules/process_stack/dynamic_engine.py` (tolerance pin in the manifest only) and a new sibling
  module in `backend/app/modules/process_stack/` for the verdict; `backend/app/modules/process_stack/dynamic_jobs.py`
  and the dynamic results route
- `frontend/src/api/bioModels.ts`, `frontend/src/components/process/BiologyModelLibrary.tsx`,
  `frontend/src/components/dynamic/RunResultsView.tsx`
- `backend/tests/` tests for bio models and dynamic results; relevant `frontend/tests/*.mjs`
- `frontend/src/api/generated` regenerated only through `scripts/generate_frontend_contracts.py`

## Design constraints

- Tolerance symbols never enter `resolve_growth_model` parameters or any growth form; a growth symbol cannot be stored
  as a tolerance and the reverse.
- The verdict reads the tolerance only from the run's tolerance pin, never from the library head at read time.
- `tolerance missing` and `not evaluated` never render a pass label.
- The comparison is deterministic code. Tolerance writes go through new set routes with the same
  `expected_revision`/`expected_digest` conflict checks as value edits. Writing tolerances from chat is out of scope
  here (assistant writes are spec 465's path).
- Every field the comparison uses (limit, unit, tier, source, conditions) is visible and editable by the user in the
  Biology library; the run result shows the exact values used.
- No organism-specific text, names or numbers in code, tests or fixtures; tests use generic names.

## Acceptance criteria

1. A user can add, edit and remove a point or range tolerance entry for each catalogue symbol; invalid units, a low
   above high, a missing tier or a growth symbol used as a tolerance are refused with a clear message.
2. Adding a tolerance creates a new set revision; the card pinned to the earlier revision resolves exactly the same
   growth parameters and findings as before. Adding an oxygen tolerance and rerunning, without touching the card, gives a
   verdict; the earlier run still reports `tolerance missing`.
3. A dynamic run with a pinned card and an oxygen tolerance reports, per culture unit, `within` or `exceeded` with the
   maximum oxygen, its time, the fraction of time above the limit, and the limit's tier and source.
4. A range tolerance reports `within`, `exceeded` or `range-dependent` by the rules above, with both ends; a value equal
   to the limit is not above it; equal-time event rows add no time above the limit.
5. A run with no oxygen tolerance reports `tolerance missing` for each culture unit and shows no pass label; a run
   created before this change, or with an unreadable pinned revision, reports `not evaluated` with its reason.
6. Duplicating a set copies tolerance entries as `candidate`, as for other values.
7. From a clean browser profile at `/`, visible controls lead to the Biology library tolerance editor and to the oxygen
   verdict of a finished dynamic run; the browser walk covers the three Italian lines above and records evidence.

## Required tests

- Offline backend tests for tolerance validation, revisioning, duplication, verification refusal without `basis_ref`,
  growth resolution unchanged by tolerances, the tolerance pin across add-and-rerun, and one test per verdict rule
  (point, range, equality at the limit, duplicate-time event rows, missing, each `not evaluated` reason), using
  synthetic oxygen series and generic set names.
- Frontend `.mjs` tests for the editor fields (tier, range or point, source) and the verdict labels, including that a
  missing tolerance never renders a pass label.
- The `e2e/` browser walk for the changed surfaces, with its evidence directory, before maintainer review.

## Definition of done

Acceptance criteria and offline tests pass on the implementation head; exact-head CI and the browser walk pass; a
severe diff review is addressed; the registry row is updated and the remaining parameter-card slices (materials,
components, missing-card search, bounds from similar entries, shear/pH/salinity consumers, entry as % of air
saturation) are reported.
