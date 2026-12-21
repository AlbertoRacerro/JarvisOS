# 501 — Closed-Form Structural Screening Before CalculiX (`STRUCTURAL-SCREENING-1`)

Status: ready
Depends on: 500
Per il maintainer: verifica strutturale analitica rapida prima di CalculiX (anello, spinta, flessione statica e da onda, fatica) con controllo 10× FEM.

## Goal

After this slice, JarvisOS provides a fast, deterministic closed-form structural screening engine (`req-ca06f432`, directive `L20261220144920-a95f` D7) positioned as the first fast filter in the FEM block (Step 4c) and as the analytical back-of-envelope side of the 10× sanity check (`L20261220140818-0d59` item 2, Spec 499). Given a tubular/cylindrical structural member's geometry, material (read directly from the Spec 500 Materials Library or passed explicitly), internal/external pressure, fluid fill, support span, and wave loading parameters, the engine computes in milliseconds:
1. **Ring / hoop and external-pressure check:** thin/thick-wall Lamé hoop stress from internal/external differential pressure and Roark elastic critical collapse pressure ($p_{cr}$).
2. **Weight and buoyancy balance:** structural dry mass, internal fluid mass, ballast/added mass, displaced water buoyancy force, net vertical distributed load, and buoyancy margin.
3. **Static beam bending:** Euler-Bernoulli maximum bending moment, bending stress, shear stress, and mid-span deflection for simply-supported, fixed-fixed, or cantilever spans.
4. **Wave bending:** Morison drag + inertia peak distributed wave load from significant wave height $H$, period $T$, water depth/submergence, and $C_d$/$C_m$ coefficients, yielding peak wave bending moment and cyclic stress amplitude $\sigma_a$.
5. **Static and cyclic (fatigue) utilisation:** combined von Mises static utilisation against allowable yield ($\sigma_y / SF$) and S-N (Basquin + Goodman mean-stress correction) cyclic utilisation for a declared design cycle count $N$, emitting a clear `pass` / `warning` / `fail` fast-filter verdict.
6. **10× FEM cross-check:** when a CalculiX static FEM peak stress is supplied alongside the screening result, deterministically flags any discrepancy exceeding 10× (`estimate_vs_calc` parity with Spec 499).

Users run and edit all screening inputs directly in Design → Motion/Mechanics (`DesignMotionPanel.tsx`), and the assistant can run the exact same check via a Hermes read tool (`jarvis_structural_screening_read`), with every equation's assumptions, source references, and limits visible.

## Why

Directive `L20261220144920-a95f` D7 (`req-ca06f432`) requires a fast closed-form structural filter before spending minutes meshing and running CalculiX, and explicitly pairs it as the back-of-envelope side of the 10× check (`0d59` item 2). Running it inside the existing Motion/Mechanics stage obeys `req-40d31d8a` (place new engineering views inside an existing stage rather than adding top-level clutter) and `req-f75e488b` (reachable from both UI and AI tool).

## Removes or replaces

Adds `backend/app/modules/bluecad/structural_screening.py` and wires it into `bluecad/routes.py`, Hermes, and `DesignMotionPanel.tsx`. Replaces no existing CalculiX or FEM verification code; reuses `bluecad/fem_verification_analytics.py::lame_open_end_bore_stresses` where applicable and reads materials from Spec 500's `backend/app/modules/materials/service.py`.

## What you will see

Nella scheda **Motion/Mechanics** di Design appare la sezione **Verifica strutturale rapida (pre-FEM)** dove puoi scegliere un materiale dalla libreria Materiali (o inserire proprietà personalizzate), impostare diametro, spessore, luce, riempimento e onda, e ottenere in un istante: stato di anello, peso e spinta idrostatica, flessione statica e da onda, utilizzo statico e ciclico (fatica) e un verdetto chiaro prima di lanciare CalculiX.
Se inserisci o colleghi una tensione di picco CalculiX, Jarvis segnala automaticamente qualsiasi scostamento superiore a 10× rispetto alla stima analitica.
Anche l'assistente in chat può eseguire la stessa verifica tramite strumento dedicato citando formule e limiti di validità.

## Code facts checked at `6147583c`

- `backend/app/modules/bluecad/fem_verification_analytics.py::lame_open_end_bore_stresses` computes thick-cylinder Lamé bore stresses for closed-form FEM benchmarks.
- `backend/app/modules/bluecad/fem_adapter.py::solve_static_analysis` runs static CalculiX (`ccx`) and returns summary stress/displacement metrics.
- `backend/app/modules/bluecad/routes.py` mounts `/bluecad/*` FastAPI routes.
- `backend/app/modules/agents/hermes/verification.py::verify_answer` implements the deterministic 10× `estimate_vs_calc` discrepancy check (merged in #634).
- `frontend/src/pages/DesignMotionPanel.tsx::DesignMotionPanel` renders the Design → Motion/Mechanics stage panel.
- `backend/app/modules/bluecad/models.py::_AnalysisMaterial` defines the CalculiX static FEM material contract (`name`, `youngs_modulus_pa`, `poisson_ratio`, `density_kg_m3`, `yield_strength_pa`) that Spec 500 (`docs/specs/500-materials-library.md`, dependency) adapts from the Materials Library.

## Capability map entries touched

- `backend/app/modules/bluecad` (`structural_screening.py` wired via `POST /bluecad/structural-screening` consumed by `DesignMotionPanel.tsx` and Hermes `jarvis_structural_screening_read`):
  - `POST /bluecad/structural-screening` (`wired`)
- `backend/app/modules/agents` (`hermes/structural_screening_tool.py`: `wired` via `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, `tool_disclosure.py`, `thread_service.py`).

## Scope

In scope:
1. **Deterministic closed-form engine (`backend/app/modules/bluecad/structural_screening.py`):**
   - Strict Pydantic input/output models (`extra="forbid"`):
     - Geometry: `outer_diameter_m`, `wall_thickness_m`, `span_length_m`, `support_condition` (`"simply_supported" | "fixed_fixed" | "cantilever"`), `fill_fraction` (`0..1`), `internal_fluid_density_kg_m3`, `external_water_density_kg_m3`, `extra_distributed_mass_kg_m`.
     - Material: either `material_id` (+ `workspace_id`) resolved from Spec 500's Materials Library (`to_calculix_material`) or explicit `youngs_modulus_pa`, `poisson_ratio`, `density_kg_m3`, `yield_strength_pa`, `ultimate_tensile_strength_pa` (optional, defaults to explicit missing-fatigue note if absent), plus S-N parameters (`fatigue_strength_exponent_b`, `endurance_limit_ratio` with textbook defaults clearly labelled as defaults).
     - Loads: `internal_pressure_pa`, `external_pressure_pa`, `wave_height_m`, `wave_period_s`, `water_depth_m`, `submergence_depth_m`, `drag_coeff_cd`, `inertia_coeff_cm`, `safety_factor_static` (default `1.5`), `design_cycles` (default `1e6`).
     - Optional FEM comparison: `calculix_peak_von_mises_pa: float | None`.
   - Deterministic sub-checks, each returning numeric outputs, governing formula citation, validity/assumption notes, and sub-verdict (`"pass" | "warning" | "fail"`):
     - `ring`: Lamé hoop stress ($\sigma_\theta$), radial stress, external-pressure critical buckling pressure ($p_{cr} = \frac{2 E}{1-\nu^2}(t/D)^3$ for long thin-wall cylinder, with $D/t$ applicability check), ring utilisation.
     - `weight_and_buoyancy`: dry weight per meter, internal fluid weight per meter, total weight per meter, displaced water buoyancy per meter, net vertical load per meter, buoyancy-to-weight ratio.
     - `static_bending`: second moment of area $I$, section modulus $Z$, max bending moment $M_{static}$, max bending stress $\sigma_{b,static}$, max deflection $\delta_{max}$, deflection-to-span ratio $\delta/L$.
     - `wave_bending`: linear Airy wave peak horizontal velocity & acceleration at submergence depth, Morison drag + inertia peak distributed load $q_{wave}$, peak wave bending moment $M_{wave}$, cyclic bending stress amplitude $\sigma_a$.
     - `utilisation`: combined von Mises static stress & static utilisation $\eta_{static}$, Goodman-corrected cyclic fatigue utilisation $\eta_{cyclic}$ (explicitly reporting `"manca il dato"` / `not_evaluated` if tensile/fatigue strength is absent), overall fast-filter verdict (`"pass" | "warning" | "fail"`) and plain recommendation (`proceed_to_fem` vs `revise_geometry_first`).
     - `fem_x10_check`: when `calculix_peak_von_mises_pa` is supplied, computes ratio `max(fem/est, est/fem)` and flags `discrepancy_over_10x: bool` with a clear explanation if `> 10.0`.
   - Zero silent fallbacks: rejects non-positive/non-finite dimensions, `2 * wall_thickness_m >= outer_diameter_m`, or missing required material fields with explicit validation errors.
2. **REST endpoint (`backend/app/modules/bluecad/routes.py`):**
   - `POST /bluecad/structural-screening` accepting the strict screening input and returning the structured screening result.
3. **Hermes AI tool (`backend/app/modules/agents/hermes/structural_screening_tool.py`):**
   - `jarvis_structural_screening_read`: read-only deterministic tool invoking the exact same engine, wired through `broker_mcp.py`, `supervisor.py`, `worker_shim.py`, `provenance.py`, `tool_disclosure.py`, and `thread_service.py`.
4. **Frontend UI (`frontend/src/pages/DesignMotionPanel.tsx` + `frontend/src/api/structuralScreening.ts`):**
   - Add a **Structural screening (pre-FEM)** panel section inside `DesignMotionPanel.tsx` with material picker (from Spec 500 `listWorkspaceMaterials` or manual override), geometry/load inputs, Run screening button, clear result cards for ring, weight/buoyancy, static bending, wave bending, static & cyclic utilisation, optional CalculiX peak stress field showing the 10× check badge, and equation/assumption provenance.
   - Add static frontend `.mjs` test wired into `frontend/package.json` and an e2e browser walk `e2e/structural_screening_walk.mjs` proving reachability from `/` → Design → Motion/Mechanics → run screening.

Out of scope (binding non-goals):
- No CalculiX solver execution inside this screening endpoint (this is the fast analytical pre-filter before CalculiX).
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
- **Published textbook formulas only:** Lamé thick-cylinder hoop stress, Roark external-pressure buckling, Archimedes buoyancy, Euler-Bernoulli beam bending, linear Airy + Morison wave loading, von Mises + Goodman/Basquin fatigue. Every sub-check must be verified against independent hand-calculated textbook benchmarks in unit tests.
- **UI reachability:** proven from `/` via visible controls in `e2e/structural_screening_walk.mjs` on a temporary data-root copy.

## Acceptance criteria

1. `structural_screening.py` reproduces analytical textbook benchmarks within 1e-6 relative tolerance for ring hoop stress & external collapse pressure, weight/buoyancy balance, Euler-Bernoulli simply-supported/fixed/cantilever bending & deflection, Morison wave load & stress amplitude, and static/cyclic utilisation.
2. Material lookup by `material_id` reads directly from Spec 500's Materials Library and reports missing required mechanical properties explicitly without fabricating values.
3. Optional `calculix_peak_von_mises_pa` triggers `discrepancy_over_10x=True` when the analytical estimate and FEM peak stress differ by more than 10×, and `False` otherwise.
4. `POST /bluecad/structural-screening` and Hermes `jarvis_structural_screening_read` return identical deterministic results and reject invalid geometry (`2*t >= D`, non-positive dimensions, non-finite inputs).
5. Design → Motion/Mechanics (`DesignMotionPanel.tsx`) exposes all screening inputs and displays all 5 sub-checks, overall verdict, and 10× FEM check badge, proven reachable from `/` by `e2e/structural_screening_walk.mjs`.
6. `gen_modules.py` reports all new routes and modules `wired` (zero orphans), and backend tests, frontend build, ruff, mypy ratchet, and CI pass.

## Required tests

- `backend/tests/test_structural_screening_501.py`: textbook analytical verification for all 5 sub-checks, support conditions, invalid input rejection, Materials Library integration & missing-property error, 10× FEM discrepancy flag, REST API, and Hermes tool dispatch.
- `frontend/tests/structural_screening.test.mjs` registered in `frontend/package.json` `build` script.
- `e2e/structural_screening_walk.mjs` executed against the built frontend and real backend on a temp data-root copy.

## Definition of done

Spec 500 is merged, all acceptance criteria and tests pass, `e2e/structural_screening_walk.mjs` passes on exact head, CI is green, coordinator severe review returns GO, `docs/specs/STATUS.md` is updated (`ready` -> `merged`), and `req-ca06f432` is closed with proof in the commitment register.
