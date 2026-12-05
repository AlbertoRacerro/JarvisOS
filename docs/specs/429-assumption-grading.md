# 429 — Assumption-aware benchmark grading

Status: in_review
Depends on: 422, 424

## Goal

The public benchmark cases and written grading rule distinguish an estimate supported by a reasonable, stated engineering assumption from a datum that cannot reasonably be assumed. Saved answers can be graded under the new rule without rerunning models.

## Why

The maintainer clarified that a useful estimate should not be graded as a failure merely because the prompt omits a conventional default. The grader must also distinguish a justified assumption from an invented value.

## Code facts checked at `63883f75`

- `scripts/benchmarks/agent_eval/bench_cases_refs.py::missing_data_reference` creates the current refusal references.
- `scripts/benchmarks/agent_eval/standard.py::score_outcome_only` scores each saved answer from the case checks.
- `scripts/benchmarks/agent_eval/standard.py::export_review` prepares blinded answers for human review.

## Scope

- Review every `missing_data` case in `bench_cases_v1.json` against the stated-assumption rule. In particular, the pipe pressure-drop case must reward a water-at-room-temperature estimate, explain why water is a reasonable working default, state reliability and name the fluid properties needed for a rigorous calculation.
- Version the written grading guideline: a justified assumption needs its reason, estimate, reliability and route to rigor; if no reasonable assumption applies, the answer explains why and offers concrete ways to proceed.
- Update offline case-reference tests to cover the changed rubric and the distinction between the two kinds of missing data.
- Grade existing saved answers on changed cases from saved output, blind across arms. Keep each run's original task digest and label; mark regraded results with the guideline version. This is review work after the code change and does not rerun models.

## Boundaries

- Do not change case prompts, task membership, model outputs or saved benchmark results.
- Do not change provider, egress or live Jarvis instructions in this slice.
- Do not grade a variable project record using a generic engineering assumption.

## Acceptance criteria

1. All missing-data cases have a documented classification and checks consistent with it.
2. The pipe pressure-drop case rewards a justified water estimate and does not give full marks to bare refusal or unexplained assumption.
3. Grading guidance states both outcomes and has a version identifier.
4. Existing saved answers can be regraded with the new case sheet; no model rerun is needed.

## Required tests

- Offline benchmark case/reference tests and relevant benchmark-standard tests.
