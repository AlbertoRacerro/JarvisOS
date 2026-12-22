# 505 — CFD result to Process parameter link

Status: draft
Depends on: 491 (Spec 502 observables join as later registry rows)
Per il maintainer: porta un risultato verificato della simulazione di flusso dentro Process come valore collegato, con origine visibile e blocco se la geometria cambia.

## Goal

A finished, qualified generic CFD run can publish a named scalar observable as a versioned, explicit binding to one parameter of one Process unit. The engineer creates the binding in Process, sees on that parameter which run, settings and logs the value came from, and sees the binding go stale and block the Process result when the geometry, mesh, flow settings or the run change. This is Spec 477 stage 4 "Process link", delivered as a thin slice: one observable that exists today, bound to one Process parameter that exists today, end to end. Later slices add observables as their producers appear.

## Why

Spec 477 stage 4 requires that qualified CFD outputs reach dynamic Process only through a versioned, explicit mapping with units, validity range, skipped effects, settings source and error/log links, and that a changed geometry never leaves an old value in Process. Today a Process value that came from CFD cannot be traced and cannot go stale on its own. Spec 504 stage 4 already refuses to bind anything until a concrete consumer, units and an end-to-end round trip exist; this spec supplies the generic binding contract that 504 and later producers reuse, and proves it on the one case that needs no new solver work.

## Removes or replaces

Nothing is deleted. The smooth-pipe hydraulics pin (`UnitHydraulicsPin`, kind `cfd_reduced_model`) and the `ShearExposure` options `cfd_pipe_run` and `cfd_summary` keep their scope and behaviour. This spec adds the path for generic runs (`kind="generic_flow"`) that none of them reads. `CfdShearSummaryV1` has a loader but no writer in the code; wiring it to generic runs is a later slice, not part of this one.

## What you will see

1. In Process scegli un'unità (per esempio una valvola), apri il parametro "caduta di pressione" e premi "Collega a risultato CFD": vedi l'elenco delle simulazioni di flusso concluse e idonee del progetto.
2. Dopo il collegamento il parametro mostra valore, unità, simulazione di origine, impostazioni con la loro fonte, effetti non modellati e link a log ed errori; da lì puoi aprire la simulazione in Design → CFD → Physics, cambiare un'impostazione e rilanciare.
3. Se modifichi la geometria, la mesh, le impostazioni di flusso o la simulazione collegata, il parametro diventa "non aggiornato" con il motivo, e il calcolo di Process non usa quel valore finché non lo ricolleghi.

## Code facts checked at `3792224a`

CFD side (what a run records and how staleness is computed):

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::GenericFlowExecution` is the result record merged into `run.json`: it carries `solver_mode`, `settings` (`values` and per-field `sources`), `setup_digest`, `mesh_run_id`, `candidate_digest`, `mesh_setup_digest`, `tool_versions`, `residual_converged`, `final_time`, `observables`, `observable_errors` and `coverage`.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::parse_generic_flow_observables` produces the observables as plain floats or `None`; the unit is only in the key suffix (`pressure_drop_pa`, `max_wall_shear_pa`, `mass_flow_in_kg_s`, `inlet_temp_k`) and there is no unit field. It sets `pressure_drop_kind` to `static_delta_p` (`simpleFoam`) or `piezometric_delta_p_rgh` (`buoyantBoussinesqSimpleFoam`), and computes `mass_imbalance_rel` as `abs(phi_in + phi_out) / max(abs(phi_in), 1e-15)`.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::_read_wall_shear_pa` returns the maximum wall shear over wall faces (times `rho_ref`), not a mean. There is no mean wall shear, shear rate, residence time, holdup or mean velocity producer in `backend/app/modules/bluecad/cfd_pipe/` (grep for `residence` and `holdup` finds none).
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::generic_flow_coverage` emits the Spec 470 manifest; each entry has `state`, `status`, `detail` and `affected_outputs`, and the unmodelled entries in `UNMODELLED_COMMON` list affected observables by key (for example `pressure_drop_pa`).
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_generic_flow_run` writes `run.json` with `kind="generic_flow"`, `settings`, `setup_digest`, `mesh_run_id`, `candidate_digest`, `mesh_setup_digest` and `qualifies_publication: False`; `backend/app/modules/bluecad/cfd_pipe/case_runs.py::_perform_generic_flow` merges the execution payload and sets `state` to `finished`, `failed` or `stopped`; `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_generic_flow_run` reads one run; `backend/app/modules/bluecad/cfd_pipe/case_runs.py::read_events` and the run's `events.jsonl` carry logs and residuals.
- No generic run carries a validation or qualification verdict: `qualifies_publication` is always `False` and `generic_flow_execution.py` contains no verdict field. "Qualified" for this spec therefore has to be defined from recorded fields (see Design constraints), not read from a stored flag.
- `backend/app/modules/workspaces/design_generic_cfd.py::_generic_run_context` reads the current candidate digest, mesh setup digest, saved generic setup digest and saved mesh run id from SQLite; `backend/app/modules/workspaces/design_generic_cfd.py::_with_run_staleness` compares them with the run record and returns `stale_reasons` among `geometry_changed`, `geometry_missing`, `geometry_unreadable`, `mesh_setup_changed`, `mesh_setup_missing`, `setup_changed`, `setup_missing`, `mesh_run_changed`. Staleness is computed on every read and is not stored in the run.
- Spec 502 (`ready`, not merged at this commit) has no `euler_euler_execution.py` in `backend/app/modules/bluecad/cfd_pipe/`; its observables (`mean_gas_holdup`, `superficial_gas_velocity_m_s`, `pressure_drop_pa` labelled piezometric) do not exist in code yet.

Process side (parameters, units, provenance):

- `backend/app/modules/process_stack/draft_models.py::ParamSpec` declares a parameter with `key`, `kind`, bounds and `modes`; `backend/app/modules/process_stack/draft_models.py::UNIT_REGISTRY` lists unit types. `UNIT_REGISTRY["Valve"]` has `pressure_drop` of kind `pressure_difference` (mode `pressure_drop`, `minimum_si=0.0`); a heater/cooler family built at `draft_models.py` line 142 has the same key and kind. `UNIT_REGISTRY["PhotobioreactorT1"]` has `liquid_velocity` of kind `velocity`.
- `backend/app/modules/process_stack/draft_models.py::QUANTITY_UNITS` maps each `kind` to its SI storage unit and the offered display units (`pressure_difference` → `Pa`; `velocity` → `m/s`). Process does not parse free unit strings for parameters: `backend/app/modules/process_stack/draft.py::_si` refuses a unit that is not offered for the kind (`unit_unsupported`) and converts through fixed tables, using pint only through `backend/app/modules/process_kernel/units.py` (`unit_registry`, `parse_unit_token`) in `quantity_limits.py` and for kinds without a table.
- A stored parameter is `{"si": float, "value": float, "unit": str}` plus an optional `source` (`backend/app/modules/process_stack/draft.py::_si` builds it; `backend/app/modules/process_stack/draft.py::_default_param` builds defaults).
- `backend/app/modules/process_stack/draft_models.py::QuantitySource` is an existing per-quantity provenance object: `kind` in `typed`, `literature`, `ingested`, `result`; `check_state` in `unchecked`, `source_checked`, `verified`, `flagged`, `stale`; `ref_id` and `label`. `DraftQuantity.source` carries it. No backend code writes `kind="result"` today; the frontend already renders it (`frontend/src/components/process/SourceChip.tsx`, `CHECK_STATE_LABELS`).
- Unit `setting_sources` (values `default`, `user`, `chat`, `local_model`) exist only for `ShearExposure` units (`backend/app/modules/process_stack/draft.py::apply_op`, `_setting_source_for`); other unit types have no per-parameter setting source.
- A previous CFD to Process path exists and is reused as the pattern, not duplicated: `backend/app/modules/process_stack/shear_exposure.py::_resolve_shear_pin_and_cfd` reads a CFD run through `case_runs.read_run` (only `kind="pipe"` runs, see `backend/app/modules/process_stack/shear_exposure.py::_evaluate_cfd_pipe_run_record`), `backend/app/modules/process_stack/shear_exposure.py::fingerprint_pin` puts the run's state and value into the Process fingerprint, and `backend/app/modules/process_stack/shear_exposure.py::_evaluate_cfd_pipe_run_record` already warns above 10 % operating-point mismatch (`SHEAR_CFD_OPERATING_POINT_MISMATCH`). `backend/app/modules/process_stack/draft_models.py::UnitHydraulicsPin` (kind `cfd_reduced_model`) pins a published smooth-pipe reduced model and `backend/app/modules/bluecad/cfd_pipe/reduced_model.py::obsolescence` returns the reasons it is no longer current.
- `backend/app/modules/process_stack/mixed.py::fingerprint` hashes the whole Process document without layout fields and adds per-unit pins for `ShearExposure` (`shear_exposure.fingerprint_pin`); a binding stored in the document is therefore in the fingerprint, but the CFD-side currency is not.
- `backend/app/modules/process_stack/draft_models.py::SetUnitParams` and `backend/app/modules/process_stack/draft.py::apply_op` are the edit operations for unit parameters; every parameter edit goes through them with a `setting_source`.

Not checked: how Process document drafts are persisted (SQLite row or file) and whether `process_stack` may import `backend/app/modules/workspaces` under `scripts/check_architecture_enforcement.py`; which Process inspector component hosts `QuantityInput`/`SourceChip` for a Valve parameter; whether any existing Process read tool exposes unit parameters to the assistant.

## Candidate observables and their producers

| Observable | Producer in code | Process parameter that takes it | Slice |
| --- | --- | --- | --- |
| `pressure_drop_pa` (static, `simpleFoam`) | exists: `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::parse_generic_flow_observables` | `Valve.pressure_drop` and heater/cooler `pressure_drop` (kind `pressure_difference`, Pa) exist | **1 (this slice)** |
| `pressure_drop_pa` (piezometric, thermal or two-phase) | exists, but a different quantity | none: refused, not the same quantity | none |
| `max_wall_shear_pa` | exists: `_read_wall_shear_pa` | none takes a maximum; `CfdShearSummaryV1.representative_shear_pa` needs a representative statistic and has no writer | later, needs a mean-shear producer first |
| mean wall shear stress | missing | `CfdShearSummaryV1.representative_shear_pa` (consumer exists, no producer) | later |
| volume-averaged shear rate | missing | none checked | later |
| mean velocity (section or volume average) | missing (inlet velocity is an input, not an observable) | `PhotobioreactorT1.liquid_velocity` (kind `velocity`) | later, needs a producer |
| residence time | missing in generic CFD; Spec 504 stage 1 tracks would supply it | none: `pbr_unit.py` derives `hrt_d`, it is not a parameter | later |
| gas holdup | missing; specified by Spec 502 (`mean_gas_holdup`), not merged | none checked | later, after 502 is merged |
| mean incident radiation | missing; Spec 504 stage 2 and 3 | none: Spec 504 stage 4 says no compatible sink exists | later, time-series contract |
| `mean_y_plus`, `mass_flow_in_kg_s`, temperatures, heat rates | exist | none takes them as a unit parameter | not bindable |

## First slice and why

Bind `pressure_drop_pa` of a finished single-phase isothermal (`simpleFoam`) generic run to `pressure_drop` of a `Valve` unit. Both ends exist, both are Pa with no conversion, the Process parameter already has a bound (`minimum_si=0.0`), and nothing needs a new solver, producer or Process model. Spec 502 observables join after 502 is merged, by adding rows to the observable table below. The binding contract is observable-agnostic so later slices add a producer entry, not a mechanism.

## Capability map entries touched

To be fixed when the implementation names its files; expected:

- `backend/app/modules/process_stack` (new binding owner file, for example `cfd_binding.py`): `wired` through the Process unit inspector and the Process solve path.
- `POST` and `DELETE` routes for the binding and a `GET` for eligible runs under the Process draft routes (`backend/app/modules/process_stack/draft_routes.py`): `wired` through the same inspector.
- `backend/app/modules/workspaces/design_generic_cfd.py` and `backend/app/modules/bluecad/cfd_pipe/case_runs.py`: unchanged capability; they gain at most a shared read-only run-currency function (see Design constraints).
- Hermes: read only if an existing Process read tool already lists unit parameters; no assistant write in this slice.

## Scope

In scope:
- A binding record `cfd_observable_binding_v1` stored in the Process document, one per bound parameter, created and removed only by a user action in the Process inspector.
- Eligibility check, unit check, staleness check and a visible provenance view for the single pair above, behind a table-driven observable registry so that later observables add one row.
- Staleness and a blocking refusal at Process solve for a stale or invalid binding.
- Round trip: binding value equals the run's recorded value; the Process parameter, its source chip and the provenance view agree.
- Link from the binding to the run in Design → CFD → Physics for edit and rerun.

Out of scope (binding non-goals):
- Any other observable, unit type or Process model; time series and interval tables (Spec 504 stage 4 keeps those); Euler–Euler observables (add rows after Spec 502 merges).
- Implicit or explicit unit conversion, derived quantities (for example a loss coefficient from Δp, flow and density), averaging or fitting across runs, and automatic binding or rebinding after a rerun.
- Assistant writes: a model may propose a binding in text; only a user act (or a later, separately specced deterministic policy) creates one.
- A new SQLite table or migration unless the Process draft store proves impossible to extend (not checked; report instead of adding one).
- Changing the smooth-pipe hydraulics pin, `ShearExposure` or the CFD solver contracts.

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing.

- `backend/app/modules/process_stack/cfd_binding.py` (new), `draft_models.py` (operation and `ParamSpec` consumers), `draft.py` (apply operation, source), `draft_routes.py`, `mixed.py` (fingerprint)
- `backend/app/modules/workspaces/design_generic_cfd.py` and `backend/app/modules/bluecad/cfd_pipe/case_runs.py` (shared read-only run currency, only if layering requires it)
- `frontend/src/components/process/` (inspector bind control, provenance panel, `SourceChip.tsx` usage), `frontend/src/api/processDraft.ts`, `frontend/tests/`, `frontend/package.json`
- `backend/tests/`, `e2e/`, `backend/app/modules/process_stack/module.toml`, `docs/MODULES.md` (regenerated), `frontend/src/api/generated` (regenerated)

## Design constraints

- **Binding record.** Fields: `schema_version` `cfd_observable_binding_v1`; `binding_id`; `unit_id` and `param_key`; `observable` key and `observable_kind` (`static_delta_p`); `value_si` and `unit` (the Process SI unit of the parameter kind, equal to the observable's declared unit); source run identity: workspace, component, `run_id`, `mesh_run_id`, `candidate_digest`, `mesh_setup_digest`, `setup_digest`, `solver_mode`, `tool_versions`, `final_time`; `settings_source`: the run's `settings.sources` for every field, copied, never summarised; operating point: the run's inlet specification, `rho_ref` and `nu`; `qualification`: each gate with its recorded value; `skipped_effects`: the run's coverage entries that are unmodelled or not known, filtered by `affected_outputs` containing the observable key, plus the full manifest reference; `links`: run, `events.jsonl` and the run's error and message fields; `created_by` (`user`), `created_at`; `supersedes` (previous `binding_digest` on rebind); `binding_digest` over all other fields. A rebind creates a new binding; nothing is edited in place.
- **Observable registry.** One table row per bindable observable: key, quantity kind, declared unit token, producer function, required `pressure_drop_kind`-style discriminator, eligible solver modes. Slice 1 has one row. A key without a row is not bindable.
- **Units, no conversion.** The registry's declared unit must equal `QUANTITY_UNITS[param.kind][0]` of the target parameter, compared as exact tokens. Any mismatch is refused with code `binding_unit_mismatch` naming both units; no conversion is offered. The observable's unit is declared once in the registry, since the run record has none. The stored parameter keeps `unit` equal to the SI unit; display conversion for the inspector stays with `convert_si`.
- **Qualification gates (all recorded values, none invented).** Run `state == "finished"`; execution `status == "finished"`; `residual_converged` true; the observable present, finite, and its key not mentioned in `observable_errors`; `mass_imbalance_rel` present and at most 0.01 (the Spec 491 conservation criterion); `pressure_drop_kind` equals the registry discriminator; coverage manifest present. Each gate result is stored in the binding. A missing value fails its gate; it is never treated as pass. The run has no stored validation verdict and `qualifies_publication` stays `False`; this spec does not change that.
- **Staleness.** Recomputed on every Process read and solve, never stored as truth. A binding is stale when any of the following holds: the pinned run's `candidate_digest`, `mesh_setup_digest`, `setup_digest` or `mesh_run_id` no longer match the current component state (the reasons of `_with_run_staleness`, reported with the same codes); the run record is missing, no longer `finished`, or its recorded value or identity fields differ from the binding (`run_changed`); `binding_digest` does not verify. A newer run of the same component is shown as information with a one-click rebind proposal; it does not by itself make the old binding stale, and it never rebinds. When stale, the parameter's `QuantitySource.check_state` is `stale` and the Process solve refuses the unit with code `CFD_BINDING_STALE` listing the reasons; the last value is shown, labelled stale, and is not used.
- **Provenance in Process.** The bound parameter is a normal stored quantity whose `source` is `QuantitySource(kind="result", ref_id=binding_id, label=...)`; its `si` is the binding's `value_si`. Manual edit of a bound parameter removes the binding explicitly (with confirmation) rather than silently diverging. The provenance view shows every binding field above and works from the Process screen without opening Design.
- **Fingerprint.** Add the binding's CFD-side currency (reasons list and `binding_digest`) to `mixed.fingerprint` as `shear_exposure.fingerprint_pin` does, so a CFD change stales cached Process results.
- **Validity range.** The binding stores the CFD operating point. At Process evaluation, when the unit's inlet volumetric flow is known and differs from the CFD flow by more than 10 % (the existing `SHEAR_CFD_OPERATING_POINT_MISMATCH` threshold), emit a warning finding with both numbers. If the flow is not available the finding says "not checked". Whether this blocks is an open question.
- **Layering.** Process must read run currency through one shared read-only function that both `_with_run_staleness` and the binding use, so the stale reasons cannot diverge. Do not copy the comparison into `process_stack`. If importing `workspaces` is not allowed, move the pure comparison to `backend/app/modules/bluecad/cfd_pipe/` and have `design_generic_cfd.py` call it; keep the existing reason codes and route payloads byte-identical.
- **Editable settings rule (`AGENTS.md`).** The binding view shows the exact run settings with their sources (`default`, `local_model`, `chat`, `user`), errors and logs, and links to Design → CFD → Physics, where every supported native setting is already editable and the run can be repeated. A changed setting makes the old binding stale by the rule above; the user rebinds the new run. No AI-selectable setting is hidden.
- Public repository: generic names only in code, tests and fixtures.

## Public validation statement

A binding is a data contract, not a new physical model. Its acceptance is the deterministic round trip and staleness evidence below, produced offline from fixtures. Physical validity of the bound number comes only from the producing stage's own public case: for `pressure_drop_pa` that is the Spec 491 case 1 evidence (sphere in channel, recorded beside the published reference, with its conservation criteria). This spec adds no tuned band, no reference value and no solver run; the binding shows the run's coverage and any unmodelled effect beside the value, and the Process result is labelled with the run's recorded gates. A run that has no public-case record for its setup is labelled as such (see open questions).

## Acceptance criteria

1. **Round trip.** From a fixture `run.json` (`kind="generic_flow"`, `state="finished"`, `solver_mode="simpleFoam"`, `observables.pressure_drop_pa = 1234.5`, `pressure_drop_kind="static_delta_p"`, `mass_imbalance_rel = 0.002`, `residual_converged = true`, coverage present), binding it to `Valve.pressure_drop` stores `params.pressure_drop.si == 1234.5` exactly, `unit == "Pa"`, `source.kind == "result"`, `source.ref_id == binding_id`, and `check_state` not `stale`. Saving, reloading and re-reading the document returns the identical binding and the identical `binding_digest`. Every field listed in the Binding record is present and equals the fixture's value, including each entry of `settings.sources`.
2. **Provenance view.** The API returns, for the bound parameter, the run id, settings with sources, the skipped effects whose `affected_outputs` contain `pressure_drop_pa`, the qualification gates with their values and links to the run and its events; every value equals the fixture.
3. **Staleness.** After binding, each of the following changes in a test, applied separately, makes the binding report `stale` with exactly the matching reason code, sets `check_state` to `stale`, and makes the Process solve refuse the unit with `CFD_BINDING_STALE` without using the value: `candidate_digest` (geometry), `mesh_setup_digest`, `setup_digest` (flow settings), `mesh_run_id`, deletion of the run, run `state` changed from `finished`, recorded value changed in `run.json`. Restoring the original state returns the binding to current. The Process fingerprint differs between the current and the stale state.
4. **Gates and units.** Binding is refused, with the stated code and no binding written, for: a run that is `failed` or `stopped`; `residual_converged` false; `mass_imbalance_rel` above 0.01 or missing; observable `None` or listed in `observable_errors`; `pressure_drop_kind == "piezometric_delta_p_rgh"`; a `buoyantBoussinesqSimpleFoam` run; a pipe-kind run; a target parameter of another kind (for example a temperature) with `binding_unit_mismatch`; a key with no registry row. No test path converts a unit.
5. **No silent divergence.** Editing a bound parameter by hand requires removing the binding; a rebind after a rerun records `supersedes`; a newer run never rebinds on its own and a stale binding is never refreshed automatically.
6. **Run currency is shared.** `_with_run_staleness` and the binding use one comparison function; existing `design_generic_cfd` staleness tests pass unchanged.
7. **UI.** An AI browser walk from `e2e/`, clean profile, starting at `/`, using visible controls only: open Process, select a Valve, bind to a finished run, see the provenance, follow the link to Design → CFD → Physics, edit one setting, observe the Process parameter turn stale with its reason and the solve blocked, then rebind a new run. Evidence directory attached.
8. Spec 504 stage 4 can consume the contract without change to the binding record shape for a new observable kind (a documentation statement checked in review, not code).

## Required tests

- `backend/tests/` offline, fixture runs written with the same fields `case_runs` writes (no solver): round trip (criterion 1) as an exact-value test; provenance view; one staleness test per reason in criterion 3 using a fake current-state context, including restore; each refusal in criterion 4; fingerprint changes; unit-token mismatch; manual edit removes binding; rebind `supersedes`; `binding_digest` tamper.
- A test that the shared run-currency function returns the same reasons as the previous `_with_run_staleness` output on the existing fixtures.
- Frontend `.mjs` tests for the bind control, provenance panel and stale label, added to the `build` chain in `frontend/package.json`.
- Browser walk `e2e/` as in criterion 7 on a temporary data-root copy and `JARVISOS_PROOF_PORT`, never port 8000.
- Process and generic CFD suites, `scripts/check_spec_status.py`, `scripts/generate_frontend_contracts.py --check`, `scripts/gen_modules.py` clean.

## Open questions

Decided by the coordinator on 2026-12-22 (reversible, recorded):
- A run with no public-case record for its setup is bindable and labelled "unvalidated"; reuse is blocked only on a recorded benchmark mismatch once the producing stage records one (Spec 477 rule).
- An operating-point mismatch above 10 % warns, as in `ShearExposure`; it does not block.
- The first consumer is `Valve.pressure_drop`, the generic fixed pressure-drop element; the heater/cooler `pressure_drop` is the next registry row, with no new mechanism.

Still open, to check in code before `ready`:

1. May `process_stack` import the Design run-currency owner, or must the pure comparison move into `cfd_pipe`? Not checked against `scripts/check_architecture_enforcement.py`.
2. Where is the Process draft persisted, and does storing the binding in the document need a schema change? Not checked.

## Definition of done

Criteria met with offline tests and a passing clean-profile browser walk; Process and generic CFD suites green; generated contracts and `docs/MODULES.md` reconciled; one severe review of the diff; `docs/specs/STATUS.md` updated. Later observables are separate slices that add a registry row and their own producer evidence.
