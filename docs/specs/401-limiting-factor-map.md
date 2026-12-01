# 401 — LIMITING-FACTOR-MAP-1

Status: in_review
Depends on: none

## Goal

For any succeeded dynamic photobioreactor run, Jarvis computes a deterministic, strictly read-only limiting-factor map
over time for every `PhotobioreactorT1` unit using the exact growth terms of the dynamic solver (light, temperature,
nitrogen, and CO2 when `carbon_mode="state"`), so the engineer and Hermes start "why is growth slow?" from computed
factors rather than guesses.

## Why

Directive L20261127191802-5834, item 17 (Limiting-factor map: at each position or time, which term of the growth model
limits — light, CO2, temperature, nutrients, O2 inhibition — so "why is growth slow" starts from a computed map, not a
guess). Directly supports comparing prototype variants in the design loop without GPU usage.

### Reuse check (invariants 1 and 3)

- `backend/app/modules/process_stack/pbr_unit.py::Growth` (`light`, `thermal`, `rates_at`),
  `backend/app/modules/photobioreactor/pbr_core.py::nitrogen_factor`,
  and `backend/app/modules/bio_models/slab.py::wall_transmission_factor` already implement the exact biological growth
  factors used during integration. The limiting-factor map calls these directly; no duplicated rate formulas.
- `backend/app/modules/process_stack/dynamic_engine.py::_growth_for_unit`, `_optics_index`, and `_unit_type` already
  reconstruct each unit's `Growth` instance and T2 optics handoff index from the persisted `input.json` snapshot.
- `backend/app/modules/process_stack/dynamic_jobs.py::read_full_channels`, `read_manifest`, `read_start_epoch`, and
  `status` already verify digests and read `series.npz`, `manifest.json`, and `input.json` for a succeeded run.
- `backend/app/modules/process_stack/dynamic_routes.py` already hosts read-only dynamic run diagnostics
  (`residual_analysis_route` from spec 396, `discriminate` from spec 397), and `frontend/src/components/dynamic/RunResultsView.tsx`
  already renders their collapsed `<details>` sections.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` already exposes read-only engineering
  diagnostic views (`evidence_distance`, `version_similarity`, `version_pareto`) under the cloud IP boundary.
- External: decomposing Jarvis's own multiplicative `Growth` factors over its `series.npz` output is pure NumPy/Python
  over internal physics models; no external library applies.

## Code facts checked at `6efe390f`

- `backend/app/modules/process_stack/pbr_unit.py::Growth` defines `light(self, par, biomass, diffuse_fraction=None)`,
  `thermal(self, temperature)`, and `rates_at(self, par, temperature, biomass, nitrogen, diffuse_fraction=None)`;
  `backend/app/modules/photobioreactor/pbr_core.py::nitrogen_factor` computes `N / (K_N + N)`.
- `backend/app/modules/bio_models/slab.py::wall_transmission_factor` computes time-dependent wall/fouling transmittance.
- `backend/app/modules/process_stack/dynamic_engine.py::_growth_for_unit` reconstructs `Growth` from an `input.json` unit
  dict; `backend/app/modules/process_stack/dynamic_engine.py::_unit_type` distinguishes `"PhotobioreactorT1"` from dark
  `"HoldupTank"` units; `backend/app/modules/process_stack/dynamic_engine.py::_optics_index` resolves the T2 optics
  interval index for elapsed time.
- `backend/app/modules/process_stack/dynamic_jobs.py::read_full_channels` reads digest-verified `series.npz` channels;
  `backend/app/modules/process_stack/dynamic_jobs.py::read_start_epoch` reads `input.json` from the verified job dir.
- `backend/app/modules/process_stack/dynamic_routes.py::residual_analysis_route` and `discriminate` are the existing
  dynamic diagnostic endpoints under `/workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` registers read-only views for
  `jarvis_knowledge_read`.
- `frontend/src/components/dynamic/RunResultsView.tsx` renders `<ResidualSection />` and `<DiscriminatingSection />`
  inside the succeeded dynamic run results panel.

## Scope

In scope:
- Read-only helper `read_input(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]` in
  `backend/app/modules/process_stack/dynamic_jobs.py` returning the persisted `input.json` of a verified succeeded run
  (raising `DynamicJobError("RUN_NOT_SUCCEEDED", ..., 409)` if the run is not succeeded).
- New pure module `backend/app/modules/process_stack/limiting_factors.py`:
  - `analyse_run(snapshot_payload: dict[str, Any], series: dict[str, np.ndarray], *, max_points: int = 240) -> dict[str, Any]`:
    - Iterates over `snapshot_payload["units"]`. Non-`PhotobioreactorT1` units (such as `HoldupTank`) are recorded in
      `skipped_units` as `{"tag": tag, "unit_type": unit_type, "reason": "dark_unit"}`.
    - For each `PhotobioreactorT1` unit:
      - Reconstructs `growth = dynamic_engine._growth_for_unit(unit)`.
      - Evaluates at every time sample `k` (`t_s[k]`):
        - Effective incident PAR matching `dynamic_engine.py`: T2 optics `par_eq` + interval `diffuse_fraction` when
          `"optics_t2"` is present on the unit, else `par[k]` with `diffuse_fraction=None`, multiplied by
          `slab.wall_transmission_factor(elapsed, wall_transmittance, wall_fouling_rate_1_s, wall_fouling_floor)`.
        - Culture temperature: `<tag>_T_K[k]` when `scenario.thermal_mode == "state"`, else `<tag>_temperature[k]`
          (falling back to `temperature[k]` if absent).
        - `f_light = growth.light(effective_par, x[k], diffuse_fraction)` (`0.0` when `effective_par <= 0.0`).
        - `f_temperature = growth.thermal(t_k[k])`. For limitation ranking, clamped to `min(1.0, max(0.0, f_temperature))`
          so Arrhenius factors `> 1.0` above `T_ref` are not treated as limiting while raw values are preserved in outputs.
        - `f_nitrogen = pbr_unit.nitrogen_factor(n[k], growth.nitrogen_half_saturation)`.
        - `f_co2`: active when `scenario.carbon_mode == "state"` and `co2_half_saturation_mol_m3 > 0` and
          `<tag>_co2_aq_mol_m3` is in `series`: `max(0.0, co2_aq[k]) / (k_co2 + max(0.0, co2_aq[k]))`; otherwise inactive
          (`status = "not_modeled"`).
        - `o2_inhibition`: explicitly `status = "not_modeled"` in `PhotobioreactorT1` kinetics; also computes
          `o2_diagnostic = {max_o2, oxygen_saturation, max_saturation_ratio, supersaturated}` where
          `supersaturated = bool(max_saturation_ratio is not None and max_saturation_ratio > 2.0)`.
        - `mu_eff = growth.mu_max_h * f_light * f_temperature * f_nitrogen * (f_co2 if active else 1.0)` and
          `mu_fraction = mu_eff / growth.mu_max_h` (0.0 if `mu_max_h <= 0`).
      - Dominant factor per sample `k`:
        - `"dark"` when `effective_par <= 0.0`.
        - Otherwise (daytime): `"none"` if all active clamped factors are `>= 0.95`, else the active factor with the
          minimum clamped value, using deterministic tie-break order `("light", "co2", "nitrogen", "temperature")`.
      - Time-weighted summary (trapezoidal interval weights from `t_s`, or equal weights for a single sample):
        - `daytime_hours`, `dark_hours`, `total_hours`, `dominant_daytime_factor` (`"dark"` if `daytime_hours == 0`),
          `daytime_shares` (`{"light", "temperature", "nitrogen", "co2", "none"}`),
          `mean_daytime_mu_fraction`,
          `factors` dict for `"light"`, `"temperature"`, `"nitrogen"`, `"co2"`, `"o2_inhibition"` with
          `{"status": "active" | "not_modeled", "daytime_mean", "daytime_min", "daytime_max", "min_at_h"}`,
          `o2_diagnostic`, `headline` (plain one-line summary), and downsampled `series` (`<= max_points` samples of
          `t_s`, `dominant`, `f_light`, `f_temperature`, `f_nitrogen`, `f_co2`, `mu_fraction`).
    - Returns `{status: "ok", unit_count, dominant_factor, headline, units, skipped_units}` (no filesystem paths).
- Route `GET /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/limiting-factors` in
  `backend/app/modules/process_stack/dynamic_routes.py` with query param `max_points: int = Query(default=240, ge=2, le=1000)`.
- Hermes: view `"limiting_factors"` in `jarvis_knowledge_read` (`workspace_id`, `draft_id`, `job_id`, optional
  `max_points` defaulting to 24 and capped at 100) in `knowledge_read_tool.py` and `broker_mcp.py`, respecting the
  existing cloud IP boundary and scrubbing.
- Frontend:
  - API helper `getLimitingFactors(ws, draftId, jobId, maxPoints?)` in `frontend/src/components/dynamic/dynamicApi.ts`.
  - Collapsed `<details className="dyn-limiting" data-limiting-factors><summary>Fattori limitanti della crescita</summary>`
    section in `frontend/src/components/dynamic/RunResultsView.tsx` right after `<DiscriminatingSection />`:
    - `"Calcola mappa"` button (fetches only on click, never on mount).
    - Renders the overall headline, per-unit dominant daytime factor badge, daytime share percentages (`Luce`,
      `Temperatura`, `Azoto`, `CO2`, `Nessuno`), per-factor table (marking inactive factors `"non modellato"`), and
      an O2 supersaturation notice when `o2_diagnostic.supersaturated` is true.
  - Static test `frontend/tests/401-limiting-factor-map.mjs` wired into `frontend/package.json` build chain.
  - Browser walk: extend `e2e/process_dynamic_physics_walk.mjs` with a step opening `"Fattori limitanti della crescita"`,
    clicking `"Calcola mappa"`, and verifying the computed limiting-factor summary renders with zero console/page/HTTP errors.

Out of scope (binding non-goals):
- Spatial axial discretization within a single lumped `PhotobioreactorT1` unit (the dynamic engine integrates lumped unit
  states; axial O2/light profiles are a later slice when spatial dynamic models exist — PARK in `docs/FUTURE_IMPROVEMENTS.md`).
- Adding an O2 photoinhibition kinetics term to `PhotobioreactorT1` (this spec diagnoses existing solver physics and never
  changes solver trajectories).
- Schema migrations, persisting limiting-factor maps, or new dependencies.

## Files likely touched

- `backend/app/modules/process_stack/dynamic_jobs.py`
- `backend/app/modules/process_stack/limiting_factors.py` (new)
- `backend/app/modules/process_stack/dynamic_routes.py`
- `backend/app/modules/process_stack/module.toml`
- `backend/app/modules/agents/hermes/knowledge_read_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`,
  `backend/tests/test_hermes_knowledge_read_343.py`
- `backend/tests/test_limiting_factors.py` (new)
- `frontend/src/components/dynamic/dynamicApi.ts`, `frontend/src/components/dynamic/RunResultsView.tsx`,
  `frontend/tests/401-limiting-factor-map.mjs` (new), `frontend/package.json`
- `e2e/process_dynamic_physics_walk.mjs`; `docs/FUTURE_IMPROVEMENTS.md` (PARK item); `docs/MODULES.md` (regenerated)

## Design constraints

- Strictly read-only, deterministic, offline; no model call, no schema migration, no new dependency.
- Reuses `Growth.light`, `Growth.thermal`, `pbr_unit.nitrogen_factor`, and `slab.wall_transmission_factor` so computed
  `mu_eff` matches the dynamic solver's exact growth rate at every sample (within floating-point tolerance `1e-12`).
- Never fabricates an unmodelled factor: `co2` is `"not_modeled"` when `carbon_mode != "state"` or
  `co2_half_saturation_mol_m3 <= 0`; `o2_inhibition` is always `"not_modeled"` with honest `o2_diagnostic` data.
- No filesystem paths in API or Hermes responses.
- UI section is reachable from `/` via visible controls only and fetches only on user click.

## Acceptance criteria

1. On a synthetic or real succeeded dynamic run where light is low (high biomass / low PAR), `dominant_daytime_factor` is
   `"light"`, night steps (`effective_par <= 0`) are classified as `"dark"` (excluded from daytime shares), and
   `mu_eff` matches `Growth.rates_at(...)` to within `1e-12`.
2. On a run with low nitrogen (`N << K_N`), `dominant_daytime_factor` is `"nitrogen"`; on a run with CTMI temperature
   near `T_min` or `T_max`, `dominant_daytime_factor` is `"temperature"`; on a run with `carbon_mode="state"` and low
   aqueous CO2 (`co2_aq << K_CO2`), `co2` has `status="active"` and `dominant_daytime_factor` is `"co2"`.
3. On a run with `carbon_mode="off"`, `factors["co2"]["status"] == "not_modeled"`, `factors["o2_inhibition"]["status"] == "not_modeled"`,
   and `o2_diagnostic["supersaturated"]` turns `true` when `max_o2 / oxygen_saturation > 2.0`.
4. `HoldupTank` (dark) units appear in `skipped_units` with `reason="dark_unit"` and do not distort PBR unit shares.
5. `GET /workspaces/{workspace_id}/process/drafts/{draft_id}/dynamic/runs/{job_id}/limiting-factors` returns 200 on a
   succeeded run, 409 on a non-succeeded run, and 404 on an unknown job/draft/workspace.
6. `jarvis_knowledge_read(view="limiting_factors", workspace_id=..., draft_id=..., job_id=...)` returns the bounded
   payload scrubbed and gated by the cloud IP boundary.
7. Clean-profile browser walk `e2e/process_dynamic_physics_walk.mjs` reaches `"Fattori limitanti della crescita"` from `/`
   via visible controls, clicks `"Calcola mappa"`, and verifies the limiting-factor summary renders with zero
   console/page/HTTP errors.

## Risk

Medium (new read-only diagnostic computation, API route, Hermes read view, and dynamic run UI section; no migrations,
no solver trajectory changes, no security/egress/supervisor mutation). Requires CI green on exact head, one coordinator
severe diff review, and a passing exact-head clean-profile browser walk.
