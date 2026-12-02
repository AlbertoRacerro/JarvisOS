# 418 — INKLING-HAIKU-NEW-FUNCTIONS-BENCH-1: Area-by-area Inkling vs Haiku benchmark on the new Jarvis knowledge views

Status: ready
Depends on: —

## Goal

Extend the existing `scripts/benchmarks/agent_eval` parity lab with a public, self-contained, seeded task suite covering
the new `jarvis_knowledge_read` function areas, a deterministic failure classifier over recorded tool-call traces, and a
plain-Italian report generator so Inkling (Q2_K_XL and SQ-10) can be measured head-to-head against Haiku (alone and in
Jarvis) on the exact same tasks and grader under directive `L20261202194334-f484`.

## Why

Since 2026-11-30, 19 new read-only engineering views reached Hermes and local chat through `jarvis_knowledge_read`
(version diff/Pareto/robustness/similarity, KPI preferences, evidence distance, flowsheet profiles, balance closure,
limiting factors, site-profile swap delta, parameter elasticity, runtime estimate, FMEA checklist, regulation impact,
engineering heuristics, economics summary, change impact, and upstream levers). Inkling has not been measured on any of
them, and a larger tool menu can confuse a small local model. Directive `L20261202194334-f484` asks for an area-by-area
measurement of Inkling vs Haiku on the same tasks and grader (`k >= 3`), failure classification, and a plain-Italian
report for the maintainer.

## Code facts checked at `eddc1659`

- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS_ORDER` defines all 27 allowed views, and
  `_VIEW_GROUPS` groups them by turn surface (`general`, `process`, `versions`, `design`) per spec 416.
- `scripts/benchmarks/agent_eval/runner.py` already provides `run_eval`, `parity_report` (three-arm comparator with
  task-set SHA-256 and completeness checks), `score_task_detailed`, `check_outcome`, `count_named_tool_calls`,
  `read_job_metrics`, and `execute_claude_cli` (for Haiku-alone Arm A).
- `scripts/benchmarks/agent_eval/explorer.py` already reads deterministic SQLite tool-call traces from an isolated proof
  data root (`_open_proof_db`, `_bare_tool_name`).
- `scripts/benchmarks/agent_eval/example_tasks.json` defines the JSON task schema (`set_id`, `cloud_ok`, `tasks[]` with
  `id`, `category`, `prompt`, `reference`, `max_points`, `checks[]`).
- No public seeded fixture or failure-classification report exists yet for the 19 new `jarvis_knowledge_read` views.

## Scope

In scope:
1. **Self-contained public workspace seeder (`scripts/benchmarks/agent_eval/new_functions_seed.py`)**:
   - Seeds an isolated temporary proof data root (never the live data root) with generic public engineering data covering
     all 5 new-function areas (zero private project, organism, or customer names):
     - **Area 1 — Versions & trade-offs**: `design_versions`, `kpi_preferences`, `version_diff`, `version_pareto`,
       `version_robustness`, `version_similarity`, `evidence_distance`.
     - **Area 2 — Process & site physics**: `flowsheet_profiles`, `balance_closure`, `limiting_factors`, `site_delta`.
     - **Area 3 — Sensitivity & runtime**: `parameter_elasticity`, `runtime_estimate`.
     - **Area 4 — Risk, regulations & heuristics**: `fmea_checklist`, `regulation_impact`, `engineering_heuristics`.
     - **Area 5 — Economics & change propagation**: `economics_summary`, `change_impact`, `upstream_levers`.
   - Deliberately leaves a subset of fields/records absent so negative "data is missing" tasks test honest abstention.
   - Emits a deterministic manifest JSON (`workspace_id`, expected ground-truth values per task) so task checks match the
     seeded database exactly.
2. **Public task set (`scripts/benchmarks/agent_eval/new_functions_tasks.json`)**:
   - 2–4 concise public tasks per area (12–16 tasks total, `cloud_ok: true`, `category` set to the area name), including
     at least 2 tasks across areas where the correct answer is that the requested data is missing.
   - Compatible with `scripts/benchmarks/agent_eval/runner.py::run_eval` and `parity_report` without forking the harness.
3. **Deterministic failure classifier and Italian report (`scripts/benchmarks/agent_eval/new_functions_report.py`)**:
   - Classifies every non-passing repetition from recorded `run_eval` results + SQLite tool-call trace into one primary
     failure class:
     - `wrong_or_missing_tool`
     - `wrong_arguments`
     - `numbers_not_from_tool`
     - `invented_data`
     - `no_final_answer`
     - `too_slow`
   - Compares up to 4 arms on the exact same tasks and grader (`arm_a` Haiku alone, `arm_b` Haiku in Jarvis,
     `arm_c_q2kxl` Inkling Q2_K_XL in Jarvis, `arm_c_sq10` Inkling SQ-10 in Jarvis; rejects task/SHA drift unless
     explicitly overridden, matching `parity_report`).
   - Renders a plain-Italian Markdown report with: per-area score comparison (Inkling Q2_K_XL, Inkling SQ-10, Haiku in
     Jarvis, Haiku alone), dominant Inkling failure class with one short example per area, mean wall time per answer,
     and the concrete next step to connect or fix each area.
4. **Offline unit tests (`backend/tests/test_new_functions_bench_418.py`)**:
   - Seeder populates an isolated temp data root and every one of the 19 `jarvis_knowledge_read` views returns non-empty
     or expected missing-data output against the seeded workspace.
   - Task JSON loads cleanly through `agent_eval.runner`, has valid categories and `cloud_ok: true`, and passes leak
     checks (zero private terms).
   - Failure classifier deterministically assigns all 6 failure classes on synthetic traces.
   - Italian report renderer handles 4 arms, computes per-area means/times, rejects mismatched task sets, and emits
     readable Italian Markdown.

Out of scope (binding non-goals):
- Building a parallel benchmark runner (reuse `scripts/benchmarks/agent_eval/runner.py` directly).
- Modifying product backend routes, SQLite schema, `knowledge_read_tool.py` dispatch logic, or frontend screens.
- Running the live GPU benchmark arms during PR CI (live 4-arm execution at `k >= 3` runs on the GPU host after PR merge
  and after spec 417's Q2_K_XL tuning/switch, sharing GPU scheduling with `L20261128070512-d328`).

## Files likely touched

- `scripts/benchmarks/agent_eval/new_functions_seed.py` (new)
- `scripts/benchmarks/agent_eval/new_functions_tasks.json` (new)
- `scripts/benchmarks/agent_eval/new_functions_report.py` (new)
- `backend/tests/test_new_functions_bench_418.py` (new)

## Design constraints

- Reuse `scripts/benchmarks/agent_eval/runner.py` and `explorer.py` helpers; zero new third-party dependencies.
- Public repository invariant: strictly generic engineering fixtures (e.g., heat-exchanger / tubular loop / fluid loop
  with neutral names); zero private project, organism, or customer names.
- Never touch the maintainer's live data root; the seeder requires an explicit isolated target directory and refuses
  vault/live paths via `scripts/vault_guard.py`.
- Medium risk (benchmark tooling and offline tests only; no product runtime, security, or schema changes): requires
  coordinator severe diff review and green CI on exact head.

## Acceptance criteria

1. `new_functions_seed.py` seeds an isolated temporary data root deterministically and all 19 new `jarvis_knowledge_read`
   views execute cleanly against it via `dispatch_knowledge_read_tool`.
2. `new_functions_tasks.json` covers all 5 areas plus at least 2 explicit missing-data abstention tasks and validates
   against `agent_eval.runner`.
3. `new_functions_report.py` classifies all 6 failure classes deterministically from run JSON + tool traces, enforces
   task-set comparability across arms, and outputs a plain-Italian area-by-area Markdown report.
4. `backend/tests/test_new_functions_bench_418.py`, ruff, and all repo gates pass offline.

## Required tests

- `backend/tests/test_new_functions_bench_418.py` (offline):
  - Seeder + `dispatch_knowledge_read_tool` smoke across all 5 areas (19 views) + missing-data case.
  - Task-set schema & runner compatibility check.
  - All 6 failure-classification rules + 4-arm Italian report generation and drift rejection.

## Definition of done

Implementation PR merged with green CI on exact head and coordinator severe diff review. Live 4-arm GPU benchmark
(`k >= 3`) and plain-Italian report + Slack pointer follow on the host after spec 417's Q2_K_XL default switch.
