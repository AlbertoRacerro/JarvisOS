# 505 — CFD result to Process parameter link

Status: ready
Depends on: 491 (Spec 502 observables join as later registry rows)
Per il maintainer: porta un risultato verificato della simulazione di flusso dentro Process come valore collegato, con origine visibile e blocco se la geometria cambia.

## Goal

A finished generic CFD run that passes this spec's recorded-data gates can publish a named scalar observable as a versioned, explicit binding to one parameter of one Process unit. The engineer creates the binding in Process, sees on that parameter which run, settings and logs the value came from, and sees the binding go stale and block the Process result when the geometry, mesh, flow settings or the run change. Runs without a public-case result are explicitly labelled **unvalidated**. This is Spec 477 stage 4 "Process link", delivered as a thin slice: one observable that exists today, bound to one Process parameter that exists today, end to end. Later slices add observables as their producers appear.

## Why

Spec 477 stage 4 requires that qualified CFD outputs reach dynamic Process only through a versioned, explicit mapping with units, validity range, skipped effects, settings source and error/log links, and that a changed geometry never leaves an old value in Process. Today a Process value that came from CFD cannot be traced and cannot go stale on its own. Spec 504 stage 4 already refuses to bind anything until a concrete consumer, units and an end-to-end round trip exist; this spec supplies the generic binding contract that 504 and later producers reuse, and proves it on the one case that needs no new solver work.

## Removes or replaces

Nothing is deleted. The smooth-pipe hydraulics pin (`UnitHydraulicsPin`, kind `cfd_reduced_model`) and the `ShearExposure` options `cfd_pipe_run` and `cfd_summary` keep their scope and behaviour. This spec adds the path for generic runs (`kind="generic_flow"`) that none of them reads. `CfdShearSummaryV1` has a loader but no writer in the code; wiring it to generic runs is a later slice, not part of this one.

## What you will see

1. In Process scegli un'unità (per esempio una valvola), apri il parametro "caduta di pressione" e premi "Collega a risultato CFD": vedi l'elenco delle simulazioni di flusso concluse e idonee del progetto.
2. Dopo il collegamento il parametro mostra valore, unità, simulazione di origine, impostazioni con la loro fonte, effetti non modellati e link a log ed errori; da lì puoi aprire la simulazione in Design → CFD → Physics, cambiare un'impostazione e rilanciare.
3. Se modifichi la geometria, la mesh, le impostazioni di flusso o la simulazione collegata, il parametro diventa "non aggiornato" con il motivo, e il calcolo di Process non usa quel valore finché non lo ricolleghi.

## Code facts verified in the current worktree

CFD side (what a run records and how staleness is computed):

- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::GenericFlowExecution` (`:85-106`) is the result record merged into `run.json`: it carries `solver_mode`, `settings` (`values` and per-field `sources`), `setup_digest`, `mesh_run_id`, `candidate_digest`, `mesh_setup_digest`, `tool_versions`, `residual_converged`, `final_time`, `observables`, `observable_errors` and `coverage`.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::parse_generic_flow_observables` (`:1068`, pressure drop at `:1087-1144`) produces observables as floats or `None`; there is no unit field. It sets `pressure_drop_kind` to `static_delta_p` for non-thermal flow or `piezometric_delta_p_rgh` for thermal flow, and computes `mass_imbalance_rel` as `abs(phi_in + phi_out) / max(abs(phi_in), 1e-15)` (`:1133`). Observable error strings are source-prefixed (`pressure_drop:` at `:1144`); see the explicit mapping below.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::_read_wall_shear_pa` (`:1000`) returns maximum wall shear over wall faces (times `rho_ref`), not a mean. No mean wall shear, shear rate, residence time, holdup or mean velocity producer was found in `backend/app/modules/bluecad/cfd_pipe/`.
- `backend/app/modules/bluecad/cfd_pipe/generic_flow_execution.py::generic_flow_coverage` (`:1247`) emits the Spec 470 manifest; entries include `state`, `status`, `detail` and `affected_outputs`, and `UNMODELLED_COMMON` entries list affected observables by key (`:58-75`).
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py::start_generic_flow_run` (`:439`), `_perform_generic_flow` (`:377`) and `read_generic_flow_run` (`:523`) write, finish and read generic flow runs. `run.json` carries `kind="generic_flow"`, run/setup digests and `qualifies_publication: False`; execution output is merged and run state is terminal `finished`, `failed` or `stopped`. `read_events` returns event/log data.
- No generic run carries a validation or qualification verdict: `qualifies_publication` is always `False` and `generic_flow_execution.py` contains no verdict field. "Qualified" for this spec therefore has to be defined from recorded fields (see Design constraints), not read from a stored flag.
- `backend/app/modules/workspaces/design_generic_cfd.py::_generic_run_context` (`:659-678`) reads the current candidate digest, mesh setup digest, saved generic setup digest and saved mesh run id from SQLite; `_with_run_staleness` (`:681-695`) compares them with the run record and returns `stale_reasons` among `geometry_changed`, `geometry_missing`, `geometry_unreadable`, `mesh_setup_changed`, `mesh_setup_missing`, `setup_changed`, `setup_missing`, `mesh_run_changed`. Staleness is computed on reads and is not stored in the run.
- Spec 502 (`ready`, not merged at this commit) has no `euler_euler_execution.py` in `backend/app/modules/bluecad/cfd_pipe/`; its observables (`mean_gas_holdup`, `superficial_gas_velocity_m_s`, `pressure_drop_pa` labelled piezometric) do not exist in code yet.

Process side (parameters, units, provenance):

- `backend/app/modules/process_stack/draft_models.py::ParamSpec` (`:78`) declares parameter `key`, `kind`, bounds and `modes`; `UNIT_REGISTRY["Valve"]` (`:215-224`) has `pressure_drop` of kind `pressure_difference`, active only in mode `pressure_drop`, with `minimum_si=0.0`. `_heat` (`:129-155`) gives heater/cooler `pressure_drop` the same kind but different modes. `UNIT_REGISTRY["PhotobioreactorT1"]` has `liquid_velocity` of kind `velocity`.
- `backend/app/modules/process_stack/draft_models.py::QUANTITY_UNITS` (`:40-50`) maps each `kind` to its SI storage unit and offered display units (`pressure_difference` → `Pa`; `velocity` → `m/s`). Process does not parse free unit strings for parameters: `backend/app/modules/process_stack/draft.py::_si` (`:189`) refuses a unit not offered for the kind (`unit_unsupported`) and uses the fixed quantity-kind tables.
- A stored parameter is `{"si": float, "value": float, "unit": str}` plus an optional `source` (`backend/app/modules/process_stack/draft.py::_si` builds it; `backend/app/modules/process_stack/draft.py::_default_param` builds defaults).
- `backend/app/modules/process_stack/draft_models.py::QuantitySource` is an existing per-quantity provenance object: `kind` in `typed`, `literature`, `ingested`, `result`; `check_state` in `unchecked`, `source_checked`, `verified`, `flagged`, `stale`; `ref_id` and `label`. `DraftQuantity.source` carries it. No backend code writes `kind="result"` today; the frontend already renders it (`frontend/src/components/process/SourceChip.tsx`, `CHECK_STATE_LABELS`).
- Unit `setting_sources` (values `default`, `user`, `chat`, `local_model`) exist only for `ShearExposure` units (`backend/app/modules/process_stack/draft.py::apply_op`, `_setting_source_for`); other unit types have no per-parameter setting source.
- A previous CFD-to-Process path exists as a pattern: `backend/app/modules/process_stack/shear_exposure.py::_resolve_shear_pin_and_cfd` (`:1171`) resolves pipe runs; `_evaluate_cfd_pipe_run_record` (`:501`, warning at `:549`) emits `SHEAR_CFD_OPERATING_POINT_MISMATCH` above 10%; `fingerprint_pin` (`:1514`) contributes the pin to the fingerprint. `backend/app/modules/process_stack/pbr_unit.py` also demonstrates a lazy import from `workspaces` (`:886`). `UnitHydraulicsPin` pins a published smooth-pipe reduced model and `backend/app/modules/bluecad/cfd_pipe/reduced_model.py::obsolescence` returns when it is no longer current.
- `backend/app/modules/process_stack/mixed.py::fingerprint` (`:348`) hashes Process meaning and adds the `ShearExposure` pin; the CFD-side currency is not currently included.
- `backend/app/modules/process_stack/draft_models.py::SetUnitParams` and `backend/app/modules/process_stack/draft.py::apply_op` are the edit operations for unit parameters; every parameter edit goes through them with a `setting_source`.

Not checked: how Process document drafts are persisted (SQLite row or file); which Process inspector component hosts `QuantityInput`/`SourceChip` for a Valve parameter; whether any existing Process read tool exposes unit parameters to the assistant.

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
- `backend/app/modules/workspaces/design_generic_cfd.py`: adds the shared read-only run-currency function; existing API route behaviour remains unchanged
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py`: run reader used by the currency function, only if needed.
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
- `backend/app/modules/workspaces/design_generic_cfd.py` (add the shared read-only `generic_run_currency` function; this is required, not conditional)
- `backend/app/modules/bluecad/cfd_pipe/case_runs.py` (read-only generic run source, if required by the resolver)
- `frontend/src/components/process/` (inspector bind control, provenance panel, `SourceChip.tsx` usage), `frontend/src/api/processDraft.ts`, `frontend/tests/`, `frontend/package.json`
- `backend/tests/`, `e2e/`, `backend/app/modules/process_stack/module.toml`, `docs/MODULES.md` (regenerated), `frontend/src/api/generated` (regenerated)

## Design constraints

- **Binding record.** Fields: `schema_version` `cfd_observable_binding_v1`; `binding_id`; `unit_id` and `param_key`; `observable` key and `observable_kind` (`static_delta_p`); `value_si` and `unit` (the Process SI unit of the parameter kind, equal to the observable's declared unit); source identity fields `project_id`, `version_id`, `component_id`, `run_id`, and `mesh_run_id`; captured currency digests `candidate_digest`, `mesh_setup_digest`, `setup_digest`; and the run's `solver_mode`, `tool_versions`, `final_time`, `settings.values` and corresponding `settings.sources`, inlet operating point, `rho_ref` and `nu`. Store only the qualification gate/value pairs, skipped-effect entries affecting this observable, and digests/references to coverage and logs; do not copy full run manifests, full coverage manifests, or event streams into the binding. The UI resolves those full details from the immutable run by its source identity. Include `created_by` (`user`), `created_at`, `supersedes` (previous `binding_digest` on rebind), and `binding_digest` over all other fields. `binding_id` is the digest of the canonical tuple `(component_id, run_id, unit_id, param_key)`. A rebind creates a new binding; nothing is edited in place.
- **Observable registry.** One table row per bindable observable: key, quantity kind, declared unit token, producer function, required `pressure_drop_kind`-style discriminator, eligible solver modes. Slice 1 has one row. A key without a row is not bindable.
- **Units, no conversion.** The registry's declared unit must equal `QUANTITY_UNITS[param.kind][0]` of the target parameter, compared as exact tokens. Any mismatch is refused with code `CFD_BINDING_UNIT_MISMATCH` naming both units; no conversion is offered. The observable's unit is declared once in the registry, since the run record has none. The stored parameter keeps `unit` equal to the SI unit; display conversion for the inspector stays with `convert_si`.
- **Qualification gates (all recorded values, none invented).** Run `state == "finished"`; execution `status == "finished"`; `residual_converged` true; observable value present and finite; no matching error prefix; `mass_imbalance_rel` present and at most 0.01 (Spec 491 conservation criterion); `pressure_drop_kind` equals the registry discriminator; coverage manifest present. Each gate result and its recorded value is captured. Missing or invalid data never passes a gate. The source run has no validation verdict and `qualifies_publication` stays `False`; this spec does not change that. For this slice, a run without a recorded public-case result for its setup is eligible if all these gates pass, but its label is **unvalidated**; this must not be presented as a validation or qualification verdict.
- **Observable error mapping.** An observable fails its error gate if any `observable_errors` entry starts with the mapped source prefix, even when the value is present. Prefixes are producer-defined and are not inferred from observable key names.

  | Observable | Error source prefix |
  | --- | --- |
  | `pressure_drop_pa` | `pressure_drop:` |

- **Refusal codes.** These stable API/solve codes are the complete set of binding-specific refusals in this slice; criteria and tests use the exact names.

  | Code | Refusal condition |
  | --- | --- |
  | `CFD_BINDING_RUN_NOT_FINISHED` | Source run or execution status is not finished at bind time. |
  | `CFD_BINDING_RESIDUALS_NOT_CONVERGED` | `residual_converged` is not true. |
  | `CFD_BINDING_OBSERVABLE_MISSING` | Observable is absent or `None`. |
  | `CFD_BINDING_OBSERVABLE_NONFINITE` | Observable is NaN or infinite. |
  | `CFD_BINDING_OBSERVABLE_ERROR` | A matching source-prefix error is present. |
  | `CFD_BINDING_MASS_IMBALANCE` | `mass_imbalance_rel` is missing, non-finite, or above 0.01. |
  | `CFD_BINDING_PRESSURE_KIND_MISMATCH` | Observable kind is not `static_delta_p`. |
  | `CFD_BINDING_SOLVER_MODE_UNSUPPORTED` | Solver mode is not `simpleFoam`. |
  | `CFD_BINDING_COVERAGE_MISSING` | Coverage manifest is absent. |
  | `CFD_BINDING_TARGET_UNSUPPORTED` | Target unit/parameter or observable has no supported registry entry. |
  | `CFD_BINDING_UNIT_MISMATCH` | Registry unit differs from the target parameter SI unit. |
  | `CFD_BINDING_VALVE_MODE_REQUIRED` | Binding is requested when Valve mode is not `pressure_drop`. |
  | `CFD_BINDING_NEGATIVE_VALUE` | `pressure_drop_pa` is negative. |
  | `CFD_BINDING_STALE` | Current component currency differs; include its resolver stale reasons. |
  | `CFD_BINDING_RUN_CHANGED` | Bound run is missing, no longer finished, or its captured value/source identity changed. |
  | `CFD_BINDING_DIGEST_INVALID` | Stored `binding_digest` fails verification. |
  | `CFD_BINDING_INACTIVE_MODE` | Bound Valve is no longer in `pressure_drop` mode; do not apply the value. |
  | `CFD_BINDING_SOURCE_NOT_FOUND` | At bind time the run, component or Design version does not exist. |
  | `CFD_BINDING_NO_DESIGN_VERSION` | The Process draft's workspace maps to no Design project version. |
  | `CFD_BINDING_IDENTITY_MISMATCH` | A client-supplied project or version differs from the one derived from the draft workspace. |
  | `CFD_BINDING_VERSION_MISMATCH` | The stored binding's `version_id` differs from the draft workspace's current version (for example a forked version); the binding is inactive until rebound. |
  | `CFD_BINDING_PARAM_BOUND` | A `SetUnitParams` edit (user or chat) targets a bound parameter; unbind first. |

  Precedence when several hold: `CFD_BINDING_DIGEST_INVALID`, then `CFD_BINDING_RUN_CHANGED`, then `CFD_BINDING_STALE`, then `CFD_BINDING_VERSION_MISMATCH`, then `CFD_BINDING_INACTIVE_MODE`; the read shows every reason, the refusal carries the first. On `CFD_BINDING_VERSION_MISMATCH` the resolver is skipped, because it would only describe the old source version; the read shows the mismatch alone for that binding. The bind-time codes (`CFD_BINDING_SOURCE_NOT_FOUND`, `CFD_BINDING_NO_DESIGN_VERSION`, `CFD_BINDING_IDENTITY_MISMATCH`) refuse the bind request only and are outside this solve-time precedence.

- **Staleness and inactive bindings.** Recomputed on every Process read and solve, never persisted as truth. The public read-only resolver `backend/app/modules/workspaces/design_generic_cfd.py::generic_run_currency(project_id, version_id, component_id, run_id)` returns the current candidate, mesh-setup and saved-setup digests and the pinned run with its `stale_reasons`. It is built on `_generic_run_context` and `_with_run_staleness`; the Design routes use the same comparison and keep their current response payloads unchanged. Process imports this function lazily, following the pattern at `backend/app/modules/process_stack/pbr_unit.py:886`. The binding is stale when the resolver reports a currency reason; the run is missing, no longer `finished`, or its value/source identity differs from the binding; or `binding_digest` fails verification. A newer run of the same component is shown as information with a rebind proposal; it does not by itself stale the old binding and never rebinds automatically. Staleness is a read-time overlay only: do not write it into the Process document or the stored `QuantitySource.check_state`. Show the last bound value as stale and never apply it to a solve. At the solve gate, refuse with `CFD_BINDING_STALE` and list the reasons.

  A binding also becomes **inactive**, not applied, if its target Valve is no longer in mode `pressure_drop`. Show that reason as an overlay; refuse the solve with `CFD_BINDING_INACTIVE_MODE`. A binding to `Valve.pressure_drop` can be created only while the Valve is in mode `pressure_drop`; otherwise refuse binding with `CFD_BINDING_VALVE_MODE_REQUIRED`. Refuse a negative `pressure_drop_pa` value at bind time with `CFD_BINDING_NEGATIVE_VALUE`; do not flip its sign.
- **Provenance in Process.** The bound parameter is a normal stored quantity whose `source` is `QuantitySource(kind="result", ref_id=binding_id, label=...)`; its `si` is the binding's `value_si`. A bound parameter cannot be edited in place (`CFD_BINDING_PARAM_BOUND`): unbind, then edit, so it never silently diverges. The provenance view shows every binding field above and works from the Process screen without opening Design.
- **Fingerprint and cached results.** The draft revision does not change when the CFD side changes, and `draft.py::results_state` compares fingerprints only when the revision differs, so a fingerprint pin alone cannot stale cached results. Therefore: (a) `results_state` (and every results/agent view built on it) reports `stale` whenever any binding in the document is not current (stale, run changed, digest invalid, version mismatch or inactive), regardless of revision. When the draft's `workspace_id` is `None` the binding's version cannot be derived: that counts as `CFD_BINDING_NO_DESIGN_VERSION`, so the binding is not current and `results_state` is `stale`; (b) the binding's currency result (reason list and `binding_digest`) is added to both fingerprint families, `mixed.fingerprint` and `draft_compiler.result_fingerprint` (a Valve-only flowsheet goes through `draft_compiler`, not `mixed`), only when the document holds a binding, so documents without one keep byte-identical fingerprints. This never persists stale state.
- **Validity range.** The binding records the CFD operating-point fields needed for comparison. At Process evaluation, when the Valve's inlet volumetric flow is known and differs from the CFD flow by more than 10% (the existing `SHEAR_CFD_OPERATING_POINT_MISMATCH` threshold), emit a non-blocking warning with both values. If the flow is not known before the solve, show **not checked**; if a flow becomes available during evaluation, compare then. Never fabricate or infer an unknown flow.
- **Solve gate placement.** There is no single pre-solve function currently shared by every Process solve route. Put the binding stale/inactive refusal in each existing path before it evaluates or materializes the Process model: steady mixed and `draft_compiler` both originate in `draft.prepare` / `draft.perform` (`backend/app/modules/process_stack/draft.py:2078-2130`; dispatch at `:2112-2130`); dynamic runs go through `dynamic_engine.prepare` before job creation and `dynamic_engine.run` (`backend/app/modules/process_stack/dynamic_engine.py:797`, called by `dynamic_jobs.start` at `backend/app/modules/process_stack/dynamic_jobs.py:192`). If implementation introduces a common preflight invoked by all these entry points, it must be proven to cover each path; do not assume one exists now. For the dynamic path the gate sits inside `dynamic_engine.prepare` (`dynamic_engine.py:797`), not in `dynamic_jobs.start`, so `studio/procedure_service.py`, which calls `dynamic_engine.prepare` and `run` directly, is covered too.
- **Layering and identity.** `design_generic_cfd.py` extracts the pure comparison now inside `_with_run_staleness` into one function used by both `_with_run_staleness` (unchanged output, the Design list route keeps its single context read) and a new public read-only `generic_run_currency(project_id, version_id, component_id, run_id)`, which reads `_generic_run_context` and the run and returns current candidate, mesh setup and saved setup digests with the run's stale reasons. When the component or version no longer exists (`_component` raises an `HTTPException` 404; `_data_workspace_id` at `design_components.py:1294` does `.fetchone()["data_workspace_id"]` and raises `TypeError` on a missing row, so `generic_run_currency` must handle both explicitly, not only `HTTPException`), `generic_run_currency` returns the reason `source_missing` instead of raising, reported as `CFD_BINDING_RUN_CHANGED`. The Process binding owner imports it lazily (as `pbr_unit.py:886` does). Identity is derived server-side: `project_id` and `version_id` come from `design_project_versions WHERE data_workspace_id = ?` for the draft's workspace (the lookup used at `studio/service.py:794`); client values are only checked against it (`CFD_BINDING_IDENTITY_MISMATCH`). The eligible-runs read lists the generic flow runs of every component of that version. A binding copied into a forked version keeps its source `version_id` and is inactive with `CFD_BINDING_VERSION_MISMATCH` until rebound in the new version.
- **Editable settings rule (`AGENTS.md`).** The binding view shows the exact run settings with their sources (`default`, `local_model`, `chat`, `user`), errors and logs, and links to Design → CFD → Physics, where every supported native setting is already editable and the run can be repeated. A changed setting makes the old binding stale by the rule above; the user rebinds the new run. No AI-selectable setting is hidden.
- Public repository: generic names only in code, tests and fixtures.

## Public validation statement

A binding is a data contract, not a new physical model. Its acceptance is the deterministic round trip and staleness evidence below, produced offline from fixtures. Physical validity of the bound number comes only from the producing stage's own public case: for `pressure_drop_pa` that is the Spec 491 case 1 evidence (sphere in channel, recorded beside the published reference, with its conservation criteria). This spec adds no tuned band, no reference value and no solver run; the binding shows the run's coverage and any unmodelled effect beside the value, and the Process result is labelled with the run's recorded gates. A run without a public-case record for its setup is labelled `unvalidated`.

## Acceptance criteria

1. **Round trip.** From a fixture `run.json` (`kind="generic_flow"`, `state="finished"`, `solver_mode="simpleFoam"`, `observables.pressure_drop_pa = 1234.5`, `pressure_drop_kind="static_delta_p"`, `mass_imbalance_rel = 0.002`, `residual_converged = true`, coverage present), binding it to `Valve.pressure_drop` stores `params.pressure_drop.si == 1234.5` exactly, `unit == "Pa"`, `source.kind == "result"`, and `source.ref_id == binding_id`. Saving, reloading and re-reading the document returns the identical binding and the identical `binding_digest`. Every field listed in the Binding record is present and equals the fixture's value, including each entry of `settings.sources`.
2. **Provenance view.** The API returns, for the bound parameter, the run id, settings with sources, the skipped effects whose `affected_outputs` contain `pressure_drop_pa`, the qualification gates with their values and links to the run and its events; every value equals the fixture.
3. **Staleness.** After binding, each resolver currency change (`candidate_digest`, `mesh_setup_digest`, `setup_digest`, `mesh_run_id`) reports exactly its resolver reason and makes solve refuse with `CFD_BINDING_STALE`. Missing run, non-finished state or changed recorded value/source identity reports `CFD_BINDING_RUN_CHANGED`; tampered binding digest reports `CFD_BINDING_DIGEST_INVALID`. None changes the stored document or `QuantitySource.check_state`; no stale value is applied. Restoring original currency returns the binding to current. The Process fingerprint differs between current and stale currency. In addition: solve the Process draft, then change the CFD candidate at the same draft revision; the results state becomes `stale` for a Valve-only (draft_compiler) flowsheet and for a mixed flowsheet.
4. **Gates, units and refusal codes.** Each row of the Refusal codes table has a test asserting that the exact code is returned and no binding is written. Cases include a run/execution not finished; false residual convergence; missing/`None`, non-finite, or error-prefixed observable; missing, non-finite or above-limit `mass_imbalance_rel`; piezometric discriminator; thermal solver; absent coverage; unsupported target/registry row; unit-token mismatch; wrong Valve mode; and negative pressure drop. Error-prefix test includes a populated finite value and `observable_errors=["pressure_drop: ..."]`, and proves the matching prefix alone rejects it. For the Valve, test binding in `pressure_drop` mode succeeds, binding in another mode returns `CFD_BINDING_VALVE_MODE_REQUIRED`, and changing the mode after binding displays inactive with its reason and refuses solve with `CFD_BINDING_INACTIVE_MODE` without applying the bound value. No test path converts units or flips pressure-drop sign.
5. **Currency, tampering and no persisted staleness.** Test each resolver currency reason, run missing/not finished/recorded-value or source-identity change, and digest tampering; assert exact reasons and `CFD_BINDING_STALE`, `CFD_BINDING_RUN_CHANGED` or `CFD_BINDING_DIGEST_INVALID` as applicable. Stale and inactive overlays do not mutate the stored document or stored `QuantitySource.check_state`, and restoring the original currency restores current status. Fingerprint changes with binding currency, but staleness remains a read-time overlay.
6. **No silent divergence.** Editing a bound parameter by hand is refused until the binding is removed; a rebind after a rerun records `supersedes`; a newer run never rebinds on its own and a stale binding is never refreshed automatically.
7. **No binding preserves fingerprint.** An otherwise unchanged document with no CFD binding has a byte-identical fingerprint to the legacy fingerprint; include a regression test against a pre-feature expected fingerprint.
8. **Labels and operating point.** If the setup has no recorded public-case result, bind and show the label `unvalidated` both beside the Process value and in provenance, never "validated". A known Valve flow differing by more than 10% shows a non-blocking warning with both values; an unknown inlet flow before solve displays `not checked` and is not guessed. In this slice no code records a public-case result per setup, so every binding is `unvalidated`; the label is a constant, not a lookup.
9. **Newer run.** When a newer eligible run exists for the same component, show a distinct newer-run notice and explicit rebind proposal; test that viewing the notice neither changes the current binding nor the Process document.
10. **Binding size and provenance.** Assert the stored record contains source IDs, currency/coverage/log digests or references, settings and their sources, required operating-point fields and gate/value pairs, but no full generic run, coverage manifest or event stream. The provenance response resolves those details by run identity and preserves the exact settings sources.
11. **Run currency is shared.** `_with_run_staleness` and `generic_run_currency` call the same extracted comparison function; existing Design generic-CFD staleness tests pass unchanged and route payloads remain unchanged; a deleted component and, in a separate test, a deleted version (missing `design_project_versions` row) each yield `source_missing` and `CFD_BINDING_RUN_CHANGED`, never a 404, `TypeError` or 500.
12. **UI.** An AI browser walk from `e2e/`, clean profile, starting at `/`, using visible controls only: open Process, select a Valve, bind to a finished run, see its unvalidated/provenance information, follow the link to Design → CFD → Physics, edit one setting, observe the Process parameter turn stale with its reason and solve blocked, then rebind a newer run. Evidence directory attached.
13. Spec 504 stage 4 can consume the contract without changing the binding record shape for a new observable kind (a documentation statement checked in review, not code).

## Required tests

- `backend/tests/` offline, fixture runs written with the same fields `case_runs` writes (no solver): round trip (criterion 1) as an exact-value test; provenance view; one staleness test per reason in criterion 3 using a fake current-state context, including restore; each refusal in criterion 4; fingerprint changes; unit-token mismatch; manual edit removes binding; rebind `supersedes`; `binding_digest` tamper.
- A test that `generic_run_currency` returns the same stale reasons as `_with_run_staleness` on existing fixtures and does not change existing Design route payloads.
- Focused refusal-code tests for every code in the Refusal codes table; tests for Valve-mode lifecycle, negative pressure drop, the error-prefix mapping, and read-time-only stale/inactive overlays.
- A regression test proving documents without bindings retain byte-identical fingerprints.
- Tests for the `unvalidated` label, >10% operating-point warning and unknown-flow `not checked` state, newer-run/rebind notice, and binding record size/content cap.
- Frontend `.mjs` tests for the bind control, provenance panel and stale label, added to the `build` chain in `frontend/package.json`.
- Browser walk `e2e/` as in criterion 12 on a temporary data-root copy and `JARVISOS_PROOF_PORT`, never port 8000.
- Process and generic CFD suites, `scripts/check_spec_status.py`, `scripts/generate_frontend_contracts.py --check`, `scripts/gen_modules.py` clean.

## Open questions

Decided by the coordinator on 2026-12-22 (reversible, recorded):
- A run with no public-case record for its setup is bindable and labelled "unvalidated"; reuse is blocked only on a recorded benchmark mismatch once the producing stage records one (Spec 477 rule).
- An operating-point mismatch above 10 % warns, as in `ShearExposure`; it does not block.
- The first consumer is `Valve.pressure_drop`, the generic fixed pressure-drop element; the heater/cooler `pressure_drop` is the next registry row, with no new mechanism.

Checked at readiness (2026-12-22): Process drafts are file-based revisions; `backend/app/modules/process_stack/draft.py::load_revision` verifies only the revision id and the document digest, and `backend/app/modules/process_stack/draft.py::validate_document` reads known keys and ignores others. Units already carry a nested pinned object (`hydraulics`, `backend/app/modules/process_stack/draft_models.py::UnitHydraulicsPin`), so the binding is stored the same way, written only by its own `extra="forbid"` operations, with no schema-version bump and no SQLite migration.

## Definition of done

Criteria met with offline tests and a passing clean-profile browser walk; Process and generic CFD suites green; generated contracts and `docs/MODULES.md` reconciled; one severe review of the diff; `docs/specs/STATUS.md` updated. Later observables are separate slices that add a registry row and their own producer evidence.
