# 469 — SHEAR-EXPOSURE-1: Geometry-agnostic shear exposure and per-passage cell damage

Status: planned
Depends on: 471

## Goal

Provide one generic shear-exposure and per-passage cell-damage capability in Process that works for any geometry (pipes, bends, valves, spargers, membranes, nozzles, pumps, and tubes with inserts). A `ShearExposure` pass-through unit obtains representative shear stress from either a staged OpenFOAM CFD source contract (currently a completed smooth-pipe `bluecad/cfd_pipe` run via `(cfd_component_id, cfd_run_id)` reading `measurement.wall_shear_pa`, plus a typed `CfdShearSummaryV1` consumer contract for future Spec 477 generic field, MRF impeller, and trajectory summaries) or validity-guarded screening correlations in `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` (which refuse outside smooth-pipe/bare-impeller validity and point to CFD). It evaluates `wall_shear_stress` against the Spec 471 organism limit and computes per-passage survival `N_r / N_0 = (1 - phi)^n` using an explicit, separately recorded or fitted `phi` (`shear_damage_fraction_per_passage`) from the pinned biological parameter set (a `wall_shear_stress` threshold alone never determines `phi`). Damage penalises culture viability only when `returns_to_culture=True` (harvest paths display shear without penalising culture survival), and every native setting is visible, editable, source-tracked (`default | user | chat | local_model`), and wired through Process UI, steady/dynamic results, and `jarvis_process_read` / `jarvis_process_act`.

## Why

Maintainer direction `L20261209133919-d5e0` rejected an "unavailable culture damage" outcome and required connecting `centrifugal_pump_shear.py` to live Process runs with organism-card parameters and honest missing-data refusals. Maintainer directive `L20261210152929-a9d3` Q2 further specified that shear exposure must be geometry-agnostic (consuming CFD wall-shear/dissipation/MRF/trajectory summaries as they become available while keeping Blasius and Wichterle–Chisti strictly as validity-guarded screening correlations that refuse on tubes with inserts) and must only penalise cells returning to the culture. Directive `L20261210100849-533c` Lane A item 6 schedules `471 → 469 → 475`.

## Removes or replaces

Replaces the earlier prescribed-schedule-only draft in this file and resolves all Major and Minor findings from the `2026-12-12` adversarial review. Wires the orphaned `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` into live Process production code (no parallel shear-damage module).

## What you will see

- In Design → Process posso aggiungere un'unità `ShearExposure`, configurarne tutte le impostazioni native nell'inspector (sorgente di taglio CFD da run `bluecad/cfd_pipe` esistente, contratto riepilogo CFD generico futuro, oppure correlazione di screening per tubo liscio / girante centrifuga con rifiuto esplicito quando la geometria ha inserti o è fuori validità) e vedere la provenienza di ogni impostazione.
- Posso indicare se il flusso torna in coltura (`returns_to_culture`, attivo di default) o va a raccolta/scarico (dove lo sforzo di taglio resta visibile ma non penalizza la vitalità della coltura) e inserire separatamente nella libreria Biologia il parametro `phi` (`shear_damage_fraction_per_passage`), distinto dalla soglia `wall_shear_stress`.
- Dopo un run stazionario o dinamico vedo sforzo di taglio (con provenienza CFD o screening e stato di validità/copertura), passaggi `n`, frazione vitale `(1 - phi)^n` e frazione inattivata, oppure il messaggio esplicito `"questo dato manca, non posso calcolarlo"` quando mancano la soglia `wall_shear_stress` o `phi`; anche l'assistente può leggere e modificare tutte le impostazioni tramite `jarvis_process_read` e `jarvis_process_act` (con annulla).

## Code facts checked at `0db82b28`

- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py::pipe_wall_shear`, `backend/app/modules/photobioreactor/centrifugal_pump_shear.py::impeller_tip_shear`, `backend/app/modules/photobioreactor/centrifugal_pump_shear.py::solve_operating_point`, and `backend/app/modules/photobioreactor/centrifugal_pump_shear.py::passage_survival` implement pure equations with typed `backend/app/modules/photobioreactor/centrifugal_pump_shear.py::PumpShearRefused` errors and currently have zero production callers.
- `backend/app/modules/bio_models/service.py::_SYMBOL_UNITS` and `backend/app/modules/bio_models/service.py::edit_set_value` validate every parameter-set symbol against `_SYMBOL_UNITS` and `(?:K_j|Q_min)_\d+`; `shear_damage_fraction_per_passage` (`phi`) is not registered yet, and `backend/app/modules/bio_models/service.py::resolve_growth_model` resolves pinned immutable card/set revisions.
- `backend/app/modules/process_stack/draft_models.py::ParamSpec` supports only numeric `backend/app/modules/process_stack/draft_models.py::QuantityKind` entries (and `backend/app/modules/process_stack/draft_models.py::QUANTITY_UNITS` does not yet include `density`, `dynamic_viscosity`, or `rotational_speed`); `backend/app/modules/process_stack/draft_models.py::SetUnitParams` carries `values: dict[str, DraftQuantity]` and `options: dict[str, str | float | bool]`.
- `backend/app/modules/process_stack/draft.py::apply_op` converts every `SetUnitParams.values` entry via `_si`, restricts `SetUnitParams.options` to `PhotobioreactorT1` `optics_model`, and rejects `backend/app/modules/process_stack/draft_models.py::SetUnitModel` on any unit other than `PhotobioreactorT1`; `backend/app/modules/process_stack/draft.py::registry_projection` exports `UNIT_REGISTRY` to the UI.
- `backend/app/modules/process_stack/mixed_runtime.py::JARVIS_EVALUATORS` registers only `SpecifiedSeparator`, `PhotobioreactorT1`, and `StudioUnit`, and `backend/app/modules/process_stack/mixed_runtime.py::_call_evaluator` raises `JARVIS_EVALUATOR_MISSING` for any other `owner="jarvis_bio"` unit; `backend/app/modules/process_stack/mixed.py::fingerprint` hashes Jarvis evaluator versions and pins.
- `backend/app/modules/process_stack/dynamic_engine.py::_t1_reachable`, `backend/app/modules/process_stack/dynamic_engine.py::_topology`, `backend/app/modules/process_stack/dynamic_engine.py::prepare`, `backend/app/modules/process_stack/dynamic_engine.py::_network_runtime`, and `backend/app/modules/process_stack/dynamic_engine.py::_network_concentrations` hardcode the 7-type participating/algebraic unit set (`PhotobioreactorT1`, `HoldupTank`, `Mixer`, `Splitter`, `Pump`, `Recycle`, `SpecifiedSeparator`), and `backend/app/modules/process_stack/dynamic_engine.py::_manifest` pins immutable run metadata.
- `backend/app/modules/process_stack/results_view.py::build` and `backend/app/modules/process_stack/draft.py::run_results` assemble steady solve results; `backend/app/modules/process_stack/dynamic_routes.py::router` and `backend/app/modules/process_stack/dynamic_jobs.py::read_manifest` serve dynamic run projections.
- `backend/app/modules/workspace_actions/models.py::ProcessAction`, `backend/app/modules/workspace_actions/models.py::SetValue`, `backend/app/modules/workspace_actions/models.py::SetUnitModel`, `backend/app/modules/workspace_actions/service.py::_process_ops`, `backend/app/modules/workspace_actions/service.py::surface_brief`, `backend/app/modules/workspace_actions/service.py::_process_object_brief`, `backend/app/modules/agents/hermes/broker_mcp.py::_PROCESS_ACT_TOOL`, and `backend/app/modules/ai/thread_service.py::_guard_tool_shaped_output` define Process AI actions without `set_unit_params`; `set_value` rejects non-`Quantity` unit parameters and `set_unit_model` permits `PhotobioreactorT1` only.
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_run_dir` stores pipe runs under `design_cfd_runs/{component_id}/{run_id}`, and `backend/app/modules/bluecad/cfd_pipe/case_runs.py::measure_run` emits `wall_shear_pa` (`wall_shear_method="developed_pipe_force_balance"`), `pressure_gradient_pa_m`, `reynolds`, and `case_manifest_digest` (no `tau_w_pa`, `tau_max_pa`, `epsilon_p95_m2_s3`, or trajectory outputs exist today); `backend/app/modules/bluecad/cfd_pipe/run_quality.py::run_quality` computes `label` and `coverage`.
- `frontend/src/stages/ProcessDraftEditor.tsx::TAG_PREFIX`, `frontend/src/components/process/RunResults.tsx::ResultsWorkspace`, `frontend/src/components/process/resultsLayout.ts::resultsLayout`, `frontend/src/components/process/BiologyModelLibrary.tsx::BiologyModelLibrary`, `frontend/src/components/dynamic/RunResultsView.tsx::RunResultsView`, `frontend/src/api/processDraft.ts::DraftObject`, `frontend/src/api/bioModels.ts::BioSet`, and `frontend/src/components/dynamic/dynamicApi.ts::getDynamicManifest` own the Process editor, steady/dynamic results, and biology parameter UI.
- Prerequisite Spec 471 (`docs/specs/471-organism-tolerance-cards.md`, `Status: ready`) is not yet landed in this tree (`quantity_limits.py`, parameter-set `quantity_limits`, and `GET /dynamic/runs/{job_id}/limit-checks` are still absent).

## Capability map entries touched

- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py`: `orphan` → `wired` (called by `process_stack/shear_exposure.py` for validity-guarded screening and `passage_survival`).
- `backend/app/modules/bio_models`: `wired` (adds `shear_damage_fraction_per_passage` (`phi`) parameter symbol and `resolve_shear_parameters`, consumed by `process_stack/shear_exposure.py` and `BiologyModelLibrary.tsx`).
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py`: `wired` (adds `list_workspace_pipe_runs` read helper for CFD run selection and provenance resolution).
- `backend/app/modules/process_stack` (`shear_exposure.py`, `draft_models.py`, `draft.py`, `draft_routes.py`, `mixed.py`, `mixed_runtime.py`, `results_view.py`, `dynamic_engine.py`, `dynamic_jobs.py`, `dynamic_routes.py`): `wired` (`ShearExposure` unit, steady evaluator & `results_view["shear_exposure"]`, `GET /workspaces/{workspace_id}/process/drafts/cfd-runs`, `GET /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/shear-exposure`, consumed by Process UI and `jarvis_process_act` / `jarvis_process_read`).

## Scope

In scope:
1. **Separate organism `phi` and threshold parameters (`backend/app/modules/bio_models`)**:
   - **Threshold vs damage probability rule**: a `wall_shear_stress` threshold (`quantity_limits["wall_shear_stress"]` from Spec 471) alone **never** determines or implies per-passage damage probability `phi`. `phi` must be explicitly recorded or fitted from experimental/literature evidence in the organism parameter set.
   - Register `"shear_damage_fraction_per_passage": "1"` in `bio_models/service.py::_SYMBOL_UNITS` and `"[0, 1]"` in `_SYMBOL_RANGES`. In `edit_set_value`, enforce `0.0 <= canonical_value <= 1.0` for `shear_damage_fraction_per_passage` (raising `BioModelError("value_out_of_range", ...)` otherwise).
   - Add `bio_models/service.py::resolve_shear_parameters(workspace_id, card_id, revision, digest) -> dict[str, Any]` using the same immutable card/set digest verification as `resolve_growth_model` (without requiring growth-form completeness if a card is used only for shear), returning `card`, `set`, `phi` (`{value: float, state: str, basis_ref: dict | None, verification: dict | None} | None`), and `wall_shear_stress_limit` (from Spec 471 `parameter_set["quantity_limits"].get("wall_shear_stress")`).
   - Expose `shear_damage_fraction_per_passage` in `BiologyModelLibrary.tsx` (`keyLabel` and `symbols`) so operators can enter, edit, verify, and review `phi` with literature provenance.
2. **`ShearExposure` unit, storage, model pin, and setting provenance (`draft_models.py`, `draft.py`, `draft_routes.py`)**:
   - Extend `QuantityKind` and `QUANTITY_UNITS` in `draft_models.py` with `"density": ("kg/m3", ("kg/m3", "g/cm3"))`, `"dynamic_viscosity": ("Pa*s", ("Pa*s", "mPa*s"))`, and `"rotational_speed": ("1/s", ("rpm", "1/s"))`, and handle their SI conversions in `draft.py::_si` and `draft.py::convert_si` (`rpm <-> 1/s` via `60.0` so rotational speed `N` matches `centrifugal_pump_shear.py` rev/s directly).
   - Add `OptionSpec(key, label, kind: Literal["enum", "boolean", "string"], choices, default, modes)` to `draft_models.py` so `ParamSpec` remains strictly numeric (`QuantityKind`) while `UnitSpec.options` declares non-numeric native unit options stored in `unit["options"]` and projected in `draft.py::registry_projection`.
   - Register `ShearExposure` in `draft_models.py::UNIT_REGISTRY` (`owner="jarvis_bio"`, `culture_rule="pass_through"`, `inlets=("inlet",)`, `outlets=("outlet",)`, `required_inlets=1`, `modes={"evaluate": "evaluate"}`):
     - **Numeric `params` (`ParamSpec`, stored in `unit["params"]` via `_si` with `QuantitySource`)**:
       - `pipe_diameter` (`length`, `> 0`)
       - `pipe_length` (`length`, `> 0`, default `1.0` m)
       - `impeller_diameter` (`length`, `> 0`)
       - `impeller_rpm` (`rotational_speed`, `> 0`)
       - `k_minor` (`dimensionless`, `>= 0`, default `0.0`)
       - `fluid_density` (`density`, `> 0`, optional override)
       - `fluid_viscosity` (`dynamic_viscosity`, `> 0`, optional override)
       - `culture_volume` (`volume`, `> 0`, optional override)
       - `exposure_hours` (`time`, `>= 0`, required for steady runs when no dynamic scenario duration applies)
     - **Non-numeric `options` (`OptionSpec`, stored in `unit["options"]`)**:
       - `source_kind`: enum `("screening_smooth_pipe", "screening_bare_impeller", "cfd_pipe_run", "cfd_summary")`, default `"screening_smooth_pipe"`
       - `geometry_family`: enum `("smooth_circular_pipe", "bare_centrifugal_impeller", "pipe_with_inserts", "bend_or_valve", "sparger_or_nozzle", "membrane_module", "other_complex")`, default `"smooth_circular_pipe"`
       - `has_inserts`: boolean, default `False`
       - `returns_to_culture`: boolean, default `True`
       - `cfd_component_id`: string (nullable, default `None`; required when `source_kind in {"cfd_pipe_run", "cfd_summary"}`)
       - `cfd_run_id`: string (nullable, default `None`; required when `source_kind == "cfd_pipe_run"`)
       - `cfd_summary_id`: string (nullable, default `None`; required when `source_kind == "cfd_summary"`)
       - `pump_catalog_rpm`: enum `("none", "1450", "2950")`, default `"none"`
   - Extend `draft.py::apply_op`:
     - Populate default `options` and `setting_sources` (`"default"`) when `AddUnit` creates a `ShearExposure`.
     - Validate `SetUnitParams.options` for `ShearExposure` against `spec.options` (type, choices, non-empty trimmed IDs or `None`), and update `unit["setting_sources"][key]` (`"user"` on direct API/UI patch, `"chat"` when applied from `workspace_actions`, `"local_model"` when attributed by a local model proposal).
     - Permit `SetUnitModel` on `unit["type"] in {"PhotobioreactorT1", "ShearExposure"}` (retaining the refusal for all other unit types). When `ShearExposure` has no explicit `unit["model"]`, evaluation resolves the unique biological model card pinned on the connected culture component (raising `SHEAR_CARD_AMBIGUOUS` if multiple distinct cards exist on the connected component without an explicit pin on the `ShearExposure` unit).
   - Add `GET /workspaces/{workspace_id}/process/drafts/cfd-runs` in `draft_routes.py` backed by `case_runs.list_workspace_pipe_runs(workspace_id)` (scanning `design_cfd_runs/*/*/run.json` cleanly) so the Process inspector and AI read view can list `(component_id, run_id)` pairs with `state`, `wall_shear_pa`, `reynolds`, `quality_label`, `contract_digest`, and `geometry_digest`.
3. **Staged CFD & screening evaluator (`backend/app/modules/process_stack/shear_exposure.py`)**:
   - **Stage A — `cfd_pipe_run` (current OpenFOAM `bluecad/cfd_pipe` runs)**:
     - Reads `case_runs.read_run(workspace_id, cfd_component_id, cfd_run_id)`. Never relies on `run_id` alone and never claims non-existent field (`tau_w_pa`, `tau_max_pa`, `epsilon_p95_m2_s3`) or trajectory outputs.
     - Refuses (`status="refused"`, `refusal_code="SHEAR_CFD_RUN_INVALID"`) if `state != "finished"`, `kind != "pipe"`, `measurement.status != "measured"`, `measurement.wall_shear_pa` is missing/non-finite, or `quality.label in {"not_usable", "unchecked"}`.
     - Maps `shear_stress_pa = float(measurement["wall_shear_pa"])`, sets `shear_stress_max_pa = None` and `dissipation_p95_m2_s3 = None` (`not_reported`), and records full provenance (`cfd_component_id`, `cfd_run_id`, `wall_shear_method="developed_pipe_force_balance"`, `case_manifest_digest`, `contract_digest`, `geometry_digest`, `quality_label`).
     - Attaches non-blocking caveats/warnings if `quality.label == "usable_with_warnings"` (`SHEAR_CFD_COVERAGE_WARNING`) or if the solved Process flow/fluid deviates from the CFD `contract` (`flow_rate_m3_s`, `fluid.density_kg_m3`, `fluid.dynamic_viscosity_pa_s`) by more than 10% (`SHEAR_CFD_OPERATING_POINT_MISMATCH`).
   - **Stage B — `cfd_summary` (typed consumer contract for future Spec 477 stage 2–4 generic CFD outputs)**:
     - Defines `CfdShearSummaryV1` (`schema_version="cfd_shear_summary_v1"`, `summary_kind: Literal["field_summary", "mrf_impeller", "trajectory_exposure"]`, `component_id`, `run_id`, `geometry_digest`, `solver_id`, `tool_versions`, `wall_shear_mean_pa: float | None`, `wall_shear_max_pa: float | None`, `representative_shear_pa: float`, `dissipation_p95_m2_s3: float | None`, `trajectory_pass_shear_p95_pa: float | None`, `coverage_verdict: Literal["usable", "usable_with_warnings", "unchecked", "not_usable"]`, `unmodeled_effects: list[str]`, `summary_digest`).
     - Verifies `summary_digest` and refuses `coverage_verdict in {"not_usable", "unchecked"}`. Until Spec 477 stages 2–4 ship a writer, selecting `cfd_summary` without a verified summary artifact returns `status="missing_data"` (`refusal_code="SHEAR_CFD_SUMMARY_MISSING"`) pointing to Spec 477 / `cfd_pipe_run` — never inventing field or trajectory values.
   - **Screening correlations (`screening_smooth_pipe`, `screening_bare_impeller`)**:
     - `screening_smooth_pipe` requires `has_inserts is False` and `geometry_family == "smooth_circular_pipe"`, and calls `centrifugal_pump_shear.pipe_wall_shear` (`2.5e3 <= Re <= 1.0e5`).
     - `screening_bare_impeller` requires `has_inserts is False` and `geometry_family == "bare_centrifugal_impeller"`, and calls `centrifugal_pump_shear.impeller_tip_shear` (or `solve_operating_point` when `pump_catalog_rpm in {"1450", "2950"}`).
     - Any violation (`has_inserts=True`, mismatched `geometry_family`, or `PumpShearRefused`) returns `status="refused"`, `refusal_code="SHEAR_CORRELATION_OUTSIDE_VALIDITY"` with an explicit message pointing to OpenFOAM CFD (`validate_document` also surfaces this as a non-blocking `warning` finding so the UI banner shows immediately before running).
   - **Deterministic parameter fallback rules** (every resolved value records its exact source in `settings_snapshot`):
     - `Q`: from solved inlet stream (`mass_flow_kg_s / density`) in steady runs, or `topology["flows"]` / interval flow in dynamic runs. Missing/non-positive `Q` yields `status="missing_data"`.
     - `fluid_density`: explicit `unit["params"]["fluid_density"]` (`user`/`chat`/`local_model`), else solved `inlet["density_kg_m3"]` (`source="inlet_stream"`) or dynamic `scenario["water_density_kg_m3"]` (`source="scenario"`). Missing yields `status="missing_data"`.
     - `fluid_viscosity`: explicit `unit["params"]["fluid_viscosity"]`, else CoolProp pure-water dynamic viscosity at stream/scenario temperature & pressure via `process_stack/properties.py` (`source="coolprop_water"` with seawater-approximation caveat). Missing T/CoolProp failure yields `status="missing_data"`.
     - `culture_volume`: explicit `unit["params"]["culture_volume"]`, else total liquid volume of the uniquely coupled PBR/HoldupTank culture loop (`source="coupled_loop"`). If ambiguous (multiple disconnected loops) or absent, yields `status="missing_data"`.
     - `exposure_hours`: in dynamic runs, scenario duration `(end_epoch - start_epoch) / 3600.0` (`source="scenario"`); in steady runs, explicit `unit["params"]["exposure_hours"]` (no silent default; missing yields `status="missing_data"`).
   - **Per-passage survival, Spec 471 limit check, and culture-return rule**:
     - Evaluates `wall_shear_stress` via Spec 471 `quantity_limits.evaluate_quantity_limit("wall_shear_stress", ...)` whenever `shear_stress_pa` is computed.
     - If either `wall_shear_stress` limit or `phi` is missing from the pinned organism parameter set, returns `status="missing_data"`, `refusal_code="SHEAR_DATA_MISSING"`, `surviving_fraction=None`, `inactivated_fraction=None`, `culture_viability_penalty_applied=False`, and message `"this data is missing, I cannot calculate it"` (Italian UI copy `"questo dato manca, non posso calcolarlo"`), naming the missing parameter(s) — never defaulting `phi=0` or rendering a pass label.
     - When both `shear_stress_pa` and `phi` are present, computes `centrifugal_pump_shear.passage_survival(q_m3_h=..., volume_m3=..., exposure_hours=..., damage_fraction_per_passage=phi)`:
       - When `returns_to_culture=True`: `culture_viability_penalty_applied=True`, `surviving_fraction=(1 - phi)^n`, `inactivated_fraction=1 - surviving_fraction`.
       - When `returns_to_culture=False` (harvest / side-stream discharge): `culture_viability_penalty_applied=False`, `shear_stress_pa` and `limit_check` remain reported, while culture-level survival aggregation excludes this unit's penalty.
   - **Canonical `ShearExposureResultRead` schema**:
     `{unit_tag: str, unit_id: str, status: "evaluated"|"refused"|"missing_data"|"not_evaluated", ui_tone: "ok"|"warning"|"danger"|"neutral", source_kind: str, geometry_family: str, has_inserts: bool, returns_to_culture: bool, culture_viability_penalty_applied: bool, shear_stress_pa: float | None, shear_stress_max_pa: float | None, dissipation_p95_m2_s3: float | None, reynolds: float | None, flow_m3_h: float | None, culture_volume_m3: float | None, exposure_hours: float | None, passages: float | None, phi: float | None, phi_state: str | None, surviving_fraction: float | None, inactivated_fraction: float | None, limit_check: LimitCheckRead | None, refusal_code: str | None, message: str, missing_fields: list[str], provenance: dict[str, Any], settings_snapshot: dict[str, Any], caveats: list[str]}`.
4. **Steady flowsheet pass-through & results (`mixed.py`, `mixed_runtime.py`, `results_view.py`)**:
   - Register `"ShearExposure"` in `mixed_runtime.py::JARVIS_EVALUATORS` with evaluator `_evaluate_shear_exposure` returning a pass-through `JarvisUnitEvaluation` (`outlets={"outlet": copy.deepcopy(inlet)}`, `culture_generation={}`, `culture_generation_allowance={}`, `result={"owner": "jarvis_bio", "calculated": True, "evaluator": "jarvis.shear_exposure", "version": 1, "shear_exposure": <ShearExposureResultRead>, "reported": ...}`). During `context.validation=True` (Validate) or un-flashed tear iterates (`density is None`), pass `inlet` through cleanly without blocking convergence.
   - Update `mixed.py::fingerprint` to include `evaluators["ShearExposure"]` and pinned card/CFD digests for `ShearExposure` units so edits or re-pins mark prior steady results stale.
   - In `results_view.py::build(run, document)`: collect `"shear_exposure": dict[str, ShearExposureResultRead]` from `run["units"]` (re-evaluating against the run's revision document when needed), and prepend non-blocking warning findings (`SHEAR_CORRELATION_OUTSIDE_VALIDITY`, `SHEAR_DATA_MISSING`, `SHEAR_CFD_RUN_INVALID`, `QUANTITY_LIMIT_EXCEEDED`) into `findings` without failing solve outcome.
5. **Dynamic topology pass-through, manifest pinning, and routes (`dynamic_engine.py`, `dynamic_jobs.py`, `dynamic_routes.py`)**:
   - Add `"ShearExposure"` to the supported algebraic pass-through set in `dynamic_engine.py::_t1_reachable`, `_topology` (enforcing single inlet/single outlet and `Q_in - Q_out = 0`), `prepare` (`supported_algebraic`), `_network_runtime` (`algebraic_types`), and `_network_concentrations` (single-outlet pass-through).
   - In `dynamic_engine.py::prepare`, resolve and freeze each `ShearExposure` unit's settings, resolved organism card shear pin (`phi`, `wall_shear_stress_limit`, card/set digests), and resolved CFD run/summary snapshot & digest into `Snapshot.payload["shear_exposures"]` and `manifest.json["shear_exposures"]` (`_manifest`).
   - Add `GET /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/shear-exposure` in `dynamic_routes.py` backed by `dynamic_jobs.read_shear_exposure(workspace_id, draft_id, job_id)` reading strictly from the run's pinned `manifest.json` + `flow_log` (`input.json`), returning `ShearExposureRunRead`:
     `{job_id: str, draft_id: str, scenario_id: str, status: "ok"|"not_applicable"|"legacy_unpinned", exposure_hours: float, units: dict[str, ShearExposureResultRead], summary: {evaluated: int, refused: int, missing_data: int, not_evaluated: int, culture_penalised_units: int, harvest_only_units: int, combined_culture_surviving_fraction: float | None}}`.
   - `combined_culture_surviving_fraction` multiplies `surviving_fraction` only over `returns_to_culture=True` units, and is `None` if any `returns_to_culture=True` unit has `status in {"refused", "missing_data"}` (never defaulting missing survival to `1.0`).
   - Connect `ShearExposure` `limit_check` outputs into Spec 471's `GET /dynamic/runs/{job_id}/limit-checks` so `wall_shear_stress` upgrades from Spec 471's `not_evaluated` placeholder to `within` / `exceeded` when a `ShearExposure` unit evaluates it.
6. **AI tool wiring (`workspace_actions`, `broker_mcp.py`, `thread_service.py`)**:
   - Numeric `ShearExposure` parameters (`pipe_diameter`, `pipe_length`, `impeller_diameter`, `impeller_rpm`, `k_minor`, `fluid_density`, `fluid_viscosity`, `culture_volume`, `exposure_hours`) use the existing `set_value` op (`SetValue` with `Quantity`).
   - Add `SetUnitOptions` (`op: Literal["set_unit_options"]`, `unit: Tag`, `options: dict[str, str | bool | None]`) to `workspace_actions/models.py::ProcessAction`, `_PROCESS_ACT_TOOL` `oneOf` schema in `broker_mcp.py`, `thread_service.py` line 1219, and `workspace_actions/service.py` (`surface_brief`, `_action_summary`, `_unique_actions`, `_process_ops`) translating to `draft_models.SetUnitParams(unit=..., options=...)` and marking `setting_sources` as `"chat"` (undoable via Process draft revision undo).
   - Extend `workspace_actions/service.py::_process_ops` (`set_unit_model`) to permit `ShearExposure` alongside `PhotobioreactorT1`.
   - Extend `workspace_actions/service.py::_process_object_brief` and `surface_brief` (`jarvis_process_read`) to return `options`, `model`, `setting_sources`, and steady/dynamic `shear_exposure` result summaries within `BRIEF_TEXT_LIMIT`.
7. **Frontend UI**:
   - `frontend/src/stages/ProcessDraftEditor.tsx`: add `ShearExposure: "SE"` to `TAG_PREFIX` and dispatch `unit.type === "ShearExposure"` to `ShearExposureInspector`.
   - `frontend/src/components/process/ShearExposureInspector.tsx` (new): edit all numeric `params`, non-numeric `options`, CFD `(component_id, run_id)` picker (via `GET /process/drafts/cfd-runs`), organism card pin, `returns_to_culture` toggle, immediate insert-refusal banner pointing to CFD, and per-setting source badges (`default | user | chat | local_model`).
   - `frontend/src/components/process/BiologyModelLibrary.tsx` & `frontend/src/api/bioModels.ts`: expose `shear_damage_fraction_per_passage` (`phi`) alongside Spec 471 `quantity_limits`.
   - `frontend/src/components/process/RunResults.tsx` & `frontend/src/components/process/resultsLayout.ts` & `frontend/src/api/processDraft.ts`: add steady `"Shear exposure"` view/section rendering `shear_exposure` results (provenance, refusal banner, `n`, `(1 - phi)^n`, harvest non-penalty badge, `"questo dato manca, non posso calcolarlo"`).
   - `frontend/src/components/dynamic/RunResultsView.tsx` & `frontend/src/components/dynamic/dynamicApi.ts`: fetch and render `GET /dynamic/runs/{job_id}/shear-exposure`.
   - Regenerate `frontend/src/api/generated`.

Out of scope (binding non-goals):
- Any database schema migration or new SQLite table.
- Seeding organism-specific shear thresholds or `phi` values in the public repository.
- Implementing MRF moving-reference-frame OpenFOAM meshing, arbitrary-body 3D wall-shear extraction, or Lagrangian particle tracking itself (Spec 477 stages 2–4; this spec defines the typed `CfdShearSummaryV1` consumer contract only).
- Modifying DWSIM steady solver convergence or failing a steady/dynamic run when shear data or `phi` is missing.

## Files likely touched

- `backend/app/modules/photobioreactor/centrifugal_pump_shear.py` (minor helper exports if needed; retains all existing equations)
- `backend/app/modules/bio_models/service.py`, `backend/app/modules/bio_models/routes.py`
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py`
- `backend/app/modules/process_stack/shear_exposure.py` (new)
- `backend/app/modules/process_stack/draft_models.py`, `backend/app/modules/process_stack/draft.py`, `backend/app/modules/process_stack/draft_routes.py`, `backend/app/modules/process_stack/mixed.py`, `backend/app/modules/process_stack/mixed_runtime.py`, `backend/app/modules/process_stack/results_view.py`, `backend/app/modules/process_stack/dynamic_engine.py`, `backend/app/modules/process_stack/dynamic_jobs.py`, `backend/app/modules/process_stack/dynamic_routes.py`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`
- `backend/app/modules/agents/hermes/broker_mcp.py`, `backend/app/modules/ai/thread_service.py`
- `frontend/src/api/generated` (regenerated), `frontend/src/api/processDraft.ts`, `frontend/src/api/bioModels.ts`, `frontend/src/components/dynamic/dynamicApi.ts`
- `frontend/src/stages/ProcessDraftEditor.tsx`, `frontend/src/components/process/ShearExposureInspector.tsx` (new), `frontend/src/components/process/BiologyModelLibrary.tsx`, `frontend/src/components/process/RunResults.tsx`, `frontend/src/components/process/resultsLayout.ts`, `frontend/src/components/dynamic/RunResultsView.tsx`
- `backend/tests/test_shear_exposure_469.py` (new)
- `frontend/tests/469-shear-exposure.mjs` (new, registered in `frontend/package.json`)
- `e2e/shear_exposure_walk.mjs` (new)

## Design constraints

- **No hidden settings**: every native numeric and non-numeric setting of `ShearExposure` is visible and editable in the UI and via `jarvis_process_act` (`set_value` + `set_unit_options` + `set_unit_model`) with its source recorded.
- **No threshold-to-`phi` inference**: a `wall_shear_stress` threshold never determines or substitutes for `phi`; both are separately stored and checked.
- **Honest CFD capability boundary**: `cfd_pipe_run` consumes `(cfd_component_id, cfd_run_id)` and `measurement.wall_shear_pa` only; absent 3D/trajectory outputs stay `None` (`not_reported`) until Spec 477 stages 2–4 supply verified `CfdShearSummaryV1` artifacts.
- **Validity honesty**: screening correlations (`Blasius`, `Wichterle–Chisti`) MUST refuse with `SHEAR_CORRELATION_OUTSIDE_VALIDITY` on `has_inserts=True` or mismatched `geometry_family` and point to CFD.
- **No fabricated damage**: missing organism `wall_shear_stress` limit or `phi` returns `status="missing_data"` with explicit message and never renders `0%` damage or a pass badge; `combined_culture_surviving_fraction` is `None` when any `returns_to_culture=True` unit is missing/refused.
- **Harvest-path principle**: `returns_to_culture=False` computes and displays shear without setting `culture_viability_penalty_applied=True` or reducing culture survival.
- **Single limit evaluator**: `wall_shear_stress` limit checking delegates to Spec 471 `quantity_limits.evaluate_quantity_limit`.
- **Immutable dynamic run pin**: dynamic `/shear-exposure` reads only the run's pinned `manifest.json` + `flow_log`, never live draft/library/CFD heads.

## Acceptance criteria

1. A `ShearExposure` unit can be added and configured in a Process draft (via UI `ShearExposureInspector` and `jarvis_process_act` `add_unit` + `set_value` + `set_unit_options` + `set_unit_model`, with working undo) with every setting source recorded (`default | user | chat | local_model`).
2. `bio_models` accepts, validates (`[0, 1]`), revisions, verifies, and resolves `shear_damage_fraction_per_passage` (`phi`) separately from Spec 471 `quantity_limits["wall_shear_stress"]`.
3. Screening mode (`screening_smooth_pipe` / `screening_bare_impeller`) reproduces S04 (Michels et al. 2016) Blasius, Wichterle–Chisti, and `(1 - phi)^n` reference values from `centrifugal_pump_shear.py`, and refuses with `SHEAR_CORRELATION_OUTSIDE_VALIDITY` pointing to CFD when `has_inserts=True`, `geometry_family` is non-smooth/complex, or Reynolds bounds are violated without crashing steady or dynamic solves.
4. CFD pipe mode (`cfd_pipe_run`) resolves `(cfd_component_id, cfd_run_id)` via `bluecad/cfd_pipe/case_runs.py`, reads `measurement.wall_shear_pa` with full provenance and `run_quality` checks (refusing `not_usable`/`unchecked`/`unmeasured` runs), leaves absent 3D/dissipation fields as `None`, computes `passage_survival`, and evaluates `wall_shear_stress` via Spec 471 `quantity_limits` in both steady `results_view.build()["shear_exposure"]` and dynamic `GET /dynamic/runs/{job_id}/shear-exposure` + `/limit-checks`.
5. `cfd_summary` mode validates `CfdShearSummaryV1` digests when an artifact is present and returns honest `missing_data` when absent.
6. Missing organism `wall_shear_stress` limit or `phi` returns `status="missing_data"` with explicit missing-data message (`"this data is missing, I cannot calculate it"` / `"questo dato manca, non posso calcolarlo"`), never rendering a pass label or zero damage.
7. Setting `returns_to_culture=False` (harvest path) computes and reports shear stress while setting `culture_viability_penalty_applied=False` and excluding the unit from `combined_culture_surviving_fraction`.
8. `scripts/gen_modules.py` reports `centrifugal_pump_shear.py` as `wired` (zero new orphans) and `scripts/generate_frontend_contracts.py --check` passes.
9. Clean-profile AI browser walk (`e2e/shear_exposure_walk.mjs`) from `/` via visible controls adds a `ShearExposure` unit, enters `phi` in Biology, verifies the insert-refusal banner, switches to a valid source, runs, and verifies shear/survival output, harvest non-penalty, and missing-data honesty with zero page errors and zero HTTP 5xx.

## Required tests

- `backend/tests/test_shear_exposure_469.py`: `bio_models` `shear_damage_fraction_per_passage` CRUD/range/resolution; `draft` `ShearExposure` `params` + `options` + `SetUnitModel` + `setting_sources`; S04 Michels et al. 2016 numerical parity (`pipe_wall_shear`, `impeller_tip_shear`, `passage_survival`); `has_inserts=True` refusal pointing to CFD; `cfd_pipe_run` lookup by `(component_id, run_id)` + `wall_shear_pa` + `run_quality` gating + operating-point mismatch warning; `cfd_summary` digest validation & missing-artifact honesty; steady `mixed_runtime` pass-through + `results_view["shear_exposure"]`; dynamic `_topology` pass-through + `manifest` immutability + `/shear-exposure` + `/limit-checks`; `returns_to_culture=False` non-penalty; `jarvis_process_read` + `jarvis_process_act` (`set_value`, `set_unit_options`, `set_unit_model`) + undo.
- `frontend/tests/469-shear-exposure.mjs`: static assertions for `ShearExposureInspector`, `BiologyModelLibrary` `phi` field, `RunResults` & `RunResultsView` shear sections, insert refusal banner, `returns_to_culture` toggle, and `"questo dato manca, non posso calcolarlo"` copy.

## Public validation reference

Michels, M. H. A., van der Goot, A. J., Vermuë, M. H., & Wijffels, R. H. (2016), *Cultivation of shear stress sensitive and tolerant microalgal species in a tubular photobioreactor equipped with a centrifugal pump*, J. Appl. Phycol. 28:53–62 (DOI: `10.1007/s10811-015-0559-8`), pp. 56, 59–60 (Blasius wall shear `C_f = 0.0791 Re^-1/4`, Wichterle–Chisti impeller tip shear `tau_imp = 6.30 eta N Re_L^0.5`, and passage survival `N_r / N_0 = (1 - phi)^n`).

## Definition of done

Test gate green (`ruff`, `pytest`, `npm run build`, `generate_frontend_contracts.py --check`, `gen_modules.py`, `check_typecheck_ratchet.py`), browser walk evidence attached, severe diff review GO, STATUS row updated.
