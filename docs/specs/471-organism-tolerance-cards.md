# 471 — QUANTITY-LIMITS-1: Generic quantity limits on units, streams and parameter cards

Status: planned
Depends on: none

## Goal

Provide one generic quantity-limit capability across Process units, streams, and biological parameter cards: an optional lower and/or upper limit (`min`, `max`, `inclusive_min`, `inclusive_max`, `unit`, optional `source` and `conditions`) reusing the existing `bio_models` `validity_range` and out-of-range patterns with no new SQLite table. Limits are empty by default and warn (without failing the run) whenever a computed steady or dynamic result falls outside a set limit. For organism parameter cards, where four core tolerances (`dissolved_oxygen`, `wall_shear_stress`, `ph`, `salinity`) are always expected, any missing limit emits a red warning ("limit not entered: tolerance not checked" / Italian "limite non inserito: tolleranza non verificata") while the run still continues, and never renders a pass label.

## Why

Maintainer direction `L20261209133919-d5e0` (2026-12-09) replaced an organism-only tolerance spec with one generic quantity-limit capability applicable to any unit, material, stream, or card (e.g. material temperature, pressure, dissolved O2, shear, pH, salinity), and directive `L20261210100849-533c` Lane A item 6 schedules `471 → 469 → 475` as the prerequisite for shear exposure (469) and the C1–C9 redo (Lane A item 7).

## Removes or replaces

Replaces the earlier organism-only tolerance draft in this file. Nothing in live code is deleted; no parallel limit store is added.

## What you will see

- In Design → Process → Biologia, nel set di parametri dell'organismo imposto limiti opzionali (minimo e/o massimo, unità, fonte, condizioni) per ossigeno disciolto, sforzo di taglio, pH, salinità e qualsiasi altra grandezza. Se uno dei quattro limiti attesi dell'organismo manca, compare l'avviso rosso "limite non inserito: tolleranza non verificata".
- Nell'inspector di qualsiasi unità o corrente di Process posso aggiungere, modificare o rimuovere limiti opzionali (vuoti di default, ad esempio temperatura massima o pressione massima), e anche l'assistente può impostarli e annullarli tramite `jarvis_process_act`.
- Dopo un run stazionario o dinamico, i risultati mostrano per ogni limite lo stato (`entro i limiti`, `fuori limite` con valore osservato e tempo/frazione fuori limite, `non valutato` con motivo, oppure l'avviso rosso per i limiti organismo mancanti), senza bloccare il run.

## Code facts checked at `9dc3f921`

- `backend/app/modules/bio_models/service.py::edit_set_value` already validates `validity_range` dicts with keys `{"min", "max", "inclusive_min", "inclusive_max"}` and enforces `min <= max` and Pint dimensional compatibility via `unit_registry()`.
- `backend/app/modules/bio_models/service.py::_commit` revisions parameter sets with `expected_revision` / `expected_digest` conflict checks and SHA-256 content digests; `duplicate_set` clones a set into a new draft revision; `create_card` pins `parameter_set_id`, `parameter_set_revision`, and `parameter_set_digest`.
- `backend/app/modules/bio_models/routes.py::router` mounts all biological library endpoints under `/workspaces/{workspace_id}/bio-models`.
- `backend/app/modules/process_stack/draft_models.py` defines typed `PatchDraft` operations (`set_unit_params`, `set_stream_spec`, `set_scan_settings`, etc.) and `backend/app/modules/process_stack/draft.py::result_findings` collects post-run warning findings for steady Process solves.
- `backend/app/modules/process_stack/dynamic_engine.py::_result_series` emits per-unit dynamic series (`O2`, `T`, `pH`, `S`, etc.) and `_manifest` records pinned card revisions; `backend/app/modules/process_stack/dynamic_jobs.py` loads dynamic run results for `dynamic_routes.py`.
- `backend/app/modules/workspace_actions/models.py` and `backend/app/modules/workspace_actions/service.py` execute undoable `jarvis_process_act` operations against Process drafts; `backend/app/modules/agents/hermes/knowledge_read_tool.py` reads bio-model sets for the assistant.
- `frontend/src/components/process/BiologyModelLibrary.tsx`, `frontend/src/components/process/` unit/stream inspectors, and `frontend/src/components/dynamic/RunResultsView.tsx` own the Biology library, Process inspector, and dynamic results UI.

## Capability map entries touched

- `backend/app/modules/bio_models`: `wired` (adds `PUT /sets/{set_id}/limits/{quantity}` and `DELETE /sets/{set_id}/limits/{quantity}`, consumed by `BiologyModelLibrary.tsx` and read by `jarvis_knowledge_read`).
- `backend/app/modules/process_stack` (`quantity_limits.py`, `draft.py`, `dynamic_engine.py`, `dynamic_jobs.py`): `wired` (generic `set_quantity_limits` patch op and deterministic limit evaluation, consumed by Process inspector, steady/dynamic results UI, and `jarvis_process_act` / `jarvis_process_read`).

## Scope

In scope:
1. **Shared `QuantityLimit` model & pure evaluator** in `backend/app/modules/process_stack/quantity_limits.py` (imported by `bio_models`, `draft.py`, `dynamic_engine.py`, and `dynamic_jobs.py` — one single definition, no parallel mechanism):
   - Fields: `min: float | None = None`, `max: float | None = None`, `inclusive_min: bool = True`, `inclusive_max: bool = True`, `unit: str`, `canonical_min: float | None`, `canonical_max: float | None`, `canonical_unit: str`, `source: str | None = None`, `basis_ref: dict[str, Any] | None = None`, `conditions: str = ""`.
   - Validation: at least one of `min` or `max` must be finite (no `NaN`/`Inf`); if both are set, `min <= max` (if `min == max`, both `inclusive_min` and `inclusive_max` must be `True`); `unit` must be a valid Pint unit compatible with the quantity's canonical dimension when the quantity is in the known catalogue (`temperature` -> `K`, `pressure` -> `Pa`, `mass_flow` -> `kg/s`, `vapor_fraction` -> `1`, `dissolved_oxygen` -> `kg/m^3`, `wall_shear_stress` -> `Pa`, `ph` -> `1`, `salinity` -> `g/kg`). Custom quantity keys are allowed with any valid Pint unit (converted to SI base units for canonical storage).
   - Pure evaluation function `evaluate_quantity_limit(quantity, limit, values, *, times_s=None) -> dict[str, Any]`:
     - Scalar (`times_s is None`) or time series (`times_s` monotonic seconds).
     - Verdicts: `within`, `exceeded`, `missing` (organism expected limits only), `not_evaluated` (quantity absent from run outputs or legacy run without limit pin).
     - Exact boundary semantics: equality at an inclusive bound is `within`; equality at an exclusive bound is `exceeded`.
     - For dynamic time series: computes `observed_min`, `observed_max`, `peak_time_s` (time of worst violation), and time-weighted `fraction_outside` (duplicate-time event rows with `dt == 0` contribute 0 duration).
2. **Biological parameter-set limits (`bio_models`)**:
   - Parameter-set JSON documents gain optional `quantity_limits: dict[str, dict[str, Any]]` (default `{}`).
   - New routes in `backend/app/modules/bio_models/routes.py`:
     - `PUT /workspaces/{workspace_id}/bio-models/sets/{set_id}/limits/{quantity}` (requires `expected_revision` and `expected_digest`; validates via `quantity_limits`; commits a new parameter-set revision).
     - `DELETE /workspaces/{workspace_id}/bio-models/sets/{set_id}/limits/{quantity}` (requires `expected_revision` and `expected_digest`; removes the limit and commits a new revision).
   - `duplicate_set` copies `quantity_limits` alongside `values`.
   - `resolve_growth_model` does NOT mix `quantity_limits` into growth-form parameter symbols, and exposes `quantity_limits` separately from the pinned set revision.
   - Expected organism quantities constant `EXPECTED_ORGANISM_LIMITS = ("dissolved_oxygen", "wall_shear_stress", "ph", "salinity")`: any missing expected limit on an organism card produces a red warning (`code="ORGANISM_LIMIT_MISSING"`, `severity="warning"`, `ui_tone="danger"`, message `"limit not entered: tolerance not checked"`).
3. **Process draft unit & stream limits (`process_stack/draft.py` + `workspace_actions`)**:
   - Any unit or stream object in a Process draft may store optional `limits: dict[str, dict[str, Any]]` (default `{}`).
   - New `PatchDraft` operation `set_quantity_limits` (`{op: "set_quantity_limits", object_id: str, limits: dict[str, QuantityLimitInput | None]}`): sets or removes (`None`) limits on any unit or stream, validated via `quantity_limits`.
   - Steady Process evaluation: `draft.result_findings` evaluates all unit/stream `limits` against solved steady quantities (`temperature_k`, `pressure_pa`, `mass_flow_kg_s`, `vapor_fraction`, plus culture/PBR outputs when present) and appends `QUANTITY_LIMIT_EXCEEDED` warning findings (never blocking solve success) and exposes structured `limit_checks` on the solve projection.
   - Dynamic Process evaluation: `dynamic_engine.py` pins both each culture unit's `card_limits_pin` (from the pinned parameter-set revision, never head) and draft object `limits` in the run manifest; `dynamic_jobs.py` / dynamic results route returns `limit_checks` per unit (evaluating `O2` -> `dissolved_oxygen`, `T` -> `temperature`, `pH` -> `ph`, `S` -> `salinity`, etc., plus `ORGANISM_LIMIT_MISSING` red warnings for any missing expected organism limit, and `not_evaluated` for legacy runs lacking `card_limits_pin` or quantities not computed by the run).
4. **AI tool wiring (`workspace_actions` + Hermes)**:
   - Add `set_quantity_limits` to `ProcessAction` in `backend/app/modules/workspace_actions/models.py` and handle it in `backend/app/modules/workspace_actions/service.py` (routed through `jarvis_process_act`, recorded as an `ActionOutcome`, undoable via existing Process draft revision undo).
   - `jarvis_process_read` exposes `limits` on units/streams and `limit_checks` on solve results; `jarvis_knowledge_read` exposes `quantity_limits` on bio-model parameter sets.
5. **Frontend UI**:
   - `BiologyModelLibrary.tsx`: "Quantity limits" section per parameter set showing the 4 expected organism quantities (with red `"limite non inserito: tolleranza non verificata"` badge when unset) plus add/edit/delete controls for any quantity limit (`min`, `max`, `unit`, `source`, `conditions`).
   - Process unit/stream inspector: optional "Limits" section allowing add/edit/delete of limits via `set_quantity_limits`.
   - Steady Process results / findings and `RunResultsView.tsx`: render `limit_checks` with clear badges (`Within`, `Exceeded`, red `Limite non inserito: tolleranza non verificata`, `Not evaluated`), observed min/max, peak time, fraction outside, and source/conditions.

Out of scope (binding non-goals):
- Any database schema migration or new SQLite table.
- Seeding default limit values for any organism, material, or unit (limits are empty by default; core ships no organism data).
- Modifying growth kinetics, solver convergence, or blocking a run when a limit is exceeded or missing.
- Cell damage / mortality kinetics from shear exposure (Spec 469, which consumes `wall_shear_stress` limits from this spec).
- Background literature search when a limit is missing (Spec 467).

## Files likely touched

- `backend/app/modules/process_stack/quantity_limits.py` (new)
- `backend/app/modules/bio_models/models.py`, `backend/app/modules/bio_models/service.py`, `backend/app/modules/bio_models/routes.py`
- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py`, `backend/app/modules/process_stack/dynamic_engine.py`, `backend/app/modules/process_stack/dynamic_jobs.py`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`
- `frontend/src/api/bioModels.ts`, `frontend/src/api/generated` (regenerated via script)
- `frontend/src/components/process/BiologyModelLibrary.tsx`, unit/stream inspector component(s), `frontend/src/components/dynamic/RunResultsView.tsx`
- `backend/tests/test_quantity_limits_471.py` (new)
- `frontend/tests/471-quantity-limits.mjs` (new, added to `frontend/package.json`)
- `e2e/quantity_limits_walk.mjs` (new)

## Design constraints

- **Single mechanism**: `quantity_limits.py` is the single validator and evaluator shared by `bio_models`, steady `draft.py`, and dynamic `dynamic_engine.py`/`dynamic_jobs.py`.
- **Immutable run pin**: dynamic run limit evaluation reads only the run manifest's pinned `card_limits_pin` and `object_limits_pin`, never the live library or draft head at read time.
- **Honest verdicts**: `missing` and `not_evaluated` never render a pass/OK label; an organism card without a set limit always surfaces the red `"limite non inserito: tolleranza non verificata"` warning while letting the run finish.
- **No private content**: all tests, fixtures, and examples use generic names and synthetic numbers.

## Acceptance criteria

1. Setting, editing, and removing optional `min`/`max` limits works on biological parameter sets (`PUT`/`DELETE /bio-models/sets/{id}/limits/{quantity}`) and on any Process unit or stream (`set_quantity_limits` patch op and `jarvis_process_act` with working undo); invalid units, `min > max`, non-finite bounds, or neither bound set are refused with clear 400/422 errors.
2. Limits are empty by default: a steady or dynamic run on units/streams with no limits set emits zero `QUANTITY_LIMIT_EXCEEDED` warnings.
3. A steady Process solve with a unit or stream limit (e.g. stream `temperature` max or `pressure` max) reports `within` when inside bounds and emits a `QUANTITY_LIMIT_EXCEEDED` warning (while the solve still succeeds) when outside bounds.
4. A dynamic Process run with a pinned organism card evaluates `dissolved_oxygen` against `O2` (and `ph`/`salinity` when present) using only the pinned set revision: adding a limit and rerunning yields a verdict on the new run while the earlier run retains its original pinned verdict; equality at an inclusive bound is `within`, duplicate-time event rows add 0 outside duration, and any missing expected organism limit emits the red `ORGANISM_LIMIT_MISSING` warning without blocking the run.
5. Legacy dynamic runs without `card_limits_pin`, or limits on quantities not computed by the run, report `not_evaluated` with an explicit reason and never show a pass label.
6. `scripts/gen_modules.py` reports zero new orphans and `scripts/generate_frontend_contracts.py --check` passes.
7. Clean-profile AI browser walk (`e2e/quantity_limits_walk.mjs`) from `/` via visible controls edits a Biology parameter-set limit, sets a Process unit/stream limit, runs, and verifies both the exceeded/within verdict and the red missing-limit warning with zero page errors and zero HTTP 5xx.

## Required tests

- `backend/tests/test_quantity_limits_471.py`: unit + route + AI-tool tests covering `QuantityLimit` validation (Pint units, `min <= max`, exclusive/inclusive bounds, non-finite rejection), bio-model limit CRUD + revisioning + duplication + growth-model isolation, steady Process unit/stream limit warnings, dynamic Process `O2` series evaluation (`within`, `exceeded`, equality, duplicate timestamps, `missing` red warning, `not_evaluated` legacy pin), and `jarvis_process_act` `set_quantity_limits` + undo.
- `frontend/tests/471-quantity-limits.mjs`: static assertions for Biology limit editor, Process inspector limits section, and red missing-limit warning label.

## Definition of done

Test gate green (`ruff`, `pytest`, `npm run build`, `generate_frontend_contracts.py --check`, `gen_modules.py`, `check_typecheck_ratchet.py`), browser walk evidence attached, severe diff review GO, STATUS row updated.
