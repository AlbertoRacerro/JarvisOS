# 471 — QUANTITY-LIMITS-1: Generic quantity limits on units, streams and parameter cards

Status: ready
Depends on: none

## Goal

Provide one generic quantity-limit capability across Process units, streams, and biological parameter cards: an optional lower and/or upper limit (`min`, `max`, `inclusive_min`, `inclusive_max`, `unit`, optional `source`, `basis_ref`, and `conditions`) reusing the existing `bio_models` `validity_range` and out-of-range patterns with no new SQLite table. Limits are empty by default and warn (without failing the run) whenever a computed steady or dynamic result falls outside a set limit. For organism parameter cards, where four core tolerances (`dissolved_oxygen`, `wall_shear_stress`, `ph`, `salinity`) are always expected, any missing limit emits a red warning ("limit not entered: tolerance not checked" / Italian "limite non inserito: tolleranza non verificata") while the run still continues, and never renders a pass label.

## Why

Maintainer direction `L20261209133919-d5e0` (2026-12-09) replaced an organism-only tolerance spec with one generic quantity-limit capability applicable to any unit, material, stream, or card (e.g. material temperature, pressure, dissolved O2, shear, pH, salinity), and directive `L20261210100849-533c` Lane A item 6 schedules `471 → 469 → 475` as the prerequisite for shear exposure (469) and the C1–C9 redo (Lane A item 7).

## Removes or replaces

Replaces the earlier organism-only tolerance draft in this file. Nothing in live code is deleted; no parallel limit store is added.

## What you will see

- In Design → Process → Biologia, nel set di parametri dell'organismo imposto limiti opzionali (minimo e/o massimo, unità, fonte, condizioni) per ossigeno disciolto, sforzo di taglio, pH, salinità e qualsiasi altra grandezza. Se uno dei quattro limiti attesi dell'organismo manca, compare l'avviso rosso "limite non inserito: tolleranza non verificata". Dopo una modifica al set, posso riallineare la scheda modello alla nuova revisione del set con un clic.
- Nell'inspector di qualsiasi unità o corrente di Process posso aggiungere, modificare o rimuovere limiti opzionali (vuoti di default, ad esempio temperatura massima o pressione massima), e anche l'assistente può impostarli e annullarli tramite `jarvis_process_act`.
- Dopo un run stazionario o dinamico, i risultati mostrano per ogni limite lo stato (`entro i limiti`, `fuori limite` con valore osservato e tempo/frazione fuori limite, `non valutato` con motivo, oppure l'avviso rosso per i limiti organismo mancanti), senza bloccare il run.

## Code facts checked at `9dc3f921`

- `backend/app/modules/bio_models/service.py::edit_set_value` validates `value`/`unit` compatibility via `unit_registry()` and stores optional `validity_range` dicts (`min`, `max`, `inclusive_min`, `inclusive_max`); `_commit` revisions parameter sets with `expected_revision` / `expected_digest` conflict checks and SHA-256 content digests; `duplicate_set` clones a set into a new draft revision; `create_card` pins immutable `(parameter_set_id, parameter_set_revision, parameter_set_digest)` on the card, and `resolve_growth_model` verifies that digest.
- `backend/app/modules/bio_models/routes.py::router` mounts all biological library endpoints under `/workspaces/{workspace_id}/bio-models`.
- `backend/app/modules/process_stack/draft_models.py` defines typed draft patch op classes (`SetUnitParams`, `SetStreamSpec`, `SetScanSettings`, etc.) keyed by object IDs; `backend/app/modules/process_stack/draft.py::result_findings` collects post-run warning findings; `backend/app/modules/process_stack/results_view.py::build` assembles steady solve results (`streams`, `units`, `findings`, `kpis`, `balance_closure`).
- `backend/app/modules/process_stack/dynamic_engine.py::_result_series` emits per-unit series `{tag}_O2`, `{tag}_temperature` (always), `{tag}_T_K` (when `thermal_mode == "state"`), `{tag}_pH` (when `carbon_mode == "state"`), while salinity is stored as scenario scalar `snapshot.payload["scenario"]["salinity_g_kg"]`; `_manifest` records pinned card revisions; `backend/app/modules/process_stack/dynamic_routes.py` serves per-run projections (`/runs/{job_id}/manifest`, `/balance-closure`, `/series`, `/limiting-factors`).
- `backend/app/modules/workspace_actions/models.py` defines `ProcessAction` ops targeting objects by `target: Tag`, resolved to object IDs in `backend/app/modules/workspace_actions/service.py`; `backend/app/modules/agents/hermes/broker_mcp.py` defines the `_PROCESS_ACT_TOOL` `oneOf` JSON schema; `backend/app/modules/agents/hermes/knowledge_read_tool.py` enumerates `_ALLOWED_VIEWS_ORDER` and `_VIEW_GROUPS`.
- `frontend/src/components/process/BiologyModelLibrary.tsx`, `frontend/src/stages/ProcessDraftEditor.tsx`, `frontend/src/components/process/PbrInspector.tsx`, and `frontend/src/components/dynamic/RunResultsView.tsx` own the Biology library, Process unit/stream inspectors, and dynamic results UI.

## Capability map entries touched

- `backend/app/modules/bio_models`: `wired` (adds `PUT/DELETE /sets/{set_id}/limits/{quantity}` and `POST /cards/{card_id}/repin`, consumed by `BiologyModelLibrary.tsx` and read via `jarvis_knowledge_read` `bio_models` view).
- `backend/app/modules/process_stack` (`quantity_limits.py`, `draft.py`, `results_view.py`, `dynamic_engine.py`, `dynamic_jobs.py`, `dynamic_routes.py`): `wired` (`set_quantity_limits` patch op, steady `limit_checks`, and `GET /dynamic/runs/{job_id}/limit-checks`, consumed by Process inspectors, steady/dynamic results UI, and `jarvis_process_act` / `jarvis_process_read`).

## Scope

In scope:
1. **Shared `QuantityLimit` model & pure evaluator** in `backend/app/modules/process_stack/quantity_limits.py` (imported by `bio_models`, `draft.py`, `results_view.py`, `dynamic_engine.py`, and `dynamic_jobs.py` — one single definition, no parallel mechanism):
   - Fields: `min: float | None = None`, `max: float | None = None`, `inclusive_min: bool = True`, `inclusive_max: bool = True`, `unit: str`, `canonical_min: float | None`, `canonical_max: float | None`, `canonical_unit: str`, `source: str | None = None`, `basis_ref: dict[str, Any] | None = None`, `conditions: str = ""`.
   - Validation:
     - At least one of `min` or `max` must be non-`None`, and **every** non-`None` bound must be finite (`math.isfinite`; `NaN` and `±Inf` are always rejected, even if the other bound is finite).
     - If both `min` and `max` are set, `min <= max`; if `min == max`, both `inclusive_min` and `inclusive_max` must be `True`.
     - Explicit unit normalization & validation (avoiding Pint dimensionless/offset pitfalls):
       - `temperature` (canonical `K`): offset-aware conversion via `Quantity(float(v), unit).to("K").magnitude` (rejecting non-temperature units).
       - `ph` (canonical `"pH"`): explicit unit whitelist `{"pH", "1", "dimensionless"}` with factor `1.0` (no Pint lookup for `"pH"`).
       - `salinity` (canonical `"g/kg"`): explicit unit whitelist `{"g/kg": 1.0, "kg/m^3": 1.0, "g/L": 1.0, "psu": 1.0, "permille": 1.0, "‰": 1.0, "mg/L": 1e-3, "%": 10.0}` — explicitly rejecting bare `"1"` and Pint's `"ppt"` (which is parts-per-trillion `1e-12`).
       - Other catalogue quantities (`pressure` -> `Pa`, `mass_flow` -> `kg/s`, `vapor_fraction` -> `1`, `dissolved_oxygen` -> `kg/m^3`, `wall_shear_stress` -> `Pa`): Pint `Quantity(float(v), unit).to(canonical_unit).magnitude` with strict dimensionality check.
       - Custom quantity keys: any valid Pint unit, converted via `Quantity(float(v), unit).to_base_units()`.
   - Pure evaluation function `evaluate_quantity_limit(quantity, limit, values, *, times_s=None, scope, object_id, object_tag) -> dict[str, Any]` returning a `LimitCheckRead` dict:
     - Schema: `{scope: "unit"|"stream"|"organism_card", object_id: str, object_tag: str, quantity: str, verdict: "within"|"exceeded"|"missing"|"not_evaluated", ui_tone: "ok"|"warning"|"danger"|"neutral", message: str, limit: dict[str, Any] | None, observed_min: float | None, observed_max: float | None, observed_unit: str | None, peak_time_s: float | None, fraction_outside: float | None, reason: str | None}`.
     - Exact boundary semantics: equality at an inclusive bound is `within`; equality at an exclusive bound is `exceeded`.
     - For dynamic time series (`times_s` monotonic seconds): computes `observed_min`, `observed_max`, `peak_time_s` (time of worst violation), and time-weighted `fraction_outside` (duplicate-time event rows with `dt == 0` contribute 0 duration).
2. **Biological parameter-set limits & card re-pinning (`bio_models`)**:
   - Parameter-set JSON documents gain optional `quantity_limits: dict[str, dict[str, Any]]` (default `{}`). `quantity_limits` are excluded from `_reset_stale_values` and `_decorate_staleness`.
   - New routes in `backend/app/modules/bio_models/routes.py`:
     - `PUT /workspaces/{workspace_id}/bio-models/sets/{set_id}/limits/{quantity}` (requires `expected_revision` and `expected_digest`; validates via `quantity_limits`; commits a new parameter-set revision).
     - `DELETE /workspaces/{workspace_id}/bio-models/sets/{set_id}/limits/{quantity}` (requires `expected_revision` and `expected_digest`; removes the limit and commits a new revision).
     - `POST /workspaces/{workspace_id}/bio-models/cards/{card_id}/repin` (requires `expected_revision` and `expected_digest`; commits a new card revision pinned to the latest revision/digest of `card["parameter_set_id"]`, leaving older card revisions immutable for historical runs).
   - `duplicate_set` copies `quantity_limits` alongside `values`.
   - `resolve_growth_model` does NOT mix `quantity_limits` into growth-form parameter symbols, and returns `quantity_limits` separately from the pinned parameter-set revision.
   - Expected organism quantities constant `EXPECTED_ORGANISM_LIMITS = ("dissolved_oxygen", "wall_shear_stress", "ph", "salinity")`: any missing expected limit on an organism card produces a red warning (`code="ORGANISM_LIMIT_MISSING"`, `verdict="missing"`, `ui_tone="danger"`, message `"limit not entered: tolerance not checked"`).
3. **Process draft unit & stream limits (`process_stack`)**:
   - Any unit or stream object in a Process draft may store optional `limits: dict[str, dict[str, Any]]` (default `{}`).
   - New op class `SetQuantityLimits` in `backend/app/modules/process_stack/draft_models.py` (`op: Literal["set_quantity_limits"]`, `object_id: str`, `limits: dict[str, QuantityLimitInput | None]`): sets or removes (`None`) limits on any unit or stream, validated via `quantity_limits`.
   - **Steady Process evaluation**: `results_view.build(run, document)` evaluates all unit/stream `limits` against solved steady quantities (`temperature_k`, `pressure_pa`, `mass_flow_kg_s`, `vapor_fraction`, plus culture/PBR outputs when present), returns `"limit_checks": list[LimitCheckRead]` on the `results_view.build()` response (same pattern as `"balance_closure"`), and appends `QUANTITY_LIMIT_EXCEEDED` warning findings to `"findings"` (never blocking solve success).
   - **Dynamic Process evaluation**:
     - `dynamic_engine.py` pins both `card_limits_pin` (per unit tag: `{card_id, card_revision, parameter_set_id, parameter_set_revision, parameter_set_digest, quantity_limits}` from the pinned card's parameter-set revision, never head) and `object_limits_pin` (per unit tag: snapshot object `limits`) on `Snapshot` and in `_manifest` (`manifest.json`).
     - Exact dynamic channel mapping from `_result_series` / `Snapshot`:
       - `dissolved_oxygen` -> `{tag}_O2` (`kg/m^3`).
       - `temperature` -> `{tag}_T_K` when `thermal_mode == "state"`, else `{tag}_temperature` (converted/verified in `K`).
       - `ph` -> `{tag}_pH` when `carbon_mode == "state"`, else `not_evaluated` (`reason="pH not computed in this run (carbon_mode != state)"`).
       - `salinity` -> scalar `snapshot.payload["scenario"]["salinity_g_kg"]` (`g/kg`) when present, else `not_evaluated`.
       - `wall_shear_stress` -> not computed by `dynamic_engine.py` (deferred to Spec 469): if a limit **is** set, returns `not_evaluated` (`reason="wall_shear_stress not computed by dynamic engine; see Spec 469"`); if unset on an organism card, emits the red `ORGANISM_LIMIT_MISSING` warning.
       - Legacy runs lacking `card_limits_pin` return `not_evaluated` with explicit legacy-run reason.
     - New route `GET /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/limit-checks` in `dynamic_routes.py` (backed by `dynamic_jobs.py`), returning `{"job_id": str, "checks": list[LimitCheckRead], "summary": {"within": int, "exceeded": int, "missing": int, "not_evaluated": int}}`.
4. **AI tool wiring (`workspace_actions` + Hermes)**:
   - Add `SetQuantityLimitsAction` (`op: Literal["set_quantity_limits"]`, `target: Tag`, `limits: dict[str, QuantityLimitInput | None]`) to `ProcessAction` in `backend/app/modules/workspace_actions/models.py`, resolve `target` tag to `object_id` and apply via `SetQuantityLimits` in `backend/app/modules/workspace_actions/service.py` (recorded as an `ActionOutcome`, undoable via Process draft revision undo), and add `set_quantity_limits` to `_PROCESS_ACT_TOOL`'s `oneOf` JSON schema in `backend/app/modules/agents/hermes/broker_mcp.py`.
   - `jarvis_process_read` exposes `limits` on units/streams and `limit_checks` on solve results.
   - Add `"bio_models"` view to `_ALLOWED_VIEWS_ORDER` and `_VIEW_GROUPS` in `backend/app/modules/agents/hermes/knowledge_read_tool.py` (and `broker_mcp.py` schema if enumerated) returning workspace parameter sets (with `quantity_limits`) and model cards.
5. **Frontend UI**:
   - `BiologyModelLibrary.tsx`: "Quantity limits" section per parameter set showing the 4 expected organism quantities (with red `"limite non inserito: tolleranza non verificata"` badge when unset), add/edit/delete controls (`min`, `max`, `unit`, `source`, `conditions`), and a "Update card to latest set" button calling `POST /cards/{card_id}/repin` when a card's pinned set digest is behind the set head.
   - `ProcessDraftEditor.tsx` / `PbrInspector.tsx`: optional "Limits" section on unit and stream inspectors allowing add/edit/delete of limits via `set_quantity_limits`.
   - Steady Process results panel and `RunResultsView.tsx` (fetching `/dynamic/runs/{job_id}/limit-checks`): render `limit_checks` with clear badges (`Within`, `Exceeded`, red `Limite non inserito: tolleranza non verificata`, `Not evaluated`), observed min/max, peak time, fraction outside, and source/conditions.

Out of scope (binding non-goals):
- Any database schema migration or new SQLite table.
- Seeding default limit values for any organism, material, or unit (limits are empty by default; core ships no organism data).
- Modifying growth kinetics, solver convergence, or blocking a run when a limit is exceeded or missing.
- Cell damage / mortality kinetics from shear exposure (Spec 469, which consumes `wall_shear_stress` limits from this spec).
- Background literature search when a limit is missing (Spec 467).

## Files likely touched

- `backend/app/modules/process_stack/quantity_limits.py` (new)
- `backend/app/modules/bio_models/models.py`, `backend/app/modules/bio_models/service.py`, `backend/app/modules/bio_models/routes.py`
- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py`, `backend/app/modules/process_stack/results_view.py`, `backend/app/modules/process_stack/dynamic_engine.py`, `backend/app/modules/process_stack/dynamic_jobs.py`, `backend/app/modules/process_stack/dynamic_routes.py`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`
- `backend/app/modules/agents/hermes/broker_mcp.py`, `backend/app/modules/agents/hermes/knowledge_read_tool.py`
- `frontend/src/api/bioModels.ts`, `frontend/src/api/generated` (regenerated via script)
- `frontend/src/components/process/BiologyModelLibrary.tsx`, `frontend/src/stages/ProcessDraftEditor.tsx`, `frontend/src/components/process/PbrInspector.tsx`, `frontend/src/components/dynamic/RunResultsView.tsx`
- `backend/tests/test_quantity_limits_471.py` (new)
- `frontend/tests/471-quantity-limits.mjs` (new, added to `frontend/package.json`)
- `e2e/quantity_limits_walk.mjs` (new)

## Design constraints

- **Single mechanism**: `quantity_limits.py` is the single validator and evaluator shared by `bio_models`, steady `results_view.py`/`draft.py`, and dynamic `dynamic_engine.py`/`dynamic_jobs.py`.
- **Immutable run pin**: dynamic run limit evaluation reads only the run manifest's pinned `card_limits_pin` and `object_limits_pin`, never the live library or draft head at read time.
- **Honest verdicts**: `missing` and `not_evaluated` never render a pass/OK label; an organism card without a set limit always surfaces the red `"limite non inserito: tolleranza non verificata"` warning while letting the run finish.
- **No private content**: all tests, fixtures, and examples use generic names and synthetic numbers.

## Acceptance criteria

1. Setting, editing, and removing optional `min`/`max` limits works on biological parameter sets (`PUT`/`DELETE /bio-models/sets/{id}/limits/{quantity}` + `POST /bio-models/cards/{id}/repin`) and on any Process unit or stream (`SetQuantityLimits` patch op and `jarvis_process_act` with tag resolution and working undo); invalid units (including bare `"1"` or `"ppt"` for salinity), `min > max`, any non-finite bound, or neither bound set are refused with clear 400/422 errors.
2. Limits are empty by default: a steady or dynamic run on units/streams with no limits set emits zero `QUANTITY_LIMIT_EXCEEDED` warnings.
3. A steady Process solve with a unit or stream limit (e.g. stream `temperature` max in `degC` or `pressure` max) reports `within` when inside bounds and emits a `QUANTITY_LIMIT_EXCEEDED` warning in `results_view.build()["findings"]` and structured `limit_checks` (while the solve still succeeds) when outside bounds.
4. A dynamic Process run with a pinned organism card evaluates `dissolved_oxygen` against `{tag}_O2` (and `temperature`, `ph`, `salinity` per channel rules) via `GET /dynamic/runs/{job_id}/limit-checks` using only the manifest's pinned `card_limits_pin` and `object_limits_pin`: adding a limit on the parameter set, re-pinning the card on the unit, and rerunning yields the updated verdict on the new run while the earlier run retains its original pinned verdict; equality at an inclusive bound is `within`, duplicate-time event rows add 0 outside duration, and any missing expected organism limit emits the red `ORGANISM_LIMIT_MISSING` warning without blocking the run.
5. Legacy dynamic runs without `card_limits_pin`, or limits on uncomputed quantities (including `wall_shear_stress` when set, or `ph` when `carbon_mode != "state"`), report `not_evaluated` with an explicit reason and never show a pass label.
6. `jarvis_knowledge_read` `bio_models` view returns parameter-set `quantity_limits`, `scripts/gen_modules.py` reports zero new orphans, and `scripts/generate_frontend_contracts.py --check` passes.
7. Clean-profile AI browser walk (`e2e/quantity_limits_walk.mjs`) from `/` via visible controls edits a Biology parameter-set limit, sets a Process unit/stream limit, runs, and verifies both the exceeded/within verdict and the red missing-limit warning with zero page errors and zero HTTP 5xx.

## Required tests

- `backend/tests/test_quantity_limits_471.py`: unit + route + AI-tool tests covering `QuantityLimit` validation (offset `degC`->`K`, `salinity` whitelist rejecting `"1"`/`"ppt"`, `ph` whitelist, `min <= max`, exclusive/inclusive bounds, any non-finite bound rejection), bio-model limit CRUD + revisioning + card re-pin + duplication + staleness exclusion + growth-model isolation, steady Process `results_view` `limit_checks` & warnings, dynamic Process `O2`/`T`/`pH`/`salinity`/`wall_shear_stress` evaluation (`within`, `exceeded`, equality, duplicate timestamps, `missing` red warning, `not_evaluated` legacy pin), `jarvis_process_act` `set_quantity_limits` + undo, and `jarvis_knowledge_read` `bio_models` view.
- `frontend/tests/471-quantity-limits.mjs`: static assertions for Biology limit editor, card re-pin control, Process inspector limits section, and red missing-limit warning label.

## Definition of done

Test gate green (`ruff`, `pytest`, `npm run build`, `generate_frontend_contracts.py --check`, `gen_modules.py`, `check_typecheck_ratchet.py`), browser walk evidence attached, severe diff review GO, STATUS row updated.
