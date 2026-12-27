# 517 — INHIBITORY-LIGHT-WASHOUT-1: Honest periodic branch resolution and coexistence uncertainty for inhibitory light forms

Status: planned
Depends on: none
Per il maintainer: Corregge il fotobioreattore quando la luce inibisce a bassa densità ma l'auto-ombreggiamento sostiene comunque la coltura, mostrando l'incertezza all'utente.

## Goal

Update `backend/app/modules/process_stack/pbr_unit.py::solve_periodic` (and its user-visible reporting in `evaluate_pbr` and the Process PBR view) so that photoinhibitory light forms (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`) with self-shading ($k_X > 0$) no longer assume that thin-culture decay ($\Lambda < D$) implies global washout or that the 24-hour map $F(X_0)$ has at most one sign change. Monotone light forms (`light.monod`, `light.hill`) and no-feedback cases ($q = 0, k_X = 0$) remain unchanged, while inhibitory self-shading cases use a bounded scan, preserve honest failure bounds, and expose branch-coexistence uncertainty to the user.

## Why

Spec 313 enabled all five registered light forms (`light.monod`, `light.haldane`, `light.steele`, `light.eilers_peeters_steady`, `light.hill`) in `resolve_growth_model` and `Growth`, and Spec 323 added flat-slab optics and wall transmittance to `Growth.light`. However, `solve_periodic` still relies on two monotone-light invariants:

1. `x_in == 0.0 and lambda_h < dilution` immediately returns `"washout"`, which is false when high surface PAR photoinhibits a thin culture ($\Lambda < D$) while self-shading ($k_X > 0$) at higher biomass attenuates irradiance into the productive window.
2. `_sign_pattern_ok` and the `f_low <= 0.0` check at `low = X_RESOLUTION` reject maps with two or more sign changes (such as $- \to + \to -$ for $X_{\text{in}} = 0$ bistability or $+ \to - \to + \to -$ for $X_{\text{in}} > 0$).

Without fixing this, `PhotobioreactorT1` can misclassify a viable self-shaded operating point as washout or fail with `PBR_BRANCH_UNRESOLVED` on valid photoinhibitory runs, and the UI/chat summaries still state unconditionally that $\Lambda < D$ implies washout.

## Removes or replaces

Replaces the unconditional `x_in == 0.0 and lambda_h < dilution` washout shortcut and the single-sign-change-only assumption in `pbr_unit.py::solve_periodic` for inhibitory light forms with `extinction > 0`, as well as the unconditional "Λ < D implies washout" phrasing in Process PBR user-facing explanations when inhibitory self-shading applies. Nothing is deleted from the monotone or no-feedback paths.

## What you will see

Nei risultati del fotobioreattore in Process, quando il modello usa una curva di luce con fotoinibizione e auto-ombreggiamento, il ramo produttivo auto-ombreggiato viene trovato anche se la coltura sottile decadrebbe.
Accanto al risultato compaiono un avviso e una nota che segnalano l'eventuale coesistenza tra dilavamento e stato produttivo (dipendenza dall'inoculo iniziale).
Nessun comportamento cambia per i modelli di luce monotoni o senza retroazione.

## Code facts checked at `b2bea63d`

- `backend/app/modules/bio_models/forms.py::light_monod`, `backend/app/modules/bio_models/forms.py::light_hill` are monotone non-decreasing in irradiance `I >= 0`, whereas `backend/app/modules/bio_models/forms.py::light_haldane`, `backend/app/modules/bio_models/forms.py::light_steele`, and `backend/app/modules/bio_models/forms.py::light_eilers_peeters_steady` are non-monotone (photoinhibitory at high `I`).
- `backend/app/modules/process_stack/pbr_unit.py::Growth._light_response` and `backend/app/modules/process_stack/pbr_unit.py::Growth._light_scalar` dispatch all five `light.*` forms; `Growth.light` multiplies `par` by `self.wall_transmittance` and averages over `cylinder.response_average_tau` or `slab.response_average_tau`, while `Growth.thin_net_growth` evaluates `self._light_scalar(par)` at `biomass -> 0` and `N = inlet[1]`.
- `backend/app/modules/process_stack/pbr_unit.py::solve_periodic` handles `no_feedback = q == 0.0 and growth.extinction == 0.0` via `_linear_fixed_point` / `washout` / `_no_finite`, then returns `_Solution("washout", ...)` immediately whenever `x_in == 0.0 and lambda_h < dilution`, requires `f_low > 0.0` at `low = X_RESOLUTION` (when `x_in == 0.0`), and rejects any evaluation history failing `_sign_pattern_ok`.
- `backend/app/modules/process_stack/pbr_unit.py::_sign_pattern_ok` requires at most one sign change in `F(X_0)` from positive to negative.
- `backend/app/modules/process_stack/pbr_unit.py::evaluate_pbr` emits `PBR_WASHOUT` in `findings`, `CAVEATS`, `branch`, and `numerics` on the unit result.
- `frontend/src/components/process/pbrLogic.ts::branchExplanation`, `frontend/src/components/process/PbrResults.tsx`, and `backend/app/modules/workspace_actions/service.py` explain `washout` and `productive` branches to users in terms of `Λ` vs `D`.

## Capability map entries touched

- `none` (modifies existing `process_stack` unit solver and existing Process PBR result presentation; adds no new backend module, route, or AI tool).

## Scope

In scope:
- Classify light forms in `pbr_unit.py` into monotone (`light.monod`, `light.hill`) vs inhibitory (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`).
- Preserve exact existing behavior in `solve_periodic` for:
  - `no_feedback` ($q = 0$ and $k_X = 0$), including `_linear_fixed_point`, `washout`, and `PBR_NO_FINITE_PRODUCTIVE_STATE`.
  - Monotone light forms (`light.monod`, `light.hill`), including `x_in == 0.0 and lambda_h < dilution` -> `washout`, `TIE_REL` check, `_brent`, and `_sign_pattern_ok`.
- For inhibitory light forms with `extinction > 0`:
  - Remove the blind `x_in == 0.0 and lambda_h < dilution` washout return; perform a deterministic, bounded scan over feasible biomass $X_0 \in [X_{\text{low}}, X_{\text{high}}]$ (capped by `z_in / q` when $q > 0$ or `_tau_cap(growth)` / `MAX_DOUBLINGS` when $q = 0$, and bounded by `_Clock`) to detect positive lobes $F(X_0) > 0$ even when $F(X_{\text{low}}) \le 0$.
  - Define an explicit, deterministic branch-selection rule when multiple roots/branches coexist (e.g., bistability with stable washout at $X = 0$, unstable ignition threshold $X_{\text{crit}}$, and stable productive branch $X^* > X_{\text{crit}}$, or multiple sign changes for $X_{\text{in}} > 0$): bracket and converge the stable productive root ($+ \to -$ crossing) with `_brent` and `certify`, or return `washout` only when the bounded scan finds no productive lobe above solver resolution.
  - Record bounded scan / coexistence metadata on `_Solution` / `numerics` (e.g., whether thin-culture $\Lambda < D$ coexists with a productive branch, or whether no productive lobe was found within `[X_low, X_high]` up to the scan grid resolution).
  - Surface user-visible uncertainty: emit a typed `finding` (e.g., `PBR_BISTABLE_LIGHT_INHIBITION` or similar info/warning) and `caveats` note in `evaluate_pbr`, and update `pbrLogic.ts` / `PbrResults.tsx` / `workspace_actions/service.py` so inhibitory self-shading results do not falsely claim that $\Lambda < D$ guarantees washout or that a productive periodic state is reachable from arbitrarily small inoculum without sufficient initial biomass.

Out of scope (binding non-goals):
- Changing `bio_models/forms.py` equations, adding new light forms, or altering `cylinder.py` / `slab.py` optics kernels.
- Dynamic ODE time-stepping (`dynamic_engine.py`) or T2 ray-traced optics (`optics_t2.py`).
- Database schema migrations or new API endpoints.
- Changing monotone (`light.monod`, `light.hill`) or no-feedback numerical tolerances or branch rules.

## Files likely touched

- `backend/app/modules/process_stack/pbr_unit.py`
- `backend/app/modules/workspace_actions/service.py`
- `frontend/src/components/process/pbrLogic.ts`
- `frontend/src/components/process/PbrResults.tsx`
- `backend/tests/test_pbr_unit_170_science.py` (or a dedicated `backend/tests/test_pbr_inhibitory_washout_517.py`)
- `frontend/tests/` (if literal strings in `pbrLogic.ts` / `PbrResults.tsx` are asserted)

## Design constraints

- Determinism: the bounded scan grid and root selection must be 100% deterministic across runs and respect `WALL_CAP_S` / `_Clock`.
- Honesty & bounds: never extrapolate beyond `_tau_cap(growth)` (`PBR_OPTICS_OUT_OF_RANGE`) or `z_in / q`; if a bounded scan finds no productive root, state clearly that none was found on the bounded grid rather than claiming mathematical impossibility if sub-grid narrow lobes cannot be ruled out.
- Backwards compatibility: existing `test_pbr_unit_170.py`, `test_pbr_unit_170_science.py`, `test_reactor_growth_forms_313.py`, `test_flat_slab_pbr_cases.py`, and `test_tubular_pbr_walk_cases.py` must continue to pass without relaxing tolerances or assertions.
- Periodic certification (`certify`) remains unchanged: any returned productive `x_star` must still pass full 3-state `(X, N, O2)` periodicity, positivity, and $Z$-identity checks.

## Acceptance criteria

1. For an inhibitory light form (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`) with $k_X > 0$, $X_{\text{in}} = 0$, and $\Lambda < D$ where self-shading sustains a productive periodic orbit, `solve_periodic` finds and `certify` certifies the productive branch (`x_star > 0`) instead of returning `"washout"` or raising `PBR_BRANCH_UNRESOLVED`.
2. For an inhibitory light form with $k_X > 0$, $X_{\text{in}} = 0$, and $\Lambda < D$ where dilution exceeds even the peak self-shaded growth rate across the bounded feasible range, `solve_periodic` returns `"washout"` (`x_star == 0.0`).
3. For an inhibitory light form with $X_{\text{in}} > 0$ exhibiting multiple sign changes in $F(X_0)$ (e.g., $+ \to - \to + \to -$), `solve_periodic` handles the bounded scan cleanly and either certifies the valid productive root or raises a clear typed `PbrFailure` rather than failing on an implicit single-sign-change assumption.
4. All monotone (`light.monod`, `light.hill`) and no-feedback ($q = 0, k_X = 0$) cases behave identically to the baseline.
5. `evaluate_pbr` and the Process PBR UI/summary expose clear user-visible uncertainty when inhibitory light + self-shading coexistence is active or possible (distinguishing thin-culture decay $\Lambda < D$ from global washout and noting inoculum/basin sensitivity).
6. Offline regression tests, `ruff`, backend tests, and frontend build/tests pass.

## Required tests

- `backend/tests/test_pbr_inhibitory_washout_517.py` (offline, deterministic):
  - Coexistence case for `light.haldane`, `light.steele`, and `light.eilers_peeters_steady` with $X_{\text{in}} = 0$, $k_X > 0$, $\Lambda < D$: verify `solve_periodic` returns `"productive"`, `certify` passes, and independent forward integration from $X_0 = x^*$ confirms periodicity while forward integration from $X_0 \ll X_{\text{crit}}$ decays to $0$ (proving coexistence).
  - True inhibitory washout case ($\Lambda < D$, high $D$ above self-shaded maximum): verify `solve_periodic` returns `"washout"`.
  - Inhibitory $X_{\text{in}} > 0$ multi-sign-change case: verify bounded root resolution and certification.
  - Monotone (`light.monod`, `light.hill`) and no-feedback ($q = 0, k_X = 0$) regression parity checks.
  - `evaluate_pbr` user-visible uncertainty check: verify `findings`, `caveats`, and `numerics` surface coexistence/inoculum uncertainty when applicable.
- Frontend `.mjs` test update/addition covering the updated PBR branch/uncertainty explanation if strings change.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated, summary written.
