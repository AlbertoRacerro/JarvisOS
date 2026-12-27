# 517 — INHIBITORY-LIGHT-WASHOUT-1: Honest periodic branch resolution and coexistence uncertainty for inhibitory light forms

Status: planned
Depends on: none
Per il maintainer: Corregge il fotobioreattore quando la luce inibisce a bassa densità ma l'auto-ombreggiamento sostiene la coltura, mostrando limiti e incertezza.

## Goal

Update `backend/app/modules/process_stack/pbr_unit.py::solve_periodic` (and its user-visible reporting in `evaluate_pbr`, `workspace_actions/service.py`, and the Process PBR view) so that photoinhibitory light forms (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`) with self-shading ($k_X > 0$) no longer assume that thin-culture decay ($\Lambda < D$) implies global washout or that the 24-hour map $F(X_0)$ has at most one sign change. Monotone light forms (`light.monod`, `light.hill`), no-feedback cases ($q = 0, k_X = 0$), nitrogen-only feedback ($q > 0, k_X = 0$), and thin-culture `tie` handling remain unchanged. For inhibitory self-shading cases:

- Positive biomass inlet ($X_{\text{in}} > 0$) never returns `"washout"`.
- `"washout"` is returned only when $X_{\text{in}} = 0$ and a defensible exclusion bound rules out any productive periodic branch; a finite scan that merely misses a narrow productive lobe must return `PBR_BRANCH_UNRESOLVED` (`unresolved`), never `"washout"`.
- When multiple stable positive branches exist, deterministically select the highest resolved stable positive branch and report discovered alternatives and scan/optical/clock limits to the user.

## Why

Spec 313 enabled all five registered light forms (`light.monod`, `light.haldane`, `light.steele`, `light.eilers_peeters_steady`, `light.hill`) in `Growth`, and Spec 323 added flat-slab optics and wall transmittance to `Growth.light`. However, `solve_periodic` still relies on two monotone-light invariants:

1. `x_in == 0.0 and lambda_h < dilution` immediately returns `"washout"`, which is false when high surface PAR photoinhibits a thin culture ($\Lambda < D$) while self-shading ($k_X > 0$) at higher biomass attenuates irradiance into the productive window.
2. The single-sign-change assumption and the `f_low <= 0.0` check at `low = X_RESOLUTION` reject maps with two or more sign changes (such as $- \to + \to -$ for $X_{\text{in}} = 0$ bistability or $+ \to - \to + \to -$ for $X_{\text{in}} > 0$).

Conversely, replacing the shortcut with an unguarded finite scan would be equally unsound: if a finite scan over $X_0$ misses a narrow positive lobe of $F(X_0)$, returning `"washout"` would fabricate a global washout claim without an exclusion bound. Meanwhile, Process PBR UI and chat summaries still state unconditionally that $\Lambda < D$ implies washout.

## Removes or replaces

Replaces the unconditional `x_in == 0.0 and lambda_h < dilution` washout shortcut and the single-sign-change-only assumption in `backend/app/modules/process_stack/pbr_unit.py::solve_periodic` for inhibitory light forms with `extinction > 0`, as well as the unconditional "Λ < D implies washout" phrasing in Process PBR user-facing explanations when inhibitory self-shading applies. Nothing is deleted from the monotone, no-feedback, nitrogen-only-feedback, or thin-culture `tie` paths.

## What you will see

Nei risultati del fotobioreattore in Process, quando il modello usa una curva di luce con fotoinibizione e auto-ombreggiamento:
- Se esiste un ramo produttivo auto-ombreggiato, il solutore sceglie deterministicamente il ramo stabile positivo più alto e segnala eventuali rami alternativi, la coesistenza con il dilavamento (dipendenza dall'inoculo) e i limiti della ricerca.
- Il dilavamento (`washout`) viene dichiarato solo con ingresso nullo ($X_{\text{in}} = 0$) e un limite di esclusione difendibile; se non è possibile escludere rami produttivi stretti, il caso risulta `unresolved` con spiegazione esplicita invece di dichiarare un falso dilavamento.
- Nessun comportamento cambia per i modelli di luce monotoni, senza retroazione o con sola retroazione da azoto ($k_X = 0$).

## Code facts checked at `1ee35140`

- `backend/app/modules/bio_models/forms.py::light_monod`, `backend/app/modules/bio_models/forms.py::light_hill` are monotone non-decreasing in irradiance `I >= 0`, whereas `backend/app/modules/bio_models/forms.py::light_haldane`, `backend/app/modules/bio_models/forms.py::light_steele`, and `backend/app/modules/bio_models/forms.py::light_eilers_peeters_steady` are non-monotone (photoinhibitory at high `I`).
- `backend/app/modules/process_stack/pbr_unit.py::Growth._light_response` and `backend/app/modules/process_stack/pbr_unit.py::Growth._light_scalar` dispatch all five `light.*` forms; `Growth.light` applies `self.wall_transmittance` and averages over `backend/app/modules/bio_models/cylinder.py::response_average_tau` or `backend/app/modules/bio_models/slab.py::response_average_tau` (capped at `cylinder.TAU_MAX`), while `Growth.thin_net_growth` evaluates `self._light_scalar(par)` at `N = self.inlet[1]`.
- `backend/app/modules/process_stack/pbr_unit.py::solve_periodic` guards `x_in == 0.0 and tie` (`abs(lambda_h - dilution) <= TIE_REL * dilution`) with `_unresolved`, handles `no_feedback` (`q == 0.0 and growth.extinction == 0.0`) via `_linear_fixed_point` / `"washout"` / `_no_finite`, then returns `_Solution("washout", ...)` immediately whenever `x_in == 0.0 and lambda_h < dilution`, requires `f_low > 0.0` at `low = X_RESOLUTION` (when `x_in == 0.0`), and rejects any evaluation history failing `_sign_pattern_ok`.
- `backend/app/modules/process_stack/pbr_unit.py::_sign_pattern_ok` requires at most one sign change in `F(X_0)` from positive to negative.
- `backend/app/modules/process_stack/pbr_unit.py::_tau_cap` and `backend/app/modules/process_stack/pbr_unit.py::_optics_failure` enforce `PBR_OPTICS_OUT_OF_RANGE` at `cylinder.TAU_MAX`; `backend/app/modules/process_stack/pbr_unit.py::_Clock` enforces `WALL_CAP_S`.
- `backend/app/modules/process_stack/pbr_unit.py::evaluate_pbr` emits `PBR_WASHOUT` in `findings`, `CAVEATS` in `caveats`, `branch`, and `numerics` on the unit result.
- `frontend/src/components/process/pbrLogic.ts::branchExplanation`, `frontend/src/components/process/pbrLogic.ts::growthVersusDilution`, `frontend/src/components/process/PbrResults.tsx`, and `backend/app/modules/workspace_actions/service.py::_BRANCH_MEANING` explain `washout`, `productive`, and `Λ` vs `D` to users.

## Capability map entries touched

- `none` (modifies existing `process_stack` unit solver and existing Process PBR result presentation; adds no new backend module, route, or AI tool).

## Scope

In scope:
- Classify light forms in `backend/app/modules/process_stack/pbr_unit.py` into monotone (`light.monod`, `light.hill`) vs inhibitory (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`).
- Preserve exact existing behavior in `solve_periodic` for:
  - Thin-culture `tie` guard (`x_in == 0.0 and abs(lambda_h - dilution) <= TIE_REL * dilution` -> `PBR_BRANCH_UNRESOLVED`).
  - `no_feedback` ($q = 0$ and $k_X = 0$), including `_linear_fixed_point`, `"washout"`, and `PBR_NO_FINITE_PRODUCTIVE_STATE`.
  - Nitrogen-only feedback ($q > 0$ and $k_X = 0$), where irradiance is unattenuated by biomass and $F(X_0)$ remains monotone in nitrogen depletion.
  - Monotone light forms (`light.monod`, `light.hill`), including `x_in == 0.0 and lambda_h < dilution` -> `"washout"`, `_brent`, and `_sign_pattern_ok`.
- For inhibitory light forms with `extinction > 0`:
  - **Never washout on positive inlet**: when $X_{\text{in}} > 0$, `"washout"` is forbidden; `solve_periodic` must either certify a positive periodic branch (`"productive"`) or raise a typed `PbrFailure` (`PBR_BRANCH_UNRESOLVED`, `PBR_OPTICS_OUT_OF_RANGE`, `PBR_NO_FINITE_PRODUCTIVE_STATE`, or clock timeout).
  - **Bounded scan & exclusion-bound rule for `"washout"`**: remove the blind `x_in == 0.0 and lambda_h < dilution` washout return. Perform a deterministic, bounded scan over feasible biomass $X_0 \in [X_{\text{low}}, X_{\text{high}}]$ (bounded by `z_in / q` when $q > 0$, `_tau_cap(growth)` / doubling cap when $q = 0$, and `_Clock`). If the scan finds no productive lobe when $X_{\text{in}} = 0$, return `"washout"` **only** when a defensible exclusion bound proves that no productive periodic state can exist (for example, peak attainable daily net growth across all optical depths/irradiances is strictly below $D$). Otherwise, raise `PBR_BRANCH_UNRESOLVED` rather than claiming `"washout"` from a finite scan that could miss a narrow productive lobe.
  - **Deterministic branch selection**: when one or more stable positive roots ($+ \to -$ crossings) exist on the feasible domain, deterministically select and `certify` the **highest resolved stable positive branch** $X^* > 0$.
  - **Reporting alternatives and limits**: record on the solution/unit `numerics` (and surface to the user via `evaluate_pbr` `findings` and `caveats`) any alternative resolved/bracketed branches or coexistence (such as stable washout at $X = 0$ with an ignition threshold when $X_{\text{in}} = 0$ and $\Lambda < D$, or multiple stable positive branches when $X_{\text{in}} > 0$), plus the active domain/scan/optical/clock limits.
  - **User-facing wording**: update `frontend/src/components/process/pbrLogic.ts` (`branchExplanation`, `growthVersusDilution`), `frontend/src/components/process/PbrResults.tsx`, and `backend/app/modules/workspace_actions/service.py::_BRANCH_MEANING` so inhibitory self-shading results do not falsely claim that $\Lambda < D$ guarantees washout or that a productive periodic state is reachable from arbitrarily small inoculum.

Out of scope (binding non-goals):
- Changing `backend/app/modules/bio_models/forms.py` equations, adding new light forms, or altering `backend/app/modules/bio_models/cylinder.py` / `backend/app/modules/bio_models/slab.py` optics kernels.
- Dynamic ODE time-stepping (`backend/app/modules/process_stack/dynamic_engine.py`) or T2 ray-traced optics (`backend/app/modules/process_stack/optics_t2.py`).
- Database schema migrations or new API endpoints.
- Changing monotone (`light.monod`, `light.hill`), no-feedback, nitrogen-only-feedback ($k_X = 0$), or `tie` numerical tolerances or branch rules.

## Files likely touched

- `backend/app/modules/process_stack/pbr_unit.py`
- `backend/app/modules/workspace_actions/service.py`
- `frontend/src/components/process/pbrLogic.ts`
- `frontend/src/components/process/PbrResults.tsx`
- `backend/tests/test_pbr_inhibitory_washout_517.py`
- `frontend/tests/170-pbr-unit.mjs` (or a dedicated `.mjs` test in `frontend/tests/` registered in `frontend/package.json`)

## Design constraints

- Determinism: the bounded scan grid, exclusion-bound check, and highest-branch selection must be 100% deterministic across runs and respect `WALL_CAP_S` / `_Clock`.
- Honesty & bounds: never extrapolate beyond `_tau_cap(growth)` (`PBR_OPTICS_OUT_OF_RANGE`) or `z_in / q`; never claim `"washout"` without $X_{\text{in}} = 0$ and a defensible exclusion bound; never hide alternative branches or sub-grid/domain limits.
- Avoid unnecessary internal freezing: keep internal helper names, scan grid parameterization, and internal data structures flexible as long as the observable solver contract, typed `PbrFailure` codes, and reported `numerics`/`findings`/`caveats` invariants hold.
- Backwards compatibility: existing `test_pbr_unit_170.py`, `test_pbr_unit_170_science.py`, `test_reactor_growth_forms_313.py`, `test_flat_slab_pbr_cases.py`, and `test_tubular_pbr_walk_cases.py` must continue to pass without relaxing tolerances or assertions.
- Periodic certification (`certify`) remains unchanged: any returned productive `x_star` must still pass full 3-state `(X, N, O2)` periodicity, positivity, and $Z$-identity checks.

## Acceptance criteria

1. For an inhibitory light form (`light.haldane`, `light.steele`, `light.eilers_peeters_steady`) with $k_X > 0$, $X_{\text{in}} = 0$, and $\Lambda < D$ where self-shading sustains a productive periodic orbit, `solve_periodic` selects the highest resolved stable positive branch and `certify` certifies it (`branch == "productive"`, `x_star > 0`) instead of returning `"washout"` or raising `PBR_BRANCH_UNRESOLVED`.
2. For an inhibitory light form with $k_X > 0$, $X_{\text{in}} = 0$, and $\Lambda < D$:
   - `"washout"` (`x_star == 0.0`) is returned **only** when a defensible exclusion bound rules out any productive branch.
   - When a finite scan finds no productive lobe and no defensible exclusion bound rules out a narrow sub-grid lobe, `solve_periodic` raises `PBR_BRANCH_UNRESOLVED` (`unresolved`) rather than returning `"washout"`.
3. For an inhibitory light form with $X_{\text{in}} > 0$ (including multi-sign-change maps such as $+ \to - \to + \to -$), `solve_periodic` **never** returns `"washout"`; it deterministically selects and certifies the highest resolved stable positive branch (reporting alternatives and limits) or raises a clear typed `PbrFailure`.
4. Bounds are enforced: hitting `_Clock` / `WALL_CAP_S` or exceeding `_tau_cap(growth)` (`PBR_OPTICS_OUT_OF_RANGE`) fails cleanly with a typed `PbrFailure` rather than hanging, extrapolating, or misclassifying as `"washout"`.
5. All monotone (`light.monod`, `light.hill`), no-feedback ($q = 0, k_X = 0$), nitrogen-only-feedback ($q > 0, k_X = 0$), and thin-culture `tie` cases behave identically to the baseline.
6. `evaluate_pbr`, `workspace_actions/service.py`, and the Process PBR UI expose clear user-visible uncertainty, alternatives, and limits when inhibitory light + self-shading coexistence or unresolved scan limits apply.
7. Offline regression tests, `ruff`, backend tests, frontend build/tests, and an AI browser walk from `e2e/` covering the changed Process PBR UI pass with evidence attached.

## Required tests

- `backend/tests/test_pbr_inhibitory_washout_517.py` (offline, deterministic):
  - Coexistence case for `light.haldane`, `light.steele`, and `light.eilers_peeters_steady` with $X_{\text{in}} = 0$, $k_X > 0$, $\Lambda < D$: verify `solve_periodic` returns `"productive"` at the highest resolved stable positive branch, `certify` passes, and independent forward integration from $X_0 = x^*$ confirms periodicity while forward integration from $X_0 \ll X_{\text{crit}}$ decays to $0$.
  - True inhibitory washout with defensible exclusion bound ($X_{\text{in}} = 0$, $\Lambda < D$, dilution above peak attainable self-shaded growth): verify `"washout"`.
  - Narrow-lobe miss without exclusion bound ($X_{\text{in}} = 0$, finite scan misses a narrow productive lobe and no exclusion bound holds): verify `PBR_BRANCH_UNRESOLVED` (`unresolved`), never `"washout"`.
  - Clock and optical bound checks: verify `_Clock` deadline expiry and `_tau_cap(growth)` exceedance raise typed `PbrFailure` (`PBR_OPTICS_OUT_OF_RANGE` for optical cap) rather than returning `"washout"`.
  - Nonzero inlet ($X_{\text{in}} > 0$) multi-sign-change case: verify `"washout"` is never returned, highest resolved stable positive branch is selected and certified, and alternatives/limits are reported.
  - Regression parity checks for monotone (`light.monod`, `light.hill`), no-feedback ($q = 0, k_X = 0$), nitrogen-only-feedback ($q > 0, k_X = 0$), and thin-culture `tie` (`x_in == 0.0`).
  - `evaluate_pbr` user-visible uncertainty check: verify `findings`, `caveats`, and `numerics` report coexistence/inoculum uncertainty, alternatives, and limits.
- Frontend `.mjs` test update/addition covering the updated PBR branch/uncertainty explanation (`branchExplanation`, `growthVersusDilution`, `PbrResults.tsx`).
- AI browser walk in `e2e/` from a clean browser profile at `/` using visible controls only, verifying the Process PBR results view renders the updated branch/uncertainty/limits copy cleanly (with evidence directory attached at implementation time).

## Definition of done

Test gate green (see `AGENTS.md`), AI browser walk evidence attached for Process PBR UI changes, acceptance criteria met, spec status updated, summary written.
