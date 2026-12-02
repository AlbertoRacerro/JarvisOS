# 413 — SITE-PROFILE-SWAP-DELTA-1

Status: in_review
Depends on: —

## Goal

Provide deterministic, read-only comparison of two immutable workspace site/environment profiles and their downstream
process/economics chain impact: computing forcing deltas across all shared channels, matching succeeded dynamic process
runs that used each profile, surfacing honest per-stage chain status (`process`, `economics`, `cfd`, `fem`), and
ranking the largest percentage deltas so site-change insight comes from numbers.

## Why

Directive L20261127191802-5834, item 6 (Structured site and environment profiles, first slice): "A site change swaps
the profile and reruns the whole chain (FEM, CFD, process, costs). The largest deltas are ranked, so insight comes from
numbers." Jarvis already stores immutable content-addressed environment profiles and site snapshots, and dynamic runs
record `forcing_profile_id` and verified manifests; what is missing is a deterministic comparison engine that quantifies
site-profile forcing shifts, pairs downstream dynamic run results and economics impact, reports which stages need a
rerun or are not yet coupled to site forcing, and ranks the largest deltas.

### Reuse check (invariants 1 and 3)

- `backend/app/modules/environment/profiles.py` already owns `get_site`, `list_profiles`, `read_profile`, `CHANNELS`,
  and immutable SHA-256 profiles with `provenance.site_snapshot`. Reused directly; zero schema migration required.
- `backend/app/modules/environment/routes.py` already mounts `/workspaces/{workspace_id}/environment`. Reused to expose
  `POST /workspaces/{workspace_id}/environment/compare-profiles`.
- `backend/app/modules/process_stack/dynamic_jobs.py` already stores SHA-256 verified dynamic run `job.json` and
  `manifest.json` artifacts containing `forcing_profile_id`, `profiles`, `productivity` (`volumetric_kg_m3_day`,
  `harvest_kg`, `areal_kg_m2_day`), and `campaign`. Reused read-only with the same digest-verification pattern as
  `backend/app/modules/workspaces/version_robustness.py`.
- `backend/app/modules/economics/service.py` already provides `load_workspace_economics` and `evaluate_economics`.
  Reused read-only to report annualized cost and unit-cost sensitivity when process harvest changes.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py` and `broker_mcp.py` already serve read-only views using
  existing `view`, `workspace_id`, `draft_id`, and `query` properties. Adding `"site_profile_compare"` adds zero new
  MCP schema properties and preserves the Spec 368 `< 14,000` char compacted prompt budget.
- `frontend/src/stages/EnvironmentPanel.tsx` already hosts the workspace Environment profiles dialog and is the natural
  home for a collapsed `"Confronto profili sito"` section.
- External: pure deterministic channel statistics and relative delta ranking over stored JSON/NPZ manifests needs zero
  new dependencies.

## Code facts checked at `cee71a5f`

- `backend/app/modules/environment/profiles.py::get_site`, `backend/app/modules/environment/profiles.py::list_profiles`,
  and `backend/app/modules/environment/profiles.py::read_profile` read workspace site metadata and immutable profiles.
- `backend/app/modules/environment/routes.py::list_profiles` mounts under `/workspaces/{workspace_id}/environment`.
- `backend/app/modules/process_stack/dynamic_jobs.py::list_jobs` and
  `backend/app/modules/process_stack/dynamic_jobs.py::read_manifest` read and SHA-256 verify stored dynamic run records.
- `backend/app/modules/economics/service.py::load_workspace_economics` and
  `backend/app/modules/economics/service.py::evaluate_economics` load and evaluate workspace TEA models.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` defines admitted `jarvis_knowledge_read`
  views and dispatches read-only queries.
- `backend/app/modules/agents/hermes/broker_mcp.py::_KNOWLEDGE_READ_TOOL` declares the `jarvis_knowledge_read` MCP tool
  schema (`view`, `workspace_id`, `draft_id`, `query`).
- `frontend/src/stages/EnvironmentPanel.tsx::EnvironmentPanel` renders the Environment profiles dialog.

## Scope

### 1. Deterministic site-profile comparison (`backend/app/modules/environment/site_compare.py`)

- `SiteProfileCompareRequest` (Pydantic, `extra="forbid"`):
  - `baseline_profile_id: str` (non-empty `sha256:...` digest)
  - `candidate_profile_id: str` (non-empty `sha256:...` digest, must differ from `baseline_profile_id`)
  - `draft_id: str | None = None` (optional dynamic draft id to scope process run matching)
- `compare_site_profiles(workspace_id: str, baseline_profile_id: str, candidate_profile_id: str, *, draft_id: str | None = None) -> dict`:
  - Validates workspace and loads both immutable profiles via `profiles._read(workspace_id, digest)` (raising
    `EnvironmentNotFound` / `EnvironmentProfileError` cleanly on missing/invalid digests, or refusing identical digests
    with HTTP 422 / `status="refused"`).
  - **Site metadata comparison**: compares `provenance.site_snapshot` from both profiles (when present), reporting
    `baseline_site`, `candidate_site`, and `site_changes` (field, baseline, candidate) for `name`, `latitude`,
    `longitude`, `elevation_m`, `timezone`, and `water_body`.
  - **Forcing channel deltas**: for every channel present in either profile (`ghi`, `dni`, `dhi`, `par`,
    `air_temperature`, `sea_temperature`, `wind_speed`, `cloud_cover`, `wave_height`, `wave_period`), computes finite
    `mean`, `min`, `max` on each profile; for every channel present with finite samples in both profiles, computes
    `mean_delta = candidate_mean - baseline_mean`, `mean_relative_delta_pct` (when `abs(baseline_mean) > 1e-12`, else
    `null`), and `peak_delta = candidate_max - baseline_max`.
  - **Downstream process dynamic runs**: scans `data_root / process_dynamic / <workspace_id>` (read-only, guarding
    `workspace_id` with `dynamic_jobs._ID_RE`), verifies SHA-256 manifests via `dynamic_jobs._verify`, and finds the
    newest succeeded run per profile whose `forcing_profile_id` (or `profile_refs`) matches `baseline_profile_id` or
    `candidate_profile_id` (scoped to `draft_id` when given, or to a common `draft_id` with both runs when omitted).
    - When both profiles have verified succeeded runs on the same draft, extracts deterministic KPIs
      (`volumetric_productivity` `kg/m3/day`, `harvest_kg` `kg`, `areal_productivity` `kg/m2/day`, and
      `campaign_net_productivity` when present) and computes `delta` and `relative_delta_pct`.
    - When one or both profiles lack a succeeded run, reports `status: "rerun_required"` and lists the missing profile
      digests honestly without inventing process deltas.
  - **Downstream economics impact**: reads workspace economics via `load_workspace_economics` / `evaluate_economics`.
    - If economics exists with a finite `annualized_total_eur` and both process runs have finite `harvest_kg > 0`,
      computes deterministic `unit_cost_eur_per_kg = annualized_total_eur / harvest_kg` for baseline and candidate and
      its delta (`domain="economics"`).
    - Otherwise reports `status: "not_linked"` or `"rerun_required"` honestly.
  - **Chain status (`chain_status`)**: structured summary for `forcing`, `process`, `economics`, `cfd`, and `fem`:
    - `forcing`: `"compared"`
    - `process`: `"compared"` | `"rerun_required"`
    - `economics`: `"compared"` | `"rerun_required"` | `"not_configured"`
    - `cfd`: `"not_coupled"` (honest note: CFD runs do not yet bind site environment profiles)
    - `fem`: `"not_coupled"` (honest note: FEM static runs do not yet bind site wind/wave profiles)
  - **Ranked largest deltas (`ranked_deltas`)**: combines all finite forcing-mean, process, and economics deltas into one
    list sorted deterministically by `abs(relative_delta_pct)` descending (entries with `relative_delta_pct is None`
    ranked after finite percentages by `abs(delta)` descending, with stable `(domain, metric)` tie-break).
  - **Headline summary**: one plain-language sentence naming the top-ranked delta and any stages requiring a rerun.
  - Strictly read-only, zero filesystem path leakage in responses, zero schema migration.
- Update `backend/app/modules/environment/module.toml` to list `site_compare.py` in entrypoints.

### 2. Read-only HTTP endpoint (`backend/app/modules/environment/routes.py`)

- `POST /workspaces/{workspace_id}/environment/compare-profiles` accepting `SiteProfileCompareRequest` and returning the
  comparison dict (404 on unknown workspace/profile, 422 on invalid request or identical profile ids).

### 3. Hermes `jarvis_knowledge_read` view (`site_profile_compare`)

- Register `"site_profile_compare"` in `knowledge_read_tool.py::_ALLOWED_VIEWS` and
  `broker_mcp.py::_KNOWLEDGE_READ_TOOL` using existing `view`, `workspace_id`, `draft_id`, and `query` properties
  (zero new schema properties).
- `query` accepts optional `"baseline=<digest>;candidate=<digest>"`; when omitted, defaults to comparing the two most
  recent profiles in the workspace (or returns `status="refused"` if fewer than 2 profiles exist).
- Verify `backend/tests/test_hermes_local_budget_368.py` passes (`len(prompt) < 14000` on all surfaces).

### 4. UI surface (`frontend/src/stages/EnvironmentPanel.tsx` + `frontend/src/components/environment/SiteProfileCompare.tsx`)

- Add a collapsed `<details>` section titled `"Confronto profili sito"` inside `EnvironmentPanel.tsx`.
- Lets the user choose a baseline profile (`Profilo base`) and candidate profile (`Profilo candidato`) from the
  workspace's loaded profiles, click `"Confronta profili"`, and view:
  - Headline summary and per-stage chain status badges (`Forzanti`, `Processo`, `Economia`, `CFD`, `FEM`).
  - Ranked largest deltas table (`Dominio`, `Metrica`, `Base`, `Candidato`, `Delta`, `Delta %`).
  - Site metadata changes when `site_changes` is non-empty.
- Zero stale-request race on workspace/profile switches (monotonic sequence ref).
- Add a focused static `.mjs` test in `frontend/tests/` wired into `frontend/package.json` `build`.

## Out of scope

- Automatic triggering/queueing of FEM, CFD, or dynamic process reruns from the comparison endpoint (mutating batch
  rerun orchestration is a later slice).
- Adding wind/wave load boundary conditions to FEM or CFD solvers (later slice).
- Storing named multi-site presets in a new SQLite table.

## Risk and verification

- **Risk**: Medium (read-only comparison engine + route + Hermes read view + UI fold, zero schema migration, zero
  egress change).
- **Backend tests**: `backend/tests/test_site_profile_compare_413.py` covering forcing channel deltas (mean/min/max and
  relative %), site snapshot diffs, identical-profile refusal, missing-profile 404, paired succeeded dynamic run KPI
  deltas + economics unit-cost delta, honest `rerun_required` / `not_coupled` chain status when runs are absent,
  deterministic `ranked_deltas` ordering, `POST /workspaces/{id}/environment/compare-profiles`, `jarvis_knowledge_read`
  `site_profile_compare` view, and `test_hermes_local_budget_368.py` passing.
- **Frontend tests**: static `.mjs` test + `npm run build` (`tsc` + `vite`).
- **Browser walk**: clean-profile software-rendered Chromium walk from `/` -> open Environment panel -> expand
  `"Confronto profili sito"` -> compare two profiles -> verify ranked deltas and chain status render with zero
  console/page/HTTP errors.
