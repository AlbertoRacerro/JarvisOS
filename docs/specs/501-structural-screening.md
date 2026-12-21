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
6. **10× FEM cross-check:** when a CalculiX static FEM peak von Mises stress (converted from BLUECAD v0 `MPa` to `Pa`) is supplied **with matching run provenance** (static geometry, load case, support condition, stress measure, and comparable location), deterministically flags discrepancies exceeding 10× (`estimate_vs_calc` parity with Spec 499); unmatched global peaks report `not_evaluated`.

Users run and edit all screening inputs directly in Design → Motion/Mechanics (`DesignMotionPanel.tsx`), and the assistant can run the exact same check via a Hermes read tool (`jarvis_structural_screening_read`), with every equation's assumptions, source references, units, and validity gates visible.

## Why

Directive `L20261220144920-a95f` D7 (`req-ca06f432`) requires a fast closed-form structural filter before spending minutes meshing and running CalculiX, and explicitly pairs it as the back-of-envelope side of the 10× check (`0d59` item 2). Running it inside the existing Motion/Mechanics stage obeys `req-40d31d8a` (place new engineering views inside an existing stage rather than adding top-level clutter) and `req-f75e488b` (reachable from both UI and AI tool).

## Removes or replaces

Adds `backend/app/modules/bluecad/structural_screening.py` and wires it into `bluecad/routes.py`, Hermes, and `DesignMotionPanel.tsx`. Replaces no existing CalculiX or FEM verification code; aligns with `bluecad/fem_verification_analytics.py::lame_open_end_bore_stresses` (converting between BLUECAD `mm`/`MPa` and SI `m`/`Pa`) and reads materials from the Spec 500 Materials Library once merged.

## What you will see

Nella scheda **Motion/Mechanics** di Design appare la sezione **Verifica strutturale rapida (pre-FEM)** per campate cilindriche circolari rettilinee, orizzontali, stazionarie e completamente immerse, dove puoi scegliere un materiale dalla libreria Materiali (o inserire proprietà personalizzate), impostare geometria, condizione di estremità in pressione, riempimento e onda regolare normale all'asse.
Jarvis mostra stato di anello, peso e spinta idrostatica, flessione statica e da onda regolare, utilizzo statico e ciclico (solo con curva S-N, resistenza e storia di carico dichiarate, altrimenti `not_evaluated`), e impedisce un esito complessivo `pass` se qualsiasi ipotesi o sottocontrollo non è validato.
Se colleghi una tensione di picco CalculiX con provenienza statica corrispondente (geometria, carico, vincolo, misura von Mises e posizione), Jarvis segnala automaticamente qualsiasi scostamento superiore a 10× rispetto alla stima analitica; un picco globale non abbinato resta `not_evaluated`.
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
     - Optional FEM comparison: `fem_comparison` object carrying `calculix_peak_von_mises_mpa: float` (or `_pa`) plus required matching provenance (`run_id`, `geometry_match: bool`, `load_case_match: bool`, `support_match: bool`, `stress_measure: Literal["von_mises"]`, `location_match: bool`).
   - Deterministic sub-checks, each returning numeric outputs (or `None` when unevaluated), governing formula citation, validity/assumption gates, and sub-verdict (`"pass" | "warning" | "fail" | "not_evaluated"`):
     - `ring`: Lamé differential-pressure hoop stress ($\sigma_\theta$) and radial stress ($\sigma_r$), explicit end-condition axial stress ($\sigma_z = 0$ for `open_end`; $\sigma_z = (p_i r_i^2 - p_o r_o^2)/(r_o^2 - r_i^2)$ for `closed_end`), and Roark elastic critical external collapse pressure ($p_{cr} = \frac{2 E}{1-\nu^2}(t/D)^3$) gated by thin-wall ($D/t$), long-span ($L/D$), and elastic-regime ($\sigma_\theta < \sigma_y$) applicability checks (noting ideal geometry without initial ovality/imperfections). Out-of-range or inelastic collapse regimes emit `not_evaluated`.
     - `weight_and_buoyancy`: dry weight per meter, internal fluid weight per meter, extra mass weight per meter, total weight per meter, displaced water buoyancy per meter, net vertical load per meter, buoyancy-to-weight ratio.
     - `static_bending`: second moment of area $I$, section modulus $Z$, max bending moment $M_{static}$, max bending stress $\sigma_{b,static}$, max shear stress $\tau_{max}$, max deflection $\delta_{max}$, deflection-to-span ratio $\delta/L$.
     - `wave_bending`: linear Airy regular design wave ($H$, $T$, water depth, submergence) normal to member axis only; validates Morison applicability ($D/\lambda \le 0.2$, linear-wave/depth regime, $KC$/$Re$, explicit $C_d$/$C_m$) or emits `not_evaluated`. Computes Morison drag and inertia amplitudes and reports peak distributed wave load $q_{wave,bound} = |q_{drag,max}| + |q_{inertia,max}|$, explicitly labelled as a **conservative absolute bound** (drag and inertia are 90° out of phase; **not** a simultaneous physical peak or measured site history), yielding $M_{wave,bound}$ and cyclic stress amplitude $\sigma_a$.
     - `utilisation`: explicit load combination of Lamé ($\sigma_\theta, \sigma_r$), pressure axial ($\sigma_z$), static + wave bending ($\sigma_b$), and shear ($\tau$) into von Mises stress $\sigma_{vM}$ at critical inner/outer wall extreme fibres for static utilisation $\eta_{static}$. Cyclic fatigue utilisation $\eta_{cyclic}$ (Basquin + Goodman mean-stress correction) runs **only** when sourced S-N curve, tensile/fatigue strength, and explicit load/cycle history are all provided; otherwise reports `not_evaluated` (`"manca il dato"`).
     - `overall_verdict`: `"pass" | "warning" | "fail" | "not_evaluated"` with recommendation (`proceed_to_fem` vs `revise_geometry_first` vs `resolve_unvalidated_assumptions`). **Rule:** any unsupported assumption or any required sub-check returning `not_evaluated` strictly forbids an overall `"pass"`.
     - `fem_x10_check`: runs **only** when `fem_comparison` has complete matching provenance (`geometry_match`, `load_case_match`, `support_match`, `stress_measure="von_mises"`, `location_match`); an unmatched global FEM peak returns `not_evaluated`. When matched, converts FEM `MPa` to `Pa` and defines:
       - Both `estimate == 0` and `fem == 0`: `ratio = 1.0`, `discrepancy_over_10x = False`.
       - Exactly one is `0` and the other `> 0`: `ratio = None` (unbounded), `discrepancy_over_10x = True`.
       - Both `> 0`: `ratio = max(fem / est, est / fem)`, `discrepancy_over_10x = (ratio > 10.0)` (exact `10.0` is `False`).
   - Zero silent fallbacks: rejects non-positive/non-finite dimensions, `2 * wall_thickness_m >= outer_diameter_m`, unsupported domain enums, or missing required material/wave/fatigue inputs without fabricating defaults.
2. **REST endpoint (`backend/app/modules/bluecad/routes.py`):**
   - `POST /workspaces/{workspace_id}/bluecad/structural-screening` accepting the strict screening input and returning the structured screening result.
3. **Hermes AI tool (`backend/app/modules/agents/hermes/structural_screening_tool.py`):**
   - `jarvis_structural_screening_read`: read-only deterministic tool invoking the exact same engine, wired through `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, `tool_disclosure.py`, and `thread_service.py`.
4. **Frontend UI (`frontend/src/pages/DesignMotionPanel.tsx` + `frontend/src/api/structuralScreening.ts`):**
   - Add a **Structural screening (pre-FEM)** panel section inside `DesignMotionPanel.tsx` with material picker (from Spec 500 Materials Library or manual override), geometry/pressure-end-condition/load/regular-wave/fatigue inputs, Run screening button, clear result cards for ring, weight/buoyancy, static bending, wave bending, static & cyclic utilisation, explicit `not_evaluated` / assumption-gate badges, optional provenance-matched CalculiX peak stress field (`MPa`) showing the 10× check badge, and equation/unit provenance.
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
2. Unsupported assumptions (out-of-range $D/t$, short-span $L/D$, inelastic $p_{cr}$, Morison/Airy gate violation, missing sourced S-N curve/strength/load history) emit `not_evaluated` and strictly prevent an overall `"pass"`.
3. Material lookup by `material_id` reads from the Spec 500 Materials Library (without fabricating missing mechanical or fatigue properties) and converts explicitly between SI screening units and BLUECAD v0 `_AnalysisMaterial` (`name`, `E`, `nu`, `rho`, `yield_strength`) / `MPa` FEM units.
4. `fem_x10_check` compares only provenance-matched static FEM von Mises peak stress (marking unmatched global peaks `not_evaluated`), handles `0` inputs deterministically (`0` vs `0` → `False`; `0` vs `>0` → `True`), and flags `discrepancy_over_10x=True` strictly when `ratio > 10.0` (exact `10.0` → `False`).
5. `POST /workspaces/{workspace_id}/bluecad/structural-screening` and Hermes `jarvis_structural_screening_read` return identical deterministic results and reject invalid geometry (`2*t >= D`, non-positive/non-finite inputs, unsupported domain literals).
6. Design → Motion/Mechanics (`DesignMotionPanel.tsx`) exposes all screening inputs and displays all sub-checks, `not_evaluated` / assumption gates, overall verdict, and provenance-matched 10× FEM check badge, proven reachable from `/` by `e2e/structural_screening_walk.mjs`.
7. `gen_modules.py` reports all new routes and modules `wired` (zero orphans), and backend tests, frontend build, ruff, mypy ratchet, and CI pass.

## Required tests

- `backend/tests/test_structural_screening_501.py`: textbook analytical verification for all sub-checks (`open_end` vs `closed_end`, combined von Mises), validity-gate `not_evaluated` & no-overall-pass enforcement (inelastic/thick/short $p_{cr}$, Morison $D/\lambda$ gate, missing fatigue S-N/history with zero generic defaults), regular normal-wave conservative bound labelling, `fem_x10_check` provenance matching, unmatched-peak `not_evaluated`, zero and exact-`10.0` edge cases, SI↔`MPa` unit conversion, invalid input rejection, Materials Library integration, REST API, and Hermes tool dispatch.
- `frontend/tests/structural_screening.test.mjs` registered in `frontend/package.json` `build` script.
- `e2e/structural_screening_walk.mjs` executed against the built frontend and real backend on a temp data-root copy.

## Definition of done

Spec 500 is merged, all acceptance criteria and tests pass, `e2e/structural_screening_walk.mjs` passes on exact head, CI is green, coordinator severe review returns GO, `docs/specs/STATUS.md` is updated (`ready` -> `merged`), and `req-ca06f432` is closed with proof in the commitment register.
