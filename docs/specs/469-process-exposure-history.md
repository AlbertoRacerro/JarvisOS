# 469 — SHEAR-EXPOSURE-1: Geometry-agnostic shear exposure and per-passage cell damage

Status: planned
Depends on: 471

## Goal

Provide one generic shear-exposure and per-passage cell-damage capability in Process that works for any geometry (pipes, bends, valves, spargers, membranes, nozzles, pumps, and tubes with inserts): it consumes shear/dissipation metrics from OpenFOAM CFD (or, for smooth pipes and bare centrifugal impellers only, screening correlations from `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` that refuse outside their validity domain and point to CFD), computes per-passage survival `N_r / N_0 = (1 - phi)^n` using thresholds and damage parameters read from the pinned organism parameter set (never assumed), applies damage only to cells that return to the culture (harvest paths do not penalise culture viability), and wires the capability to Process units, steady/dynamic results UI, and AI tools (`jarvis_process_act` / `jarvis_process_read`).

## Why

Maintainer direction `L20261209133919-d5e0` rejected an "unavailable culture damage" outcome and required connecting `centrifugal_pump_shear.py` to live Process runs with organism-card parameters and honest missing-data refusals. Maintainer directive `L20261210152929-a9d3` Q2 further specified that shear exposure must be geometry-agnostic (accepting CFD wall-shear / dissipation fields, future 477 stage-4 trajectory exposure, and MRF impeller CFD; keeping Blasius / Wichterle–Chisti only as validity-guarded screening/cross-checks that refuse on tubes with inserts) and must only penalise cells that return to the culture. Directive `L20261210100849-533c` Lane A item 6 schedules `471 → 469 → 475`.

## Removes or replaces

Replaces the earlier prescribed-schedule-only draft in this file that left culture damage unavailable. Wires the orphaned `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` into live Process production code (no parallel shear-damage module).

## What you will see

- In Design → Process posso aggiungere un'unità di esposizione al taglio (`ShearExposure`) o configurare la sorgente di taglio su un'unità di processo (campo CFD da OpenFOAM, oppure correlazione di screening per tubo liscio / girante centrifuga con rifiuto esplicito quando la geometria ha inserti o è fuori validità).
- Posso indicare se il flusso in uscita torna in coltura (`Ritorna in coltura`, attivo di default) oppure va a raccolta/scarico (dove il taglio viene mostrato ma non penalizza la vitalità della coltura).
- Dopo un run stazionario o dinamico vedo sforzo di taglio (con provenienza CFD o screening), numero di passaggi `n`, frazione vitale `(1 - phi)^n` e frazione inattivata, insieme al controllo del limite `wall_shear_stress` dalla scheda organismo (Spec 471). Se la soglia o il parametro `phi` manca nella scheda organismo, Jarvis mostra esplicitamente "questo dato manca, non posso calcolarlo" senza inventare zero.
- Anche l'assistente può leggere e configurare le impostazioni di esposizione al taglio tramite `jarvis_process_read` e `jarvis_process_act` (con annulla).

## Code facts checked at `e7cf1643`

- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` implements pure functions `pipe_wall_shear` (Blasius, `2.5e3 <= Re <= 1.0e5`), `impeller_tip_shear` (Wichterle–Chisti, `Re_L >= 100`), `evaluate_affinity_point`, `solve_operating_point`, and `passage_survival` (`N_r / N_0 = (1 - phi)^n`, `n = (Q / V) * t`), with typed `PumpShearRefused` errors; currently has zero production callers.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py` and `studio_publication.py` already compute and publish `wall_shear_pa` / `wall_shear_stress` (`Pa`) for completed CFD pipe runs; `casegen.py` configures `k`/`epsilon` or `k`/`omega` turbulence fields.
- `backend/app/modules/process_stack/draft_models.py::UNIT_REGISTRY` registers Process units (including `Pump` and `PhotobioreactorT1`) with typed `ParamSpec` entries and owner tags (`"dwsim"` or `"jarvis_bio"`).
- `backend/app/modules/process_stack/results_view.py::build` assembles steady solve results (`units`, `streams`, `findings`, `kpis`, `balance_closure`, and Spec 471 `limit_checks`).
- `backend/app/modules/process_stack/dynamic_engine.py::_manifest` and `dynamic_routes.py` expose pinned dynamic run outputs and Spec 471 `limit-checks`.
- `backend/app/modules/workspace_actions/{models,service}.py` and `backend/app/modules/agents/hermes/broker_mcp.py` route undoable `jarvis_process_act` edits to Process drafts.

## Capability map entries touched

- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py`: `orphan` → `wired` (invoked by `process_stack/shear_exposure.py` for validity-guarded screening and per-passage survival).
- `backend/app/modules/process_stack` (`shear_exposure.py`, `draft_models.py`, `draft.py`, `results_view.py`, `dynamic_engine.py`, `dynamic_jobs.py`, `dynamic_routes.py`): `wired` (adds `ShearExposure` Process unit and shear-damage evaluation, consumed by Process UI and `jarvis_process_act` / `jarvis_process_read`).

## Scope

In scope:
1. **Geometry-agnostic shear-exposure evaluator (`backend/app/modules/process_stack/shear_exposure.py`)**:
   - Supports explicit shear source modes with full provenance (`source_kind`: `"cfd_field" | "cfd_trajectory" | "cfd_mrf_impeller" | "screening_smooth_pipe" | "screening_bare_impeller"`):
     - **`cfd_field`**: consumes a pinned OpenFOAM CFD run digest/artifact (wall shear stress `tau_w_pa`, optional volume strain-rate / dissipation-rate quantiles `epsilon_p95_m2_s3`, `tau_max_pa`) from `bluecad/cfd_pipe` (and future Spec 477 stage 2/3/4 runs).
     - **`cfd_trajectory`** and **`cfd_mrf_impeller`**: accepts structured CFD exposure-history / MRF impeller shear summary payloads with provenance digest (ready for Spec 477 stage 4 trajectories and MRF pump runs without schema changes).
     - **`screening_smooth_pipe`** and **`screening_bare_impeller`**: delegates to `centrifugal_pump_shear.pipe_wall_shear` and `centrifugal_pump_shear.impeller_tip_shear` / `solve_operating_point` **only** when `geometry_family == "smooth_circular_pipe"` (or `"bare_centrifugal_impeller"`). Refuses with `SHEAR_CORRELATION_OUTSIDE_VALIDITY` (pointing to the CFD path) whenever `has_inserts=True`, `geometry_family` is non-smooth/complex, or Reynolds/speed bounds are violated.
   - **Per-passage cell damage model** (reusing `centrifugal_pump_shear.passage_survival`):
     - Reads the organism's `wall_shear_stress` threshold from the pinned parameter set's `quantity_limits` (Spec 471) and per-passage damage probability `phi` (`shear_damage_fraction_per_passage`, `[0, 1]`) + provenance from the pinned parameter set.
     - If either the `wall_shear_stress` limit or `phi` is missing from the pinned organism parameter set, returns `status="missing_data"` with explicit message `"this data is missing, I cannot calculate it"` (Italian `"questo dato manca, non posso calcolarlo"`), naming the missing parameter(s) — never defaulting `phi = 0` or rendering a pass label.
     - Computes `n = (Q / V) * t`, `surviving_fraction = (1 - phi)^n`, `inactivated_fraction = 1 - surviving_fraction`, and evaluates `tau_pa` against Spec 471 `evaluate_quantity_limit("wall_shear_stress", ...)`.
   - **Culture-return rule**:
     - Every shear-exposure unit carries `returns_to_culture: bool = True`.
     - When `returns_to_culture=False` (harvest / side-stream discharge path), shear stress is still computed and displayed for inspection, while `culture_viability_penalty_applied = False` and culture survival/design score is not penalised.
2. **Process unit & draft integration (`process_stack`)**:
   - Register `ShearExposure` in `draft_models.py::UNIT_REGISTRY` (`owner="jarvis_bio"`, pass-through flowsheet unit with native settings: `source_kind`, `geometry_family`, `has_inserts`, `cfd_run_id`, `returns_to_culture`, `pipe_diameter_m`, `pipe_length_m`, `impeller_diameter_m`, `impeller_rpm`, `fluid_density_kg_m3`, `fluid_viscosity_pa_s`, `culture_volume_m3`, `exposure_hours`, plus optional `model` card pin).
   - Steady evaluation (`results_view.py::build`): evaluates every `ShearExposure` unit from its solved inlet flow `Q` and pinned organism card, returning structured `"shear_exposure": dict[str, ShearExposureResultRead]` and appending `SHEAR_CORRELATION_OUTSIDE_VALIDITY` / `SHEAR_DATA_MISSING` / `QUANTITY_LIMIT_EXCEEDED` findings as appropriate without crashing the solve.
   - Dynamic evaluation (`dynamic_engine.py`, `dynamic_jobs.py`, `dynamic_routes.py`): pins `shear_exposure_pin` in `_manifest`, evaluates per-unit shear exposure over the scenario duration `t = end_s - start_s`, feeds `wall_shear_stress` into Spec 471 `limit-checks` (upgrading `wall_shear_stress` from `not_evaluated` to `within`/`exceeded` whenever a `ShearExposure` unit or pinned CFD shear is active), and exposes `GET /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/shear-exposure`.
3. **AI tool wiring (`workspace_actions` + Hermes)**:
   - `ShearExposure` works natively with existing `set_unit_params` / `add_unit` / `set_unit_model` actions in `jarvis_process_act` (undoable via Process draft revision undo) and is surfaced in `jarvis_process_read` (both unit config and steady/dynamic `shear_exposure` results).
4. **Frontend UI**:
   - Process draft palette & inspector (`ProcessDraftEditor.tsx` / dedicated `ShearExposureInspector.tsx`): add/edit `ShearExposure` unit with all native settings visible and editable (`source_kind`, `geometry_family`, `has_inserts`, CFD run picker, `returns_to_culture` toggle, screening parameters, organism card pin) and setting provenance.
   - Steady results panel & `RunResultsView.tsx`: display shear stress (Pa) with source provenance (CFD vs screening), refusal banner when correlation is outside validity (with link to CFD/Mesh), passages `n`, `surviving_fraction`, `inactivated_fraction`, harvest-path non-penalty badge when `returns_to_culture=False`, and explicit `"questo dato manca, non posso calcolarlo"` when organism parameters are missing.

Out of scope (binding non-goals):
- Any database schema migration or new SQLite table.
- Seeding organism-specific shear thresholds or `phi` values in the public repository.
- Implementing MRF moving-reference-frame OpenFOAM meshing or Lagrangian particle tracking itself (Spec 477 stages 3–4; this spec defines the clean consumer contract for their outputs).
- Modifying DWSIM steady solver convergence or failing a run when shear data is missing.

## Files likely touched

- `backend/app/modules/process_stack/shear_exposure.py` (new)
- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` (minor helper exports if needed; retains all existing pure equations)
- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py`, `backend/app/modules/process_stack/results_view.py`, `backend/app/modules/process_stack/dynamic_engine.py`, `backend/app/modules/process_stack/dynamic_jobs.py`, `backend/app/modules/process_stack/dynamic_routes.py`
- `frontend/src/api/generated` (regenerated)
- `frontend/src/stages/ProcessDraftEditor.tsx`, `frontend/src/components/process/ShearExposureInspector.tsx` (new), `frontend/src/components/dynamic/RunResultsView.tsx`
- `backend/tests/test_shear_exposure_469.py` (new)
- `frontend/tests/469-shear-exposure.mjs` (new, registered in `frontend/package.json`)
- `e2e/shear_exposure_walk.mjs` (new)

## Design constraints

- **No hidden settings**: every native setting of `ShearExposure` is visible and editable in the UI and via `jarvis_process_act` with its source recorded.
- **Validity honesty**: screening correlations (`Blasius`, `Wichterle–Chisti`) MUST refuse on non-smooth/insert geometries (`has_inserts=True`) and point to CFD; never silently apply a smooth-pipe formula to a baffled tube.
- **No fabricated damage**: missing organism `wall_shear_stress` threshold or `phi` returns `missing_data`, never `0%` damage or a pass badge.
- **Harvest-path principle**: `returns_to_culture=False` computes and displays shear without penalising culture survival.
- **Single limit evaluator**: `wall_shear_stress` limit checking delegates to Spec 471 `quantity_limits.evaluate_quantity_limit`.

## Acceptance criteria

1. A `ShearExposure` unit can be added and configured in a Process draft (via UI and `jarvis_process_act` with working undo) with CFD field input or screening correlation input and `returns_to_culture` toggle.
2. Screening mode (`screening_smooth_pipe` / `screening_bare_impeller`) reproduces the S04 (Michels et al. 2016) Blasius, Wichterle–Chisti, and `(1 - phi)^n` reference values from `centrifugal_pump_shear.py`, and refuses with `SHEAR_CORRELATION_OUTSIDE_VALIDITY` pointing to CFD when `has_inserts=True` or outside Reynolds bounds.
3. CFD field mode (`cfd_field`) consumes a completed `bluecad/cfd_pipe` run's `wall_shear_pa` with provenance digest, computes `passage_survival`, and evaluates `wall_shear_stress` via Spec 471 `quantity_limits` (both steady `results_view` and dynamic `GET /dynamic/runs/{job_id}/shear-exposure` + `limit-checks`).
4. Missing organism `wall_shear_stress` threshold or `phi` on the pinned parameter set returns `status="missing_data"` with explicit missing-data message and never renders a pass label or zero damage.
5. Setting `returns_to_culture=False` (harvest path) computes and reports shear stress while setting `culture_viability_penalty_applied=False` and not penalising culture survival.
6. `scripts/gen_modules.py` reports `centrifugal_pump_shear.py` as wired (zero new orphans) and `scripts/generate_frontend_contracts.py --check` passes.
7. Clean-profile AI browser walk (`e2e/shear_exposure_walk.mjs`) from `/` via visible controls adds a `ShearExposure` unit, verifies the insert-refusal message, switches to a valid source, runs, and verifies survival/shear output and missing-data honesty with zero page errors and zero HTTP 5xx.

## Required tests

- `backend/tests/test_shear_exposure_469.py`: S04 Michels et al. 2016 numerical parity (`pipe_wall_shear`, `impeller_tip_shear`, `passage_survival`), `has_inserts=True` refusal pointing to CFD, `cfd_field` provenance ingestion, missing organism parameter `missing_data` refusal, `returns_to_culture=False` non-penalty, steady & dynamic route outputs, and `jarvis_process_act` + undo.
- `frontend/tests/469-shear-exposure.mjs`: static assertions for `ShearExposureInspector`, insert refusal banner, `returns_to_culture` toggle, and missing-data copy.

## Public validation reference

Michels, M. H. A., van der Goot, A. J., Vermuë, M. H., & Wijffels, R. H. (2016), *Cultivation of shear stress sensitive and tolerant microalgal species in a tubular photobioreactor equipped with a centrifugal pump*, J. Appl. Phycol. 28:53–62 (DOI: `10.1007/s10811-015-0559-8`), pp. 56, 59–60 (Blasius wall shear `C_f = 0.0791 Re^-1/4`, Wichterle–Chisti impeller tip shear `tau_imp = 6.30 eta N Re_L^0.5`, and passage survival `N_r / N_0 = (1 - phi)^n`).

## Definition of done

Test gate green (`ruff`, `pytest`, `npm run build`, `generate_frontend_contracts.py --check`, `gen_modules.py`, `check_typecheck_ratchet.py`), browser walk evidence attached, severe diff review GO, STATUS row updated.
