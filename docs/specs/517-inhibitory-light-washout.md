# 517 — INHIBITORY-LIGHT-WASHOUT-1: Honest periodic branch resolution and coexistence uncertainty for inhibitory light forms

Status: ready
Depends on: none
Per il maintainer: Corregge il fotobioreattore quando la luce inibisce a bassa densità ma l'auto-ombreggiamento sostiene la coltura, mostrando limiti e incertezza.

## Goal

Update `backend/app/modules/process_stack/pbr_unit.py::solve_periodic` (and its user-visible reporting in `evaluate_pbr`, `pbr_adapter.py`, `workspace_actions/service.py`, and the Process PBR view) so that photoinhibitory light forms (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`) with self-shading ($k_X > 0$) no longer assume that thin-culture decay ($\Lambda < D$) implies global washout or that the 24-hour map $F(X_0)$ has at most one sign change. Monotone light forms (`light.monod`, `light.hill`), no-feedback cases ($q = 0, k_X = 0$), nitrogen-only feedback ($q > 0, k_X = 0$), and thin-culture `tie` handling remain unchanged. For inhibitory self-shading cases:

- Positive biomass inlet ($X_{\text{in}} > 0$) never returns `"washout"`.
- `"washout"` is returned only when $X_{\text{in}} = 0$ and a defensible exclusion bound rules out any productive periodic branch; an unresolvable or truncated scan raises `PBR_BRANCH_UNRESOLVED` (or `PBR_OPTICS_OUT_OF_RANGE` / `PBR_NO_FINITE_PRODUCTIVE_STATE`), never `"washout"`.
- When multiple stable positive branches exist, deterministically select the highest resolved stable positive branch and report discovered alternatives and scan/optical limits on successful results, while unresolved `PBR_BRANCH_UNRESOLVED` exits carry an actionable bounded failure message with scan interval, resolution, termination reason, and uncertainty through the adapter, UI, and chat brief.

## Why

Spec 313 enabled all five registered light forms (`light.monod`, `light.haldane`, `light.steele`, `light.eilers_peeters_steady`, `light.hill`) in `Growth`, and Spec 323 added flat-slab optics and wall transmittance to `Growth.light`. However, `solve_periodic` still relies on two monotone-light invariants:

1. `x_in == 0.0 and lambda_h < dilution` immediately returns `"washout"`, which is false when high surface PAR photoinhibits a thin culture ($\Lambda < D$) while self-shading ($k_X > 0$) at higher biomass attenuates irradiance into the productive window.
2. The single-sign-change assumption and the `f_low <= 0.0` check at `low = X_RESOLUTION` reject maps with two or more sign changes (such as $- \to + \to -$ for $X_{\text{in}} = 0$ bistability or $+ \to - \to + \to -$ for $X_{\text{in}} > 0$).

Conversely, replacing the shortcut with an unguarded finite scan would be equally unsound: if a finite scan over $X_0$ misses a narrow positive lobe of $F(X_0)$, or if a trial hits the optical-depth limit or fails, returning `"washout"` would fabricate a global washout claim without an exclusion bound. Meanwhile, Process PBR UI and chat summaries still state unconditionally that $\Lambda < D$ implies washout.

## Removes or replaces

Replaces the unconditional `x_in == 0.0 and lambda_h < dilution` washout shortcut and the single-sign-change-only assumption in `backend/app/modules/process_stack/pbr_unit.py::solve_periodic` for inhibitory light forms with `extinction > 0`, as well as the unconditional "Λ < D implies washout" phrasing in Process PBR user-facing explanations when inhibitory self-shading applies. Nothing is deleted from the monotone, no-feedback, nitrogen-only-feedback, thin-culture `tie`, or `_Clock` `TimeoutError` paths.

## What you will see

Apri Process, seleziona il fotobioreattore e apri i risultati, quando il modello usa una curva di luce con fotoinibizione e auto-ombreggiamento:
- Se esiste un ramo produttivo auto-ombreggiato risolvibile, il solutore sceglie deterministicamente il ramo stabile positivo più alto e segnala eventuali rami alternativi, la coesistenza con il dilavamento (dipendenza dall'inoculo) e i limiti della ricerca.
- Il dilavamento (`washout`) viene dichiarato solo con ingresso nullo ($X_{\text{in}} = 0$) e un limite di esclusione difendibile; se non è possibile escludere rami produttivi stretti o la scansione è troncata, il solutore fallisce con `PBR_BRANCH_UNRESOLVED` (o `PBR_OPTICS_OUT_OF_RANGE`) mostrando un messaggio limitato e azionabile con intervallo scansionato, risoluzione, motivo di terminazione e incertezza anche nell'adattatore, nella UI e nella chat.
- Nessun comportamento cambia per i modelli di luce monotoni, senza retroazione o con sola retroazione da azoto ($k_X = 0$).

## Code facts

- `backend/app/modules/bio_models/forms.py::light_monod`, `backend/app/modules/bio_models/forms.py::light_hill` are monotone non-decreasing in irradiance `I >= 0`, whereas `backend/app/modules/bio_models/forms.py::light_haldane`, `backend/app/modules/bio_models/forms.py::light_steele`, and `backend/app/modules/bio_models/forms.py::light_eilers_peeters_steady` are non-monotone (photoinhibitory at high `I`).
- `backend/app/modules/process_stack/pbr_unit.py::Growth._light_response` and `backend/app/modules/process_stack/pbr_unit.py::Growth._light_scalar` dispatch all five `light.*` forms; `Growth.light` applies `self.wall_transmittance`, checks `tau > cylinder.TAU_MAX` (`_optics_failure`), and calls `backend/app/modules/bio_models/cylinder.py::response_average_tau` (whose docstring notes it is uncapped) or `backend/app/modules/bio_models/slab.py::response_average_tau` (after `slab.optical_depth`, which rejects `biomass < 0`), while `Growth.thin_net_growth` evaluates `self._light_scalar(par)` at `N = self.inlet[1]`.
- `backend/app/modules/process_stack/pbr_unit.py::solve_periodic` guards `x_in == 0.0 and tie` (`abs(lambda_h - dilution) <= TIE_REL * dilution`) with `_unresolved`, handles `no_feedback` (`q == 0.0 and growth.extinction == 0.0`) via `_linear_fixed_point` / `"washout"` / `_no_finite`, then returns `_Solution("washout", ...)` immediately whenever `x_in == 0.0 and lambda_h < dilution`, requires `f_low > 0.0` at `low = X_RESOLUTION` (when `x_in == 0.0`), and rejects any evaluation history failing `_sign_pattern_ok`.
- `backend/app/modules/process_stack/pbr_unit.py::_sign_pattern_ok` requires at most one sign change in `F(X_0)` from positive to negative.
- `backend/app/modules/process_stack/pbr_unit.py::_tau_cap` and `backend/app/modules/process_stack/pbr_unit.py::_optics_failure` enforce `PBR_OPTICS_OUT_OF_RANGE` at `cylinder.TAU_MAX`; `backend/app/modules/process_stack/pbr_unit.py::_Clock` enforces `WALL_CAP_S` by raising `TimeoutError`, and `backend/app/modules/process_stack/mixed_runtime.py::_call_evaluator` maps `TimeoutError` to `JARVIS_UNIT_TIMEOUT` and `PbrFailure` to `exc.code` with `str(exc)[:600]` and `detail`.
- `backend/app/modules/process_stack/pbr_unit.py::PbrFailure` truncates its message to 600 chars; `evaluate_pbr` emits `PBR_WASHOUT` in `findings`, `CAVEATS` in `caveats`, `branch`, and `numerics` **only** when `solve_periodic` and `certify` succeed (unresolved runs raise `PbrFailure` with no `findings` or `numerics`).
- `backend/app/modules/process_stack/pbr_adapter.py::PbrUnitT1Evaluator._run` maps `PbrFailure` to `EvaluationRefusal("invalid_input", exc.code, str(exc))`.
- `frontend/src/components/process/pbrLogic.ts::branchExplanation`, `growthVersusDilution`, `pbrFailureHeading`, `frontend/src/components/process/PbrResults.tsx` (which renders `firstSentence(failure.message)` and full `failure.message` in `title` on failure), and `backend/app/modules/workspace_actions/service.py::_pbr_brief_rows` / `_BRANCH_MEANING` (which surfaces `errors.code` and `errors.message[:240]` on failure, and `branch` + `_BRANCH_MEANING` on success) present PBR outcomes to users and chat.

## Review decisions

Accepted the exclusion and branch selection concerns. A finite search can report only resolved roots. A failed trial must split the search interval so a bracket never spans a known gap. Accepted the three follow-up findings. Failures use the existing bounded message, deadlines retain TimeoutError, and validation covers intermediate states even in darkness, before the early returns in Growth.light. A pre-scan tie retains its existing diagnostic because no scan took place.

## Capability map entries touched

- `none` (modifies existing `process_stack` unit solver, headless adapter, and Process PBR result/brief presentation; adds no new backend module, route, or AI tool).

## Scope

In scope:
- Classify light forms in `backend/app/modules/process_stack/pbr_unit.py` into monotone (`light.monod`, `light.hill`) vs inhibitory (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`).
- Preserve exact existing behavior in `solve_periodic` and runtime handling for:
  - Thin-culture `tie` guard (`x_in == 0.0 and abs(lambda_h - dilution) <= TIE_REL * dilution` -> `PBR_BRANCH_UNRESOLVED`).
  - `no_feedback` ($q = 0$ and $k_X = 0$), including `_linear_fixed_point`, `"washout"`, and `PBR_NO_FINITE_PRODUCTIVE_STATE`.
  - Nitrogen-only feedback ($q > 0$ and $k_X = 0$), where irradiance is unattenuated by biomass and $F(X_0)$ remains monotone in nitrogen depletion.
  - Monotone light forms (`light.monod`, `light.hill`), including `x_in == 0.0 and lambda_h < dilution` -> `"washout"`, `_brent`, and `_sign_pattern_ok`.
  - `_Clock` raising `TimeoutError` on `WALL_CAP_S` / deadline expiry and `mixed_runtime.py::_call_evaluator` mapping `TimeoutError` to `JARVIS_UNIT_TIMEOUT` (never convert `_Clock` `TimeoutError` into `PbrFailure`).
- For inhibitory light forms with `extinction > 0`:
  - **Never washout on positive inlet**: when $X_{\text{in}} > 0$, `"washout"` is forbidden; `solve_periodic` must either certify a positive periodic branch (`"productive"`) or raise a typed `PbrFailure` (`PBR_BRANCH_UNRESOLVED`, `PBR_OPTICS_OUT_OF_RANGE`, `PBR_NO_FINITE_PRODUCTIVE_STATE`)—or `TimeoutError` if `_Clock` expires.
  - **Enforce optical domain throughout every trajectory**: enforce `0 <= tau <= cylinder.TAU_MAX` and finite non-negative biomass on every evaluation of `Growth.light`—including all intermediate ODE RHS evaluations inside `_seeded_orbit`, `_integrate`, and `certify`—before calling the uncapped `cylinder.response_average_tau` / `slab.response_average_tau` kernels, raising `PBR_OPTICS_OUT_OF_RANGE` (or `PBR_NONPHYSICAL_STATE`) rather than clamping or extrapolating.
  - **Never infer sign or exclusion from invalid trials; distinguish truncation from valid resolution**: if a trial evaluation at $X_0$ fails (e.g., `PBR_OPTICS_OUT_OF_RANGE`, `PBR_NONPHYSICAL_STATE`, or `PBR_PERIODIC_STEADY_FAILED`), that trial provides no sign of $F(X_0)$, no bracket endpoint, and no washout exclusion bound. Distinguish domain truncation (reaching `_tau_cap(growth)`, `MAX_DOUBLINGS`, or an optical-domain failure on an upper trial) from a valid negative crossing or exclusion bound: truncation alone cannot certify `"washout"`.
  - **Bounded scan & exclusion-bound rule for `"washout"`**: remove the blind `x_in == 0.0 and lambda_h < dilution` washout return. Perform a deterministic, bounded scan over feasible biomass $X_0 \in [X_{\text{low}}, X_{\text{high}}]$ (bounded by `z_in / q` when $q > 0$, `_tau_cap(growth)` / doubling cap when $q = 0$, and `_Clock`). If the scan finds no productive lobe when $X_{\text{in}} = 0$, return `"washout"` **only** when a defensible exclusion bound proves that no productive periodic state can exist (for example, peak attainable daily net growth across all optical depths/irradiances is strictly below $D$). Otherwise, raise `PBR_BRANCH_UNRESOLVED` (or `PBR_OPTICS_OUT_OF_RANGE` if blocked by the optical cap) rather than claiming `"washout"`.
  - **Deterministic branch selection**: when one or more stable positive roots ($+ \to -$ crossings) are resolved on the valid domain, deterministically select and `certify` the **highest resolved stable positive branch** $X^* > 0$.
  - **Successful vs unresolved reporting (no findings/numerics on unresolved failure)**:
    - On **successful** runs (`"productive"` or `"washout"`), record discovered alternative branches/coexistence and active domain/scan/optical limits in `numerics` and surface them via `evaluate_pbr` `findings` and `caveats`.
    - On **unresolved failures** (`PBR_BRANCH_UNRESOLVED`), `evaluate_pbr` raises `PbrFailure` and cannot use successful `findings` or `numerics`. Instead, `PbrFailure` must carry an actionable, bounded failure message (within the 600-char `PbrFailure`/`SegmentFailure` cap, with key facts concise enough for `PbrResults.tsx` `firstSentence` and `workspace_actions/service.py` 240-char brief) stating: the actual scan interval $[X_{\text{low}}, X_{\text{high}}]$, the scan/solver resolution, the termination reason, and the coexistence/sub-grid uncertainty. Carry this failure message and uncertainty faithfully through `pbr_adapter.py` (`EvaluationRefusal`), Process PBR UI (`PbrResults.tsx` / `pbrLogic.ts`), and chat brief (`workspace_actions/service.py::_pbr_brief_rows`).
  - **User-facing wording**: update `frontend/src/components/process/pbrLogic.ts` (`branchExplanation`, `growthVersusDilution`), `frontend/src/components/process/PbrResults.tsx`, and `backend/app/modules/workspace_actions/service.py::_BRANCH_MEANING` so inhibitory self-shading results do not falsely claim that $\Lambda < D$ guarantees washout or that a productive periodic state is reachable from arbitrarily small inoculum.

Out of scope (binding non-goals):
- Changing `backend/app/modules/bio_models/forms.py` equations, adding new light forms, or altering `backend/app/modules/bio_models/cylinder.py` / `backend/app/modules/bio_models/slab.py` optics kernels.
- Dynamic ODE time-stepping (`backend/app/modules/process_stack/dynamic_engine.py`) or T2 ray-traced optics (`backend/app/modules/process_stack/optics_t2.py`).
- Database schema migrations or new API endpoints.
- Changing monotone (`light.monod`, `light.hill`), no-feedback, nitrogen-only-feedback ($k_X = 0$), `tie`, or `_Clock` `TimeoutError` behavior.

## Files likely touched

- `backend/app/modules/process_stack/pbr_unit.py`
- `backend/app/modules/process_stack/pbr_adapter.py`
- `backend/app/modules/workspace_actions/service.py`
- `frontend/src/components/process/pbrLogic.ts`
- `frontend/src/components/process/PbrResults.tsx`
- `backend/tests/test_pbr_inhibitory_washout_517.py`
- `frontend/tests/170-pbr-unit.mjs` (or a dedicated `.mjs` test in `frontend/tests/` registered in `frontend/package.json`)
- `e2e/` browser walk covering Process PBR success and failure paths

## Design constraints

- Determinism: the bounded scan grid, exclusion-bound check, and highest-branch selection must be 100% deterministic across runs and respect `WALL_CAP_S` / `_Clock`.
- Honesty & bounds: never extrapolate beyond `_tau_cap(growth)` (`PBR_OPTICS_OUT_OF_RANGE`) or `z_in / q`; never claim `"washout"` without $X_{\text{in}} = 0$ and a defensible exclusion bound; never infer sign/exclusion from invalid trials or truncated scans; never hide alternative branches or sub-grid/domain limits.
- Keep it simple: avoid unnecessary internal freezing; keep internal helper names, scan grid parameterization, and internal data structures simple and flexible as long as the observable solver contract, typed `PbrFailure` codes/messages, `_Clock` `TimeoutError` handling, and reported `numerics`/`findings`/`caveats` invariants hold.
- Backwards compatibility: existing `test_pbr_unit_170.py`, `test_pbr_unit_170_science.py`, `test_reactor_growth_forms_313.py`, `test_flat_slab_pbr_cases.py`, and `test_tubular_pbr_walk_cases.py` must continue to pass without relaxing tolerances or assertions.
- Periodic certification (`certify`) remains unchanged: any returned productive `x_star` must still pass full 3-state `(X, N, O2)` periodicity, positivity, and $Z$-identity checks.

## Acceptance criteria

1. For an inhibitory light form (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`) with $k_X > 0$, $X_{\text{in}} = 0$, and $\Lambda < D$ where self-shading sustains a **resolvable** productive periodic orbit within the valid domain, `solve_periodic` selects the highest resolved stable positive branch and `certify` certifies it (`branch == "productive"`, `x_star > 0`) instead of returning `"washout"` or raising `PBR_BRANCH_UNRESOLVED`.
2. For an inhibitory light form with $k_X > 0$, $X_{\text{in}} = 0$, and $\Lambda < D$:
   - `"washout"` (`x_star == 0.0`) is returned **only** when a defensible exclusion bound rules out any productive branch.
   - When a finite scan finds no productive lobe and no defensible exclusion bound holds (or the scan is truncated without valid resolution), `solve_periodic` raises `PBR_BRANCH_UNRESOLVED` (or `PBR_OPTICS_OUT_OF_RANGE` if blocked by the optical cap) rather than returning `"washout"`. Invalid trials never count as sign/exclusion evidence, and truncation is distinguished from valid resolution.
3. For an inhibitory light form with $X_{\text{in}} > 0$ (including multi-sign-change maps such as $+ \to - \to + \to -$), `solve_periodic` **never** returns `"washout"`; it deterministically selects and certifies the highest resolved stable positive branch (reporting alternatives and limits) or raises a typed `PbrFailure` (or `TimeoutError` if `_Clock` expires).
4. Optical domain (`0 <= tau <= cylinder.TAU_MAX`, finite non-negative biomass) is enforced throughout every trajectory including intermediate ODE evaluations before calling capped/uncapped optics kernels (`PBR_OPTICS_OUT_OF_RANGE` / `PBR_NONPHYSICAL_STATE`). Separately, `_Clock` / `WALL_CAP_S` retains its `TimeoutError` and existing `mixed_runtime.py` `JARVIS_UNIT_TIMEOUT` handling rather than converting timeouts to `PbrFailure`.
5. All monotone (`light.monod`, `light.hill`), no-feedback ($q = 0, k_X = 0$), nitrogen-only-feedback ($q > 0, k_X = 0$), and thin-culture `tie` cases behave identically to the baseline.
6. Successful runs expose coexistence uncertainty, alternatives, and limits via `evaluate_pbr` `findings`/`caveats`/`numerics`, `workspace_actions/service.py`, and the Process PBR UI. Unresolved `PBR_BRANCH_UNRESOLVED` failures do not use `findings`/`numerics` and instead carry an actionable bounded failure message with actual scan interval, resolution, termination reason, and uncertainty through `PbrFailure`, `pbr_adapter.py`, Process PBR UI (`PbrResults.tsx` / `pbrLogic.ts`), and chat brief (`workspace_actions/service.py`).
7. Offline regression tests, `ruff`, backend tests, frontend build/tests, and an AI browser walk from `e2e/` covering both successful Process PBR results and the `PBR_BRANCH_UNRESOLVED` failure path pass with evidence attached.

## Required tests

- `backend/tests/test_pbr_inhibitory_washout_517.py` (offline, deterministic):
  - Resolvable coexistence case for `light.haldane`, `light.steele`, and `light.eilers_peeters_steady` with $X_{\text{in}} = 0$, $k_X > 0$, $\Lambda < D$: verify `solve_periodic` returns `"productive"` at the highest resolved stable positive branch, `certify` passes, and independent forward integration from $X_0 = x^*$ confirms periodicity while forward integration from $X_0 \ll X_{\text{crit}}$ decays to $0$.
  - True inhibitory washout with defensible exclusion bound ($X_{\text{in}} = 0$, $\Lambda < D$, dilution above peak attainable self-shaded growth): verify `"washout"`.
  - Narrow-lobe / unresolved scan without exclusion bound ($X_{\text{in}} = 0$, finite scan resolves no productive lobe and no exclusion bound holds): verify `PBR_BRANCH_UNRESOLVED`, never `"washout"`, and verify the bounded failure message reports the actual scan interval, resolution, termination reason, and uncertainty (without relying on `findings`/`numerics`).
  - Optical-domain and invalid-trial/truncation checks: verify intermediate trajectory evaluations exceeding `TAU_MAX` (or negative/non-finite biomass) raise `PBR_OPTICS_OUT_OF_RANGE` (or `PBR_NONPHYSICAL_STATE`) before calling the optics kernel; verify invalid/failed upper trials never infer sign or exclusion; verify domain truncation is distinguished from valid resolution.
  - `_Clock` timeout check (tested separately from `PbrFailure`): verify `_Clock` deadline expiry raises `TimeoutError` and `mixed_runtime.py` maps it to `JARVIS_UNIT_TIMEOUT`.
  - Nonzero inlet ($X_{\text{in}} > 0$) multi-sign-change case: verify `"washout"` is never returned, highest resolved stable positive branch is selected and certified, and alternatives/limits are reported.
  - Regression parity checks for monotone (`light.monod`, `light.hill`), no-feedback ($q = 0, k_X = 0$), nitrogen-only-feedback ($q > 0, k_X = 0$), and thin-culture `tie` (`x_in == 0.0`).
  - Adapter, brief, and `evaluate_pbr` reporting checks: verify `findings`, `caveats`, and `numerics` on successful coexistence/washout runs, and verify `PBR_BRANCH_UNRESOLVED` failure message propagation through `pbr_adapter.py` (`EvaluationRefusal`) and `workspace_actions/service.py::_pbr_brief_rows` (chat brief).
- Frontend `.mjs` test update/addition covering `branchExplanation`, `growthVersusDilution`, and `PbrResults.tsx` (both coexistence/limits wording on success and `PBR_BRANCH_UNRESOLVED` failure rendering with scan interval/resolution/termination/uncertainty).
- AI browser walk in `e2e/` from a clean browser profile at `/` using visible controls only, verifying both the updated Process PBR results view and the `PBR_BRANCH_UNRESOLVED` failure path in the browser UI (with evidence directory attached at implementation time).

## Definition of done

Test gate green (see `AGENTS.md`), AI browser walk evidence attached for Process PBR UI changes (including failure path), acceptance criteria met, spec status updated, summary written.
