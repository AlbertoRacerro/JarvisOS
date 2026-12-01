# 409 — BALANCE-CLOSURE-1

Status: in_review
Depends on: none

## Goal

Deterministic mass, species (water, O2, CO2, nitrogen, biomass), elemental (C, N, O, H), and energy balance closure checks on every persisted Process draft run and Process dynamic run, flagging any unclosed result before anyone reads KPIs or stream values in the UI, HTTP API, or Hermes read tools.

## Why

Directive L20261127191802-5834, item 21 (balance closure checks on every process result: mass of each element and species — O2, CO2, carbon, nitrogen, water — and energy; a result that does not close is flagged before anyone reads it). Today:
- Steady-state DWSIM runs compute only total carrier mass residual (`mass_balance.residual_kg_s`) without per-species, elemental, or energy closure verdicts or a top-of-view warning banner.
- Mixed-solve runs compute `carrier_mass` and culture balances (`biomass`, `nitrogen`, `dissolved_o2`, `dic`, `salinity`) in `mixed_runtime._whole_graph_balances`, but do not aggregate them with species/elemental/energy checks into one uniform closure verdict surfaced before results are read.
- Dynamic runs compute `manifest["balances"]["aggregate"]` (`biomass`, `total_nitrogen`, `oxygen`) and only assert closure when action events are present; non-action runs with unclosed residuals are not flagged before reading KPIs or series.

### Reuse check (invariants 1 and 3)

- Inside Jarvis:
  - `backend/app/modules/process_stack/results_view.py::build`, `_boundary`, `_balances`, and `kpis` already project persisted draft runs (`streams`, `energy_streams`, `units`, `mass_balance`, `mixed_solve.balances`, `culture`, `findings`).
  - `backend/app/modules/process_stack/mixed_runtime.py::_whole_graph_balances` already computes `carrier_mass` and culture balances (`biomass`, `nitrogen`, `dissolved_o2`, `dic`, `salinity`) with explicit tolerances and `passed` flags.
  - `backend/app/modules/process_stack/draft.py::_key_results`, `get_run`, and `load_revision` already load persisted draft runs and build the Hermes summary.
  - `backend/app/modules/process_stack/draft_routes.py` serves `GET /workspaces/{workspace_id}/process-drafts/{draft_id}/runs/{run_id}/results` (and `/profiles`).
  - `backend/app/modules/process_stack/dynamic_engine.py` already persists `manifest["balances"]` (`aggregate` residuals for `biomass`, `total_nitrogen`, `oxygen`).
  - `backend/app/modules/process_stack/dynamic_routes.py` serves `GET /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/manifest`.
  - `backend/app/modules/agents/hermes/knowledge_read_tool.py` and `broker_mcp.py` expose read-only engineering views reusing `workspace_id`, `draft_id`, and `job_id`.
  - `frontend/src/components/process/RunResults.tsx::ResultsWorkspace` renders `ViewStatus` above the tabs and `Balances & findings` tab; `frontend/src/components/dynamic/RunResultsView.tsx` renders dynamic run chips and KPIs.
  - No module computes unified species + elemental + energy closure verdicts or flags unclosed balances before numbers are read.
- External: deterministic boundary summation with standard IUPAC molar masses and molecular formulas for common process compounds is ~240 lines of pure Python. Adding a chemistry library solely for molecular weights would violate Never #10. Zero new dependencies.

## Code facts checked at `d8ee76aa`

- `backend/app/modules/process_stack/results_view.py::build` returns `run_id`, `draft_revision`, `outcome`, `label`, `value_label`, `streams`, `units`, `boundary`, `balances`, `findings`, `kpis`.
- `backend/app/modules/process_stack/draft_compiler.py::_stream_result` stores `mass_flow_kg_s`, `molar_flow_mol_s`, `mass_fractions`, and `reported` (plus `properties` from DWSIM snapshot) on each stream, and stores `energy_streams` with `properties` / duty.
- `backend/app/modules/process_stack/mixed_runtime.py::_whole_graph_balances` populates `run["mixed_solve"]["balances"]` with `carrier_mass` and culture fields (`in`, `out`, `residual`, `generated`, `tolerance`, `unit`, `passed`).
- `backend/app/modules/process_stack/dynamic_engine.py` populates `manifest["balances"]["aggregate"]` with `biomass`, `total_nitrogen`, and `oxygen` (`residual_abs_kg`, `residual_rel`) and `asserted`.
- `backend/app/modules/process_stack/dynamic_routes.py` mounts at `/workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic`.
- `frontend/src/components/process/RunResults.tsx::ResultsWorkspace` renders `<ViewStatus>` before the four `TABS` (`Summary`, `Boundary`, `Streams`, `Balances & findings`).
- `frontend/src/components/dynamic/RunResultsView.tsx` renders `<ul className="dyn-chips">` before `<h5>Key figures</h5>`.

## Scope

In scope:
- New pure read-only module `backend/app/modules/process_stack/balance_closure.py`:
  - `DEFAULT_REL_TOL = 1e-3` (0.1%) and `DEFAULT_ABS_TOL = 1e-9`.
  - `evaluate_draft_run_closure(run, document, *, rel_tol=DEFAULT_REL_TOL, abs_tol=DEFAULT_ABS_TOL) -> dict[str, Any]`:
    - Pure deterministic evaluation over persisted draft `run` and `document` (no solver/DWSIM calls, no AI calls, no DB writes).
    - Evaluates the following canonical checks (each row: `key`, `label`, `category` in `{"mass", "species", "element", "energy"}`, `status` in `{"evaluated", "not_modeled", "unavailable"}`, `passed: bool | None`, `in_value`, `out_value`, `generated_value`, `residual`, `relative_error`, `tolerance`, `unit`, `reason`):
      1. `total_mass` (`category="mass"`, `kg/s`): reuses `mixed_solve.balances.carrier_mass` when present (preserving its `passed` and `tolerance`), else boundary feed vs product mass flows (or `mass_balance.residual_kg_s` + `boundary_kg_s`).
      2. Species checks (`category="species"`):
         - `water` (`kg/s`): boundary `mass_flow_kg_s * mass_fractions["Water"]` when `Water` is modeled on boundary streams; otherwise `not_modeled`.
         - `o2` (`kg/s`): reuses `mixed_solve.balances.dissolved_o2` when present, else boundary `Oxygen`/`O2` compound mass flow when present; otherwise `not_modeled`.
         - `co2` (`kg/s` or `mol/s`): boundary `Carbon dioxide`/`CO2` compound mass flow when present, or `mixed_solve.balances.dic` when present; otherwise `not_modeled`.
         - `nitrogen` (`kg/s`): reuses `mixed_solve.balances.nitrogen` when present, else boundary `Nitrogen`/`N2`/`Ammonia` compound mass flow when present; otherwise `not_modeled`.
         - `biomass` (`kg/s`): included when `mixed_solve.balances.biomass` is present.
      3. Elemental checks (`category="element"`, `kg/s`): `carbon` (C), `nitrogen_element` (N), `oxygen_element` (O), `hydrogen_element` (H):
         - Uses an explicit table of exact IUPAC molecular-weight elemental fractions for recognized process compounds (`Water`/`H2O`, `Oxygen`/`O2`, `Carbon dioxide`/`CO2`, `Nitrogen`/`N2`, `Ammonia`/`NH3`, `Methane`/`CH4`, `Hydrogen`/`H2`, `Ethanol`, `Methanol`, `Carbon monoxide`/`CO`, `Glucose`, `Nitric acid`, `Urea`, `Sodium bicarbonate`, `Sodium carbonate`).
         - When all compounds present on boundary streams are recognized (and no unmodeled reaction/culture sink is missing from the boundary), computes elemental `in_value`, `out_value`, `residual = in - out`, `relative_error`, and `passed`.
         - When a boundary stream carries an unrecognized compound without a known formula, marks the affected elemental checks `status="unavailable"` with a clear reason naming the unrecognized compound (never silently omitting it or fabricating closure). When no compound containing that element is present in the draft, marks it `not_modeled`.
      4. `energy` (`category="energy"`, `kW`):
         - Extracts boundary material stream enthalpy flow (`kW`) from `properties` / `reported` (enthalpy flow in kW or W, or `mass_flow_kg_s * specific_enthalpy_kJ_kg`) and `energy_streams` duty (`kW`, signed inlet positive / outlet negative by unit attachment).
         - When enthalpy flows are reported on all boundary streams (and any connected energy streams report duty), evaluates `residual = enthalpy_in + duty_in - enthalpy_out - duty_out`, `relative_error`, and `passed`.
         - When enthalpy readback is absent (e.g., isothermal / T1 culture-only runs without enthalpy properties), reports `status="not_modeled"` with honest reason (never fabricates zero residual).
    - Computes overall verdict:
      - `verdict = "not_closed"` and `flagged = True` if ANY check with `status == "evaluated"` has `passed is False`.
      - `verdict = "closed"` and `flagged = False` if at least one check is `evaluated` and all evaluated checks have `passed is True`.
      - `verdict = "incomplete"` and `flagged = False` if zero checks could be evaluated (e.g., unsolved/failed run with no stream values).
    - Emits `failed_keys: list[str]`, `banner_message: str | None` (non-null whenever `flagged is True`, naming failing balance keys and worst relative error), `evaluated_count`, `failed_count`, `not_modeled_count`, `max_relative_error`, `checks`, and `summary_lines`.
  - `evaluate_dynamic_run_closure(manifest, *, rel_tol=DEFAULT_REL_TOL, abs_tol=DEFAULT_ABS_TOL) -> dict[str, Any]`:
    - Evaluates `manifest["balances"]["aggregate"]` (`biomass`, `total_nitrogen`, `oxygen`) against tolerance (`passed = abs_kg <= abs_tol or rel <= rel_tol`, and if `manifest["balances"].get("status") == "partial"` or missing, handles honestly without fabricating closure).
    - Explicitly includes `water`, `co2`, `carbon`, and `energy` as `status="not_modeled"` with honest T1 dynamic model reason.
    - Returns the same `BalanceClosureReport` schema (`run_kind="process_dynamic"`, `verdict`, `flagged`, `failed_keys`, `banner_message`, `checks`, `summary_lines`).
  - Helpers `draft_run_balance_closure(workspace_id, draft_id, run_id)` and `dynamic_run_balance_closure(workspace_id, draft_id, job_id)`.
- Automatic flagging on read (so unclosed results are flagged before anyone reads them):
  - `backend/app/modules/process_stack/results_view.py::build`:
    - Attaches `balance_closure = evaluate_draft_run_closure(run, document)` to the returned `ResultsView`.
    - When `balance_closure["flagged"]` is True, prepends a `{"severity": "error", "code": "BALANCE_NOT_CLOSED", "object": "Flowsheet", "message": balance_closure["banner_message"]}` finding to `findings`.
  - `backend/app/modules/process_stack/draft.py::_key_results`:
    - Adds compact `"balance_closure": {"verdict": ..., "flagged": ..., "failed_keys": ..., "banner_message": ...}` (when `run` and `document` are available) so Hermes sees an unclosed balance immediately.
- Read-only HTTP routes:
  - `GET /workspaces/{workspace_id}/process-drafts/{draft_id}/runs/{run_id}/balance-closure` on `backend/app/modules/process_stack/draft_routes.py`.
  - `GET /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/balance-closure` on `backend/app/modules/process_stack/dynamic_routes.py`.
- Hermes read tool (`backend/app/modules/agents/hermes/knowledge_read_tool.py` + `broker_mcp.py`):
  - Add view `"balance_closure"` to `_ALLOWED_VIEWS`, `_VIEW_ALLOWED_KEYS` (`{"view", "workspace_id", "draft_id", "job_id"}` — **zero new MCP schema properties**, preserving spec 368 local first-step budget), and `_KNOWLEDGE_READ_TOOL` enum in `broker_mcp.py`.
  - Resolves `job_id` as a Process draft `run_id` first, falling back to a Process dynamic `job_id` if not found in draft runs, returning the bounded `BalanceClosureReport`.
- Frontend:
  - Update `ResultsView` type in `frontend/src/api/processDraft.ts` with optional `balance_closure`.
  - In `frontend/src/components/process/RunResults.tsx`:
    - When `view?.balance_closure?.flagged` is True, render a prominent warning alert banner (`role="alert"`, `className="balance-closure-alert"`, `data-testid="balance-closure-banner"`) immediately below `<ViewStatus>` and **above** the results tabs (`"Bilancio non chiuso — verificare prima di usare i risultati"` + `banner_message`).
    - Inside the `Balances & findings` tab, render a `"Verifica chiusura bilanci"` table listing each check (`Bilancio`, `Categoria`, `Stato`, `Residuo`, `Errore relativo`, `Note`) with honest Italian labels (`Chiuso`, `Non chiuso`, `Non modellato`, `Non disponibile`). Keep all four existing `TABS` literal strings untouched.
  - In `frontend/src/components/dynamic/RunResultsView.tsx`:
    - Compute/surface a prominent top warning alert banner (`role="alert"`, `data-testid="dynamic-balance-closure-banner"`) above `<h5>Key figures</h5>` whenever any aggregate dynamic balance residual exceeds tolerance (`residual_rel > 1e-3 && residual_abs_kg > 1e-9`) or an action-event balance is open, so unclosed dynamic results are flagged before anyone reads KPIs or charts.
  - Add static frontend test `frontend/tests/409-balance-closure.mjs` and add it to the `build` chain in `frontend/package.json`.
- Update `backend/app/modules/process_stack/module.toml` entrypoints and regenerate `docs/MODULES.md`.

Out of scope (binding non-goals):
- Automatic data reconciliation / least-squares adjustment of unclosed streams: PARK in `docs/FUTURE_IMPROVEMENTS.md`.
- Custom user-defined molecular formula registries for arbitrary proprietary compounds: PARK in `docs/FUTURE_IMPROVEMENTS.md`.
- Schema migrations, AI/model calls, GPU work, or new Python/npm dependencies.

## Files likely touched

- `backend/app/modules/process_stack/balance_closure.py` (new), `backend/app/modules/process_stack/module.toml`
- `backend/app/modules/process_stack/results_view.py`, `backend/app/modules/process_stack/draft.py`, `backend/app/modules/process_stack/draft_routes.py`, `backend/app/modules/process_stack/dynamic_routes.py`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/tests/test_balance_closure_409.py` (new), `backend/tests/test_hermes_knowledge_read_343.py`
- `frontend/src/api/processDraft.ts`, `frontend/src/components/process/RunResults.tsx`, `frontend/src/components/process/RunResults.css`, `frontend/src/components/dynamic/RunResultsView.tsx`
- `frontend/tests/409-balance-closure.mjs` (new), `frontend/package.json`
- `docs/MODULES.md`, `docs/FUTURE_IMPROVEMENTS.md`, `docs/specs/STATUS.md`, `docs/specs/409-balance-closure.md`

## Acceptance criteria

1. `evaluate_draft_run_closure` returns `verdict="closed"`, `flagged=False` on a balanced multi-species flowsheet with recognized compounds (e.g., Water + O2 + CO2 + N2) and matching enthalpy/energy streams, verifying `total_mass`, species (`water`, `o2`, `co2`, `nitrogen`), elements (`carbon`, `nitrogen_element`, `oxygen_element`, `hydrogen_element`), and `energy` all `status="evaluated"` and `passed=True`.
2. Introducing a mass, species, elemental, or energy discrepancy above tolerance produces `verdict="not_closed"`, `flagged=True`, non-empty `failed_keys` and `banner_message`, and causes `results_view.build` to prepend a `BALANCE_NOT_CLOSED` error finding and expose `balance_closure.flagged == True`.
3. Missing enthalpy or unmodeled species (e.g. CO2 in a T1 run) are reported as `status="not_modeled"` (never fabricated as closed with zero residual); unrecognized compounds without known formulas mark affected elemental checks `status="unavailable"` with a clear reason.
4. `evaluate_dynamic_run_closure` evaluates `biomass`, `total_nitrogen`, and `oxygen` from `manifest["balances"]["aggregate"]`, marks `water`/`co2`/`carbon`/`energy` as `not_modeled`, and flags `verdict="not_closed"` / `flagged=True` whenever any aggregate balance exceeds tolerance (even when `asserted=False`).
5. Both read-only HTTP routes (`GET .../process-drafts/{draft_id}/runs/{run_id}/balance-closure` and `GET .../process/drafts/{draft_id}/dynamic/runs/{job_id}/balance-closure`) return 200 on valid runs and 404 on unknown IDs.
6. Hermes `jarvis_knowledge_read(view="balance_closure", workspace_id=..., draft_id=..., job_id=...)` works for both draft runs and dynamic runs with zero new top-level MCP schema properties (spec 368 test stays green).
7. Frontend `RunResults.tsx` renders `balance-closure-banner` (`role="alert"`) above the results tabs whenever `view.balance_closure.flagged` is True and renders `"Verifica chiusura bilanci"` in `Balances & findings`; `RunResultsView.tsx` renders `dynamic-balance-closure-banner` above `Key figures` when a dynamic balance does not close; `frontend/tests/409-balance-closure.mjs` and `npm run build` pass.
8. Focused pytest suite, ruff, mypy ratchet, gen-check, and clean-profile Chromium browser walk pass.

## Risk

Medium — new deterministic read-only diagnostic module, two read-only HTTP routes, Hermes read view, and Process/Dynamic UI warning banners. No schema migrations, no solver mutation, no auth/egress/credential paths. Coordinator severe diff review + clean-profile Chromium walk required.

## Verification plan

- Focused unit & API tests in `backend/tests/test_balance_closure_409.py` + `backend/tests/test_hermes_knowledge_read_343.py` + existing process results tests.
- `ruff check`, `scripts/check_typecheck_ratchet.py`, `scripts/gen_modules.py` + `git diff --exit-code`, `scripts/check_spec_status.py`.
- `(cd frontend && VITE_API_BASE_URL= npm run build)` including `frontend/tests/409-balance-closure.mjs`.
- Clean-profile Chromium walk (`e2e/guided_process_reach_walk.mjs` and/or `e2e/process_dynamic_physics_walk.mjs`) with software rendering (`--disable-gpu`) while L20261201074603-736c holds.
