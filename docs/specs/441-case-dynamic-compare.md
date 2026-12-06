# 441 — CASE-DYNAMIC-COMPARE-1: A succeeded dynamic run can carry a case's comparison and verdict

Status: ready
Depends on: 303, 305, 314, 320

## Goal

Extend the readiness board (`Calcolo` and `Confronto` cells) and the stored case-verdict route (Spec 314) so a
succeeded Dynamic Studio run (`dynamic:<draft_id>:<job_id>`) can carry a literature case's comparison and verdict
alongside bench runs and steady-state Process-editor runs (Spec 320).

## Why

Spec 320 allowed converged steady-state Process-editor runs (`process:<draft_id>:<run_id>`) to satisfy `Calcolo`,
`Confronto`, and `case_verdicts`. However, time-varying physical modes such as computed culture temperature
(`thermal_mode="state"`, Spec 321), carbonate/pH (`carbon_mode="state"`, Spec 322), and flat-wall optics (Spec 323)
run in Dynamic Studio (`dynamic_engine.py` / `dynamic_jobs.py`), which persists SHA-256 verified manifests rather
than steady-state `draft.list_runs` records. Today, a real pack case that exercises those dynamic engines stays red
on `Calcolo` and `Confronto` and cannot record a verdict from the Prontezza screen. No new physics, schema, or UI
control is needed: `ReadinessBoard.tsx` already displays `Comparison.run_label` and submits `Comparison.run_id`.

## Code facts checked at `8fe741c2`

- `backend/app/modules/engineering/readiness_board.py::_compute_case` marks `run` green when
  `bench_runs_view.list_runs` has a usable run or `process_run_values.has_usable_process_run` is true.
- `backend/app/modules/engineering/readiness_board.py::_compare_step` tries usable bench runs first, then
  `process_run_values.newest_process_run_value`, and converts units through the single Pint owner.
- `backend/app/modules/engineering/process_run_values.py::parse_process_reference`,
  `backend/app/modules/engineering/process_run_values.py::has_usable_process_run`,
  `backend/app/modules/engineering/process_run_values.py::newest_process_run_value`, and
  `backend/app/modules/engineering/process_run_values.py::resolve_process_run_reference` read only steady-state
  `draft.list_runs` records (`process:<draft_id>:<run_id>`).
- `backend/app/modules/engineering/case_verdicts.py::create_verdict` branches on `payload.run_id.strip().startswith("process:")`
  and otherwise looks up a bench run; `case_verdicts.run_id` is a text column, so no migration is needed.
- `backend/app/modules/process_stack/dynamic_jobs.py::list_jobs` lists dynamic jobs per `(workspace_id, draft_id)`
  newest first (`job_id` is a UUID matching `[a-f0-9-]{36}`), and
  `backend/app/modules/process_stack/dynamic_jobs.py::read_manifest` verifies `manifest_sha256` before returning the
  parsed `manifest.json` dictionary.
- `backend/app/modules/process_stack/dynamic_engine.py::run` writes `manifest["productivity"]`
  (`harvest_kg`, `volumetric_kg_m3_day`, `areal_kg_m2_day`), `manifest["productivity_loop"][<loop_id>]`
  (`harvest_kg`, `volumetric_kg_m3_day`), and optional `manifest["campaign"]` summaries into `manifest.json` for
  `status == "succeeded"` runs.

## Scope

In scope:
- **Dynamic run reference.** Refer to a dynamic run as `dynamic:<draft_id>:<job_id>`, where both `<draft_id>` and
  `<job_id>` match `[a-f0-9-]{36}` (`DRAFT_ID_PATTERN`). A dynamic run is usable when `record.get("status") == "succeeded"`
  and `dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)` passes SHA-256 verification.
- **Named value of a dynamic run.** For a usable dynamic run, resolve `quantity` deterministically from its verified
  `manifest.json` (returning `(value, unit)` with a finite float and Pint-compatible unit string):
  1. Named top-level aliases:
     - `volumetric_productivity` -> `manifest["productivity"]["volumetric_kg_m3_day"]`, unit `"kg/(m^3*d)"`
     - `areal_productivity` -> `manifest["productivity"]["areal_kg_m2_day"]`, unit `"kg/(m^2*d)"`
     - `harvest_kg` -> `manifest["productivity"]["harvest_kg"]`, unit `"kg"`
     - `campaign_net_productivity` -> single-loop `manifest["campaign"][loop_id]["summary"]["mean_last_k_net_volumetric_productivity_kg_m3_day"]`, unit `"kg/(m^3*d)"`
  2. Dotted `productivity.<field>` for the three fields above (`volumetric_kg_m3_day`, `areal_kg_m2_day`, `harvest_kg`).
  3. Dotted `productivity_loop.<loop_id>.<field>` for `volumetric_kg_m3_day` (`"kg/(m^3*d)"`) or `harvest_kg` (`"kg"`).
  Non-finite or missing values resolve as absent (`None`).
- **`run` cell**: also green when any of the 20 newest drafts of the case workspace has at least one usable dynamic
  run (`has_usable_dynamic_run`).
- **`compare` cell**: keep existing priority (usable bench runs first, then usable steady-state process runs); when
  neither carries `compare.quantity`, pick the newest usable dynamic run (across the 20 newest drafts, ordered by
  `finished_at`/`started_at` descending) that carries it. Populate `Comparison.run_id` with
  `dynamic:<draft_id>:<job_id>` and `Comparison.run_label` with a path-free label naming the draft and scenario
  (for example `Dinamica "Linea 1" (scenario-1)`).
- **Verdict route**: `case_verdicts.py::create_verdict` accepts `dynamic:<draft_id>:<job_id>` via
  `resolve_dynamic_run_reference`, returning the same error codes (`run_not_found`, `run_not_usable`,
  `run_lacks_quantity`, `unit_mismatch`) and storing the reference in `case_verdicts.run_id`.

Out of scope (binding non-goals):
- No schema migration, no new endpoint, no frontend changes, and no new physics or engine changes.
- No dynamic run started on read; strictly read-only manifest inspection.
- No absolute filesystem paths or internal storage paths in any response or `run_label`.
- No change to bench or steady-state process precedence.

## Files likely touched

- `backend/app/modules/engineering/process_run_values.py`
- `backend/app/modules/engineering/readiness_board.py`
- `backend/app/modules/engineering/case_verdicts.py`
- `backend/tests/test_case_dynamic_compare_441.py`

## Acceptance criteria

1. A workspace with only a succeeded, manifest-verified dynamic run turns `Calcolo` green on the readiness board;
   failed, running, or manifest-corrupted dynamic runs do not.
2. When `case.compare.quantity` names a supported dynamic productivity quantity (e.g. `volumetric_productivity`
   with published unit `g/(L*d)` or `areal_productivity` with `g/(m^2*d)`), `Confronto` converts via Pint, turns
   green within `rel_tol` (and red when out of tolerance), and populates path-free `run_label` and
   `run_id="dynamic:<draft_id>:<job_id>"`.
3. `POST /workspaces/{workspace_id}/engineering/readiness-board/cases/{case_id}/verdicts` accepts
   `run_id="dynamic:<draft_id>:<job_id>"`, computes the same Pint-converted deviation and pass/fail verdict,
   returns `404 run_not_found` for malformed/missing refs, `422 run_not_usable` for non-succeeded or tampered
   manifests, and `422 run_lacks_quantity` when the quantity is absent.
4. Bench runs and steady-state process runs keep their exact existing precedence and behaviour.
5. Focused offline pytest suite (`backend/tests/test_case_dynamic_compare_441.py` and existing `test_case_process_compare_320.py` / `test_readiness_board*.py` / `test_case_verdicts*.py`) and `ruff check` pass.
