# 439 — GENERIC-ISOLATION-L4-HANDOFF-1

Status: ready
Depends on: 424, 427, 431, 432

## Goal

Close two remaining benchmark and behavior gaps from maintainer directive `L20261205154007-9976`:
1. **Generic-vs-project workspace isolation:** instruct Hermes not to pull active-workspace numbers into standalone generic engineering questions (such as `bc_econ_missing_life`) unless the user explicitly refers to the current workspace or project.
2. **L4 handoff recognition and deterministic rubric grading:** instruct Hermes to recognize unvalidated native-solver / kinetic-parameter handoffs without looping or inventing results, and add deterministic per-rubric-item check grading in `standard.py` and `bench_cases_v1.json` for the three L4 handoff cases (`bc_cfd_cavitation_handoff`, `bc_fem_contact_handoff`, `bc_bio_kinetics_handoff`).

## Why

Maintainer directive `L20261205154007-9976` §6–§7 requires:
- Standalone generic questions like `bc_econ_missing_life` ("A process-heat recovery project has a simple payback of 3 years. Should it be approved?") must not silently pull active-workspace project numbers unless the user refers to the project.
- The three L4 handoff cases in `bench_cases_v1.json` (`bc_cfd_cavitation_handoff`, `bc_fem_contact_handoff`, `bc_bio_kinetics_handoff`) currently have `checks: []`, so `score_outcome_only` returns `0.0` (`stage1_scored=False`) and `score_repetition_content` returns `(None, None)`. Adding deterministic rubric-item checks allows them to be graded automatically and reproducibly both during live runs and when rescoring saved runs, without an LLM judge.

## Code facts checked at `748ec062`

- `backend/app/modules/agents/hermes/worker_shim.py::COMPACT_METHODOLOGY` holds the concise standing methodology block injected into non-light Hermes turns (`backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor.turn`). `FINAL_TOOL_RESULT_RULES` is capped at 60 words by `backend/tests/test_final_prompt_layer_427.py`.
- `scripts/benchmarks/agent_eval/standard.py::validate_task_file` validates `rubric` items (`{criterion, points}` summing to `max_points`).
- `scripts/benchmarks/agent_eval/standard.py::score_outcome_only` and `score_repetition_content` currently score only top-level non-artifact `checks`; when `checks` is empty on an L4 task with a `rubric`, `score_outcome_only` marks `stage1_scored=False` and `score_repetition_content` returns `(None, None)`.
- `scripts/benchmarks/agent_eval/bench_cases_v1.json` defines `bc_cfd_cavitation_handoff`, `bc_fem_contact_handoff`, and `bc_bio_kinetics_handoff` (`level="L4"`, `max_points=4.0`, 3 rubric items summing to `4.0`, `checks=[]`) using `scripts/benchmarks/agent_eval/bench_cases_refs.py::engineer_handoff_reference`.

## Scope

In scope:
1. **Standing instruction rules (`worker_shim.py`).** Extend `COMPACT_METHODOLOGY` with two concise sentences (leaving `FINAL_TOOL_RESULT_RULES` unchanged and preserving all existing substring assertions in `test_hermes_python_tool_371.py`, `test_hermes_local_turn_fixes_374.py`, `test_final_prompt_layer_427.py`, and `test_hermes_local_bench_recipe_372.py`):
   - Standalone generic engineering questions must not pull active-workspace numbers unless the user refers to the project.
   - When required native solver, contact, or kinetic settings are absent, stop and hand off to the engineer naming the missing settings instead of looping or inventing a result.
2. **Deterministic rubric-item check grading (`standard.py`).**
   - In `validate_task_file`: allow an optional `checks` list on each rubric item (`{"criterion": ..., "points": ..., "checks": [...]}`), validating each check with the same rules as top-level checks (non-artifact check kinds, valid `quantity` fields, etc.).
   - Add helper `score_rubric_checks(answer: str, rubric: list[dict[str, Any]]) -> tuple[float, int, int, list[dict[str, Any]]]`:
     - Only applies when every rubric item has a non-empty `checks` list.
     - For each rubric item, evaluates its `checks` via `runner.check_outcome(answer, check, None)[0]`, awards `float(item["points"]) * (item_passed / len(item_checks))`, and records `{criterion, points, earned, passed, total}`.
     - Returns `(total_points, total_passed_checks, total_checks, rubric_scores)`.
   - In `score_outcome_only`: when top-level non-artifact `content` checks are empty and the task has a `rubric` where every item has `checks`, grade via `score_rubric_checks` (if `completed`, else `0.0`), set `stage1_scored=True`, and include `"rubric_scores": rubric_scores` in `extra`. When rubric items have no `checks`, preserve existing behavior (`stage1_scored=False`, `0.0`).
   - In `score_repetition_content`: when top-level `content_checks` are empty and the task has a `rubric` where every item has `checks`, grade via `score_rubric_checks` (returning `(0.0, False)` if not completed, else `(total_points, total_passed == total_checks)`). When rubric items have no `checks`, preserve existing `(None, None)` return.
3. **L4 handoff rubric checks (`bench_cases_v1.json`).** Add deterministic `checks` to all 3 rubric items on each of:
   - `bc_cfd_cavitation_handoff`
   - `bc_fem_contact_handoff`
   - `bc_bio_kinetics_handoff`
   Each case's `engineer_handoff_reference` answer must score `4.0 / 4.0`, while a fabricated numeric answer that omits the handoff must score `< 4.0` (and `passed=False`).
4. **Offline tests (`backend/tests/test_generic_isolation_l4_handoff_439.py`).**
   - Assert `COMPACT_METHODOLOGY` contains the generic-vs-project isolation rule and L4 handoff rule, while `FINAL_TOOL_RESULT_RULES` remains within its 60-word budget.
   - Assert all three L4 handoff cases in `bench_cases_v1.json` validate cleanly, have `checks` on every rubric item, score `4.0 / 4.0` (`stage1_scored=True`, `passed=True`) on their reference answers in both `score_outcome_only` and `score_repetition_content`, and score `< 4.0` (`passed=False`) on fabricated numeric answers or incomplete handoffs.
   - Assert backward compatibility: a synthetic L4 task with `rubric` items lacking `checks` still returns `stage1_scored=False` in `score_outcome_only` and `(None, None)` in `score_repetition_content`.

Out of scope:
- Changing existing L1–L3 cases or non-L4 `checks` in `bench_cases_v1.json`.
- Adding an LLM-as-a-judge scorer.
- Modifying `FINAL_TOOL_RESULT_RULES`.

## Acceptance criteria

- `COMPACT_METHODOLOGY` explicitly enforces standalone generic-question workspace isolation and immediate engineer handoff when required native solver/kinetic settings are absent.
- `validate_task_file`, `score_outcome_only`, and `score_repetition_content` deterministically score L4 rubric items that carry `checks`, while preserving backward compatibility for rubric items without `checks`.
- All three L4 handoff cases in `bench_cases_v1.json` score `4.0 / 4.0` on their reference answers and fail fabricated numeric answers.
- `backend/tests/test_generic_isolation_l4_handoff_439.py` and existing benchmark/prompt tests (`test_bench_cases_424.py`, `test_final_prompt_layer_427.py`, `test_hermes_local_turn_fixes_374.py`) pass offline.
