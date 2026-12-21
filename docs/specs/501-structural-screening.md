# 501 — Closed-Form Structural Screening Before CalculiX (`STRUCTURAL-SCREENING-1`)

Status: ready
Depends on: 500
Per il maintainer: verifica strutturale analitica rapida pre-FEM (anello, spinta, flessione statica e onda, fatica) con controllo 10× FEM e limiti espliciti.

## Goal

After this slice, JarvisOS provides a fast, deterministic closed-form structural screening engine (`req-ca06f432`, directive `L20261220144920-a95f` D7) positioned as the fast pre-filter in the FEM block (Step 4c) and as the analytical back-of-envelope side of the 10× sanity check (`L20261220140818-0d59` item 2, Spec 499).

The screening domain is strictly restricted to **stationary, horizontal, fully submerged, uniform circular straight spans** in SI units (`m`, `Pa`, `kg/m³`, `N`, `N·m`). Given geometry, material (sourced from the Spec 500 Materials Library or passed explicitly), internal/external pressure with an explicit end condition, fluid fill, support span, and regular-wave loading parameters, the engine computes in milliseconds:
1. **Ring / hoop and external-pressure check:** Lamé differential-pressure hoop/radial stress, explicit pressure end-condition axial stress (`open_end` vs `closed_end`), and Roark elastic critical collapse pressure ($p_{cr}$) gated by thin-wall, long-span, and elastic-limit applicability checks.
2. **Weight and buoyancy balance:** structural dry mass, internal fluid mass, extra distributed mass, displaced water buoyancy force, net vertical distributed load, and buoyancy-to-weight ratio.
3. **Static beam bending:** Euler-Bernoulli maximum bending moment, bending stress, shear stress, and mid-span deflection for `simply_supported`, `fixed_fixed`, or `cantilever` spans.
4. **Regular-wave bending:** linear Airy regular design wave ($H$, $T$, water depth, submergence) propagating **normal to the member axis only**, with Morison validity gates ($D/\lambda \le 0.2$, linear-wave/depth regime, $KC$/$Re$, explicit $C_d$/$C_m$) and a **conservative absolute bound** on peak distributed wave load explicitly labelled as not a simultaneous physical peak or measured history.
5. **Static and cyclic (fatigue) utilisation:** combined von Mises static utilisation from explicit load combination ($\sigma_\theta$, $\sigma_r$, pressure + bending axial $\sigma_z$, shear $\tau$) against allowable yield ($\sigma_y / SF$), plus cyclic fatigue utilisation **only** when a sourced applicable material S-N curve, tensile/fatigue strength, and explicit load/cycle history are supplied (no generic fatigue defaults; otherwise `not_evaluated`). Any unsupported assumption or `not_evaluated` sub-check prevents an overall `"pass"`.
6. **10× FEM cross-check:** when a workspace-scoped persisted CalculiX static FEM `run_id` is referenced (no caller-supplied peak stress or match booleans), the engine looks up the stored run and deterministically compares actual input geometry, boundary/support conditions, load case, units (BLUECAD v0 `MPa` → `Pa`), stress measure (`von_mises`), and sample location against the screening case before flagging discrepancies exceeding 10× (`estimate_vs_calc` parity with Spec 499); missing metadata (including a global-only peak without sample location) or any mismatch reports `not_evaluated`.

Users run and edit all screening inputs directly in Design → Motion/Mechanics (`DesignMotionPanel.tsx`), and the assistant can run the exact same check via a Hermes read tool (`jarvis_structural_screening_read`), with every equation's assumptions, source references, units, and validity gates visible.

## Why

Directive `L20261220144920-a95f` D7 (`req-ca06f432`) requires a fast closed-form structural filter before spending minutes meshing and running CalculiX, and explicitly pairs it as the back-of-envelope side of the 10× check (`0d59` item 2). Running it inside the existing Motion/Mechanics stage obeys `req-40d31d8a` (place new engineering views inside an existing stage rather than adding top-level clutter) and `req-f75e488b` (reachable from both UI and AI tool).

## Removes or replaces

Adds `backend/app/modules/bluecad/structural_screening.py` and wires it into `bluecad/routes.py`, Hermes, and `DesignMotionPanel.tsx`. Replaces no existing CalculiX or FEM verification code; aligns with `bluecad/fem_verification_analytics.py::lame_open_end_bore_stresses` (converting between BLUECAD `mm`/`MPa` and SI `m`/`Pa`) and reads materials from the Spec 500 Materials Library once merged.

## What you will see

Nella scheda **Motion/Mechanics** di Design appare la sezione **Verifica strutturale rapida (pre-FEM)** per campate cilindriche circolari rettilinee, orizzontali, stazionarie e completamente immerse, dove puoi scegliere un materiale dalla libreria Materiali (o inserire proprietà personalizzate), impostare geometria, condizione di estremità in pressione, riempimento e onda regolare normale all'asse.
Jarvis mostra stato di anello, peso e spinta idrostatica, flessione statica e da onda regolare, utilizzo statico e ciclico (solo con curva S-N, resistenza e storia di carico dichiarate, altrimenti `not_evaluated`), e impedisce un esito complessivo `pass` se qualsiasi ipotesi o sottocontrollo non è validato.
Se colleghi un `run_id` CalculiX statico salvato nello stesso workspace (senza inserire manualmente picchi o flag di corrispondenza), Jarvis confronta deterministicamente geometria, vincoli, caso di carico, unità, misura von Mises e posizione di campionamento con il caso di screening e segnala automaticamente qualsiasi scostamento superiore a 10×; metadati mancanti (incluso un picco solo globale) o non corrispondenti restano `not_evaluated`.
Anche l'assistente in chat può eseguire la stessa verifica tramite strumento dedicato citando formule, unità e limiti di validità.

## Code facts checked at `7147fe0d`

- `backend/app/modules/bluecad/fem_verification_analytics.py::lame_open_end_bore_stresses` computes thick-cylinder Lamé bore stresses for open-end internal pressure in BLUECAD units (`mm`, `MPa`).
- `backend/app/modules/bluecad/fem_adapter.py::solve_static_analysis` runs static CalculiX (`ccx`) and returns summary stress/displacement metrics.
- `backend/app/modules/bluecad/fem_adapter_base.py` documents BLUECAD v0 FEM units (`mm`, `N`, `kg`, `MPa`; no implicit unit conversion).
- `backend/app/modules/bluecad/routes.py::router` mounts `/workspaces/{workspace_id}/bluecad/*` FastAPI routes.
- `backend/app/modules/bluecad/models.py::_AnalysisMaterial` defines the CalculiX static FEM material contract with actual fields `name`, `E`, `nu`, `rho`, `yield_strength`.
- `backend/app/modules/agents/hermes/verification.py::verify_answer` implements the deterministic 10× `estimate_vs_calc` discrepancy check.
- `frontend/src/pages/DesignMotionPanel.tsx::DesignMotionPanel` renders the Design → Motion/Mechanics stage panel.

## Capability map entries touched

- `backend/app/modules/bluecad` (`structural_screening.py` wired via `POST /workspaces/{workspace_id}/bluecad/structural-screening` consumed by `DesignMotionPanel.tsx` and Hermes `jarvis_structural_screening_read`):
  - `POST /workspaces/{workspace_id}/bluecad/structural-screening` (`wired`)
- `backend/app/modules/agents` (`hermes/structural_screening_tool.py`: `wired` via `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, `tool_disclosure.py`, `thread_service.py`).

## Scope

In scope:
1. **Deterministic closed-form engine (`backend/app/modules/bluecad/structural_screening.py`):**
   - Operates strictly in SI units (`m`, `Pa`, `kg/m³`, `N`, `N·m`), with explicit conversion at the BLUECAD v0 FEM boundary (`mm`, `N`, `kg`, `MPa`, and `_AnalysisMaterial` fields `name`, `E`, `nu`, `rho`, `yield_strength`).
   - Strict Pydantic input/output models (`extra="forbid"`):
     - Domain & Geometry: `member_orientation: Literal["horizontal"]`, `submergence_state: Literal["fully_submerged"]`, `motion_state: Literal["stationary"]`, `cross_section: Literal["circular_uniform"]`, `outer_diameter_m`, `wall_thickness_m`, `span_length_m`, `support_condition` (`"simply_supported" | "fixed_fixed" | "cantilever"`), `fill_fraction` (`0..1`), `internal_fluid_density_kg_m3`, `external_water_density_kg_m3`, `extra_distributed_mass_kg_m`.
     - Material: either `material_id` (+ `workspace_id`) resolved from the Spec 500 Materials Library (once merged) or explicit `youngs_modulus_pa`, `poisson_ratio`, `density_kg_m3`, `yield_strength_pa`, plus optional `ultimate_tensile_strength_pa` and optional sourced S-N curve (`sn_curve_source`, `sn_applicability`, `sn_slope_m` / `fatigue_strength_exponent_b`, `sn_reference_stress_pa`, `sn_reference_cycles`). No generic fatigue defaults are permitted.
     - Loads & Boundary Conditions: `internal_pressure_pa`, `external_pressure_pa`, `pressure_end_condition` (`"open_end" | "closed_end"`), `safety_factor_static` (default `1.5`), optional regular-wave inputs (`wave_height_m`, `wave_period_s`, `water_depth_m`, `submergence_depth_m`, `wave_incidence: Literal["normal"]`, `drag_coeff_cd`, `inertia_coeff_cm`), and optional explicit cyclic load history (`cyclic_stress_range_pa` or wave-derived range, `cyclic_mean_stress_pa`, `design_cycles`).
     - Optional FEM comparison: `fem_comparison` accepts **only** a workspace-scoped persisted FEM `run_id` (and optional `sample_location` selector when the stored run records multiple locations). Caller-supplied peak stress values and caller-supplied match booleans (`geometry_match`, `load_case_match`, `support_match`, `location_match`, etc.) are **forbidden** (`extra="forbid"` rejects them).
   - **Testable validity gates (fail-closed):** every sub-check encodes named, source-backed applicability inequalities for its engineering assumptions — ring thin-wall ($D/t$), long-span ($L/D$), and elastic-regime ($\sigma_\theta < \sigma_y$); slender-beam Euler-Bernoulli ($L/D$) and small-deflection ($\delta/L$); linear Airy wave (steepness $H/\lambda$, relative depth $d/\lambda$) and Morison ($D/\lambda \le 0.2$, $KC$, $Re$, explicit $C_d$/$C_m$); and S-N cycle/stress bounds. Each gate records `gate_name`, `evaluated_operands`, `operator` + `threshold`, `source` (published textbook/code citation), and `passed`. Absent limits, unknown operands, or violated inequalities fail closed (`not_evaluated`) and strictly forbid an overall `"pass"`; no empirical thresholds may be invented without a cited source.
   - Deterministic sub-checks, each returning numeric outputs (or `None` when unevaluated), governing formula citation, validity/assumption gates, and sub-verdict (`"pass" | "warning" | "fail" | "not_evaluated"`):
     - `ring`: Lamé differential-pressure hoop stress ($\sigma_\theta$) and radial stress ($\sigma_r$), explicit end-condition axial stress ($\sigma_z = 0$ for `open_end`; $\sigma_z = (p_i r_i^2 - p_o r_o^2)/(r_o^2 - r_i^2)$ for `closed_end`), and Roark elastic critical external collapse pressure ($p_{cr} = \frac{2 E}{1-\nu^2}(t/D)^3$) gated by thin-wall ($D/t$), long-span ($L/D$), and elastic-regime ($\sigma_\theta < \sigma_y$) applicability checks (noting ideal geometry without initial ovality/imperfections). Out-of-range or inelastic collapse regimes emit `not_evaluated`.
     - `weight_and_buoyancy`: dry weight per meter, internal fluid weight per meter, extra mass weight per meter, total weight per meter, displaced water buoyancy per meter, net vertical load per meter, buoyancy-to-weight ratio.
     - `static_bending`: second moment of area $I$, section modulus $Z$, max bending moment $M_{static}$, max bending stress $\sigma_{b,static}$, max shear stress $\tau_{max}$, max deflection $\delta_{max}$, deflection-to-span ratio $\delta/L$.
     - `wave_bending`: linear Airy regular design wave ($H$, $T$, water depth, submergence) normal to member axis only; validates Morison applicability ($D/\lambda \le 0.2$, linear-wave/depth regime, $KC$/$Re$, explicit $C_d$/$C_m$) or emits `not_evaluated`. Computes Morison drag and inertia amplitudes and reports peak distributed wave load $q_{wave,bound} = |q_{drag,max}| + |q_{inertia,max}|$, explicitly labelled as a **conservative absolute bound** (drag and inertia are 90° out of phase; **not** a simultaneous physical peak or measured site history), yielding $M_{wave,bound}$ and cyclic stress amplitude $\sigma_a$.
     - `utilisation`: explicit load combination of Lamé ($\sigma_\theta, \sigma_r$), pressure axial ($\sigma_z$), static + wave bending ($\sigma_b$), and shear ($\tau$) into von Mises stress $\sigma_{vM}$ at critical inner/outer wall extreme fibres for static utilisation $\eta_{static}$. Cyclic fatigue utilisation $\eta_{cyclic}$ (Basquin + Goodman mean-stress correction) runs **only** when sourced S-N curve, tensile/fatigue strength, and explicit load/cycle history are all provided; otherwise reports `not_evaluated` (`"manca il dato"`).
     - `overall_verdict`: `"pass" | "warning" | "fail" | "not_evaluated"` with recommendation (`proceed_to_fem` vs `revise_geometry_first` vs `resolve_unvalidated_assumptions`). **Rule:** any unsupported assumption or any required sub-check returning `not_evaluated` strictly forbids an overall `"pass"`.
     - `fem_x10_check`: looks up `run_id` in the workspace's persisted FEM runs (unknown or cross-workspace `run_id` fails closed as `not_evaluated`) and deterministically compares the stored run's actual input geometry, boundary/support conditions, load case, units (`mm`/`MPa` → SI), stress measure (`von_mises`), and sample location against the screening case. Missing metadata (including a global-only peak without sample location) or any mismatch returns `not_evaluated`. When all fields match, converts the persisted FEM peak `MPa` to `Pa` and defines:
       - Both `estimate == 0` and `fem == 0`: `ratio = 1.0`, `discrepancy_over_10x = False`.
       - Exactly one is `0` and the other `> 0`: `ratio = None` (unbounded), `discrepancy_over_10x = True`.
       - Both `> 0`: `ratio = max(fem / est, est / fem)`, `discrepancy_over_10x = (ratio > 10.0)` (exact `10.0` is `False`).
   - Zero silent fallbacks: rejects non-positive/non-finite dimensions, `2 * wall_thickness_m >= outer_diameter_m`, unsupported domain enums, or missing required material/wave/fatigue inputs without fabricating defaults.
2. **REST endpoint (`backend/app/modules/bluecad/routes.py`):**
   - `POST /workspaces/{workspace_id}/bluecad/structural-screening` accepting the strict screening input and returning the structured screening result.
3. **Hermes AI tool (`backend/app/modules/agents/hermes/structural_screening_tool.py`):**
   - `jarvis_structural_screening_read`: read-only deterministic tool invoking the exact same engine, wired through `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, `tool_disclosure.py`, and `thread_service.py`.
4. **Frontend UI (`frontend/src/pages/DesignMotionPanel.tsx` + `frontend/src/api/structuralScreening.ts`):**
   - Add a **Structural screening (pre-FEM)** panel section inside `DesignMotionPanel.tsx` with material picker (from Spec 500 Materials Library or manual override), geometry/pressure-end-condition/load/regular-wave/fatigue inputs, Run screening button, clear result cards for ring, weight/buoyancy, static bending, wave bending, static & cyclic utilisation, explicit `not_evaluated` / assumption-gate badges (showing operands, threshold, and cited source), optional workspace-scoped persisted CalculiX `run_id` selector (no free peak-stress or match-flag inputs) showing the 10× check badge, and equation/unit provenance.
   - Add static frontend `.mjs` test wired into `frontend/package.json` and an e2e browser walk `e2e/structural_screening_walk.mjs` proving reachability from `/` → Design → Motion/Mechanics → run screening.

Out of scope (binding non-goals):
- No CalculiX solver execution inside this screening endpoint (this is the fast analytical pre-filter before CalculiX).
- Non-circular, tapered/curved, partially submerged, inclined-wave, irregular/spectral-wave, or moving/dynamic-response members.
- No SQLite migration or new persistent database tables.
- No private project names, dimensions, or pack-specific geometry defaults.

## Files likely touched

- `backend/app/modules/bluecad/structural_screening.py` (new)
- `backend/app/modules/bluecad/routes.py`
- `backend/app/modules/agents/hermes/structural_screening_tool.py` (new)
- `backend/app/modules/agents/hermes/broker_mcp.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/app/modules/agents/hermes/worker_shim.py`
- `backend/app/modules/agents/hermes/provenance.py`
- `backend/app/modules/agents/hermes/tool_disclosure.py`
- `backend/app/modules/ai/thread_service.py`
- `frontend/src/api/structuralScreening.ts` (new)
- `frontend/src/pages/DesignMotionPanel.tsx`
- `frontend/tests/structural_screening.test.mjs` (new, added to `frontend/package.json`)
- `backend/tests/test_structural_screening_501.py` (new)
- `e2e/structural_screening_walk.mjs` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Design constraints

- **Risk: Medium** (pure deterministic analytical calculation + read-only REST & Hermes tool + UI section in existing `DesignMotionPanel.tsx`; no migration, no egress, no destructive mutations).
- **Published textbook formulas only:** Lamé thick-cylinder hoop/radial stress + explicit open/closed-end axial stress, Roark external-pressure buckling with applicability gates, Archimedes buoyancy, Euler-Bernoulli beam bending, linear Airy regular wave + Morison loading (normal incidence, conservative absolute bound), von Mises load combination + Goodman/Basquin fatigue (no generic defaults). Every sub-check must be verified against independent hand-calculated textbook benchmarks in unit tests.
- **SI vs FEM unit discipline:** screening operates strictly in SI (`m`, `Pa`, `kg/m³`, `N`, `N·m`); BLUECAD v0 FEM (`_AnalysisMaterial` fields `name`, `E`, `nu`, `rho`, `yield_strength`, and `MPa`/`mm`/`N` outputs) is converted explicitly at the interface.
- **UI reachability:** proven from `/` via visible controls in `e2e/structural_screening_walk.mjs` on a temporary data-root copy.

## Acceptance criteria

1. `structural_screening.py` restricts domain to stationary, horizontal, fully submerged, uniform circular straight spans, reproduces analytical textbook benchmarks within `1e-6` relative tolerance for ring hoop/radial/end-condition axial stress & gated $p_{cr}$, weight/buoyancy, Euler-Bernoulli bending/deflection, regular normal-wave Morison conservative absolute bound, and combined von Mises static utilisation.
2. Every engineering assumption (ring thin-wall $D/t$, long-span $L/D$, elastic $\sigma_\theta < \sigma_y$; slender-beam $L/D$ and small-deflection $\delta/L$; Airy steepness/depth and Morison $D/\lambda \le 0.2$, $KC$, $Re$; S-N bounds) is enforced by a named, source-backed applicability inequality recording `evaluated_operands`, `threshold`, and `source`. Boundary violation, absent limits, or unknowns fail closed (`not_evaluated`) and strictly prevent an overall `"pass"`.
3. Material lookup by `material_id` reads from the Spec 500 Materials Library (without fabricating missing mechanical or fatigue properties) and converts explicitly between SI screening units and BLUECAD v0 `_AnalysisMaterial` (`name`, `E`, `nu`, `rho`, `yield_strength`) / `MPa` FEM units.
4. `fem_x10_check` accepts only a workspace-scoped persisted FEM `run_id` (rejecting caller-supplied peak stress or match-boolean fields), deterministically compares persisted input geometry, boundaries, load case, units, stress measure (`von_mises`), and sample location to the screening case, marks missing metadata (including global-only peaks) or mismatches `not_evaluated`, handles `0` inputs deterministically (`0` vs `0` → `False`; `0` vs `>0` → `True`), and flags `discrepancy_over_10x=True` strictly when `ratio > 10.0` (exact `10.0` → `False`).
5. `POST /workspaces/{workspace_id}/bluecad/structural-screening` and Hermes `jarvis_structural_screening_read` return identical deterministic results and reject invalid geometry (`2*t >= D`, non-positive/non-finite inputs, unsupported domain literals).
6. Design → Motion/Mechanics (`DesignMotionPanel.tsx`) exposes all screening inputs and displays all sub-checks, `not_evaluated` / assumption gates, overall verdict, and provenance-matched 10× FEM check badge, proven reachable from `/` by `e2e/structural_screening_walk.mjs`.
   Known limit of this slice: BLUECAD v0 FEM decks apply bore pressure only (no gravity, no end caps), so the check matches only open-end, zero-external-pressure, zero-net-line-load cases with fixed ends, and the current `tube_run` exposes no bore-surface port; on genuine runs it therefore reports `not_evaluated` with its reason until the follow-on in `docs/FUTURE_IMPROVEMENTS.md` (F43).
7. `gen_modules.py` reports all new routes and modules `wired` (zero orphans), and backend tests, frontend build, ruff, mypy ratchet, and CI pass.

## Required tests

- `backend/tests/test_structural_screening_501.py`: textbook analytical verification for all sub-checks (`open_end` vs `closed_end`, combined von Mises), validity-gate boundary tests (**just inside**, **on**, and **just outside** each source-backed inequality for thin/long/elastic ring, slender beam, Airy, Morison, and S-N bounds) plus fail-closed tests for absent limits/unknowns and no-overall-pass enforcement, regular normal-wave conservative bound labelling, `fem_x10_check` positive matched persisted-run fixture plus negative tests for forged match flags / free peak inputs (rejected), unrelated or cross-workspace runs, and missing metadata (including global-only peak → `not_evaluated`), zero and exact-`10.0` edge cases, SI↔`MPa` unit conversion, invalid input rejection, Materials Library integration, REST API, and Hermes tool dispatch.
- `frontend/tests/structural_screening.test.mjs` registered in `frontend/package.json` `build` script.
- `e2e/structural_screening_walk.mjs` executed against the built frontend and real backend on a temp data-root copy.

## Definition of done

Spec 500 is merged, all acceptance criteria and tests pass, `e2e/structural_screening_walk.mjs` passes on exact head, CI is green, coordinator severe review returns GO, `docs/specs/STATUS.md` is updated (`ready` -> `merged`), and `req-ca06f432` is closed with proof in the commitment register.
