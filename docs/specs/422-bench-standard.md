# 422 — BENCH-STANDARD-1

Status: ready
Depends on: 373, 418

## Goal

The agent eval lab gets the first version of a lean benchmark standard: every case carries a case sheet (domain,
capabilities, level, reference answer, provenance, traps, rubric), every run can be graded in two stages (deterministic checks, then a
recorded reviewer confirm-or-override with an invention rule), and every report shows scores per capability × domain
cell with time, tokens and tool use beside the score, never inside it. The two-stage grading built for spec 418 in its
four-arm report becomes a general, arm-count-independent step of the lab.

## Why

Spec 418 showed that a score which charges every arm for calling one specific tool measures the test design, not the
answers, and that keyword checks credit wrong statements. Later model, harness and capability decisions need a score
that measures answer quality per area, with inventions visible. The standard must stay small so it is used and then
left alone while the product is built.

## Reuse decision (eval lab vs Inspect AI)

Extend `scripts/benchmarks/agent_eval`; do not adopt Inspect AI now. The lab already has the parts the standard needs
and that are specific to this product: runs against the isolated proof backend with Hermes tool traces, the loopback
reference shim, pass^1/pass^k with standard errors, paired comparison, held-out split guard, atomic per-repetition
results with resume, content-only scores, blind export and reviewed overrides. Inspect AI (MIT) would bring datasets,
scorers, model-graded rubrics and a log viewer, but driving the proof backend would need a custom solver that wraps
the same runner, the reviewed grades and Italian report would be rebuilt, and it adds a dependency the outcome does not
need. Revisit only if model-graded rubric scoring at scale becomes the bottleneck.

## Code facts checked at `7c91c416`

- `scripts/benchmarks/agent_eval/runner.py::run_eval` loads a task file, hashes it, validates `split`, `tags` and
  `category`, filters the split, and writes atomic per-repetition results.
- `scripts/benchmarks/agent_eval/runner.py::score_task_detailed` scores points as the share of passed checks times
  `max_points`, with a hard zero for an incomplete flow or empty answer.
- `scripts/benchmarks/agent_eval/runner.py::check_outcome` evaluates `number`, `contains_any` and the artifact checks
  (`tool_called`, `studio_draft`).
- `scripts/benchmarks/agent_eval/runner.py::run_summary` computes mean points, pass^1, pass^k and standard errors over
  task entries; `scripts/benchmarks/agent_eval/runner.py::paired_stats` compares two runs on common tasks.
- `scripts/benchmarks/agent_eval/standard.py::content_summary` recomputes the score on non-artifact checks.
- `scripts/benchmarks/agent_eval/standard.py::export_review` writes shuffled arm-free answers plus a key;
  `scripts/benchmarks/agent_eval/standard.py::import_grades` turns blind grades into overrides;
  `scripts/benchmarks/agent_eval/standard.py::validate_overrides` requires grader, guideline version,
  blind flag and a reason per override; `scripts/benchmarks/agent_eval/standard.py::reviewed_run_summary`
  replaces overridden repetitions. All four were bound to the fixed four arm names of spec 418; this spec moved them to the `standard.py` names listed here (references updated).

## Scope

1. **Case sheet.** Optional task fields, validated in `run_eval` when present and required when the task file declares
   `"standard": "bench-standard-v1"`:
   - `domain`: one of `calculation_process`, `cfd`, `cad`, `fem`, `optics_light`, `biology`, `materials`,
     `economics`, `literature_patents`, `project_memory`, `navigation`.
   - `capabilities`: 1–3 of `understanding`, `planning`, `tool_use`, `long_chain`, `memory_retrieval`,
     `missing_data`, `involve_maintainer`, `consult_stronger_model`, `state_reliability`.
   - `level`: `L1`–`L4`.
   - `reference`: a finite number or nonempty string giving the reference answer; an open L4 case may use a descriptive answer.
   - `provenance`: object with `kind` (`deterministic_solver`, `public_validation_case`, `textbook`, `literature`,
     `synthetic`) and `source` (a DOI, case name or textbook reference); `literature` requires a DOI.
   - `traps`: list of short strings (may be empty).
   - `rubric`: list of `{criterion, points}` whose points sum to `max_points`; required for `L4`.
   - `variant_of`: optional id of the case this one is a parametric variant of.
   The vocabularies live in one constant each in a small new module `scripts/benchmarks/agent_eval/standard.py`; a new
   domain or capability is one line there. Existing task files without `standard` load unchanged.
2. **Outcome-only score.** Under `bench-standard-v1`, `tool_called` and `studio_draft` checks are recorded per
   repetition as "tool path" information and never count in points; the score is the content checks only (the spec
   418 content score). A right answer without the intended tool gets full points; the intended tool with a wrong
   answer is labelled `right_tool_wrong_answer`.
3. **General two-stage grading.** Move blind export, blind-grade import, override validation and reviewed summaries
   from `new_functions_report.py` into `standard.py`, keyed by run label instead of the four fixed arm names, so any
   number of runs (one included) can be exported and reviewed. The blind export includes the reference answer for grading.
   `new_functions_report.py` calls the general functions;
   its output for the spec 418 inputs stays the same.
4. **Invention rule.** A grade may carry `invented: "<what was invented>"`. Such a repetition scores 0; the report
   shows the score it would have had ("sarebbe x.y%, azzerato per invenzione") and what was invented. Reviewed reports
   record grader model and guideline version.
5. **Per-cell report.** A new `report` subcommand renders, for one or more runs of a `bench-standard-v1` file, an
   Italian Markdown table per domain × capability cell and per level: cases, deterministic score, reviewed score,
   overrides, inventions, and beside them mean wall time, tokens, tool calls and steps where recorded. Each case counts
   in every capability it lists. Missing metrics are shown as unavailable, never estimated.

Out of scope (binding non-goals):
- Writing the first case set (about 40–50 L2/L3 cases); that is the next slice, written against this schema.
- Bench runtime controls (suspend, suspend until tonight, resume) and showing cases in the Jarvis interface (spec 299
  runs view); later slices.
- Any model-graded (LLM judge) scoring; stage 2 stays a recorded reviewer grade.
- Changing the spec 418 numbers or the task files of earlier specs, or adding dependencies.

## Files likely touched

- `scripts/benchmarks/agent_eval/standard.py` (new)
- `scripts/benchmarks/agent_eval/runner.py`
- `scripts/benchmarks/agent_eval/new_functions_report.py`
- `scripts/benchmarks/agent_eval/__main__.py`
- `scripts/benchmarks/agent_eval/module.toml`
- `backend/tests/test_bench_standard_422.py` (new)

## Design constraints

- Offline, stdlib only; no new dependency.
- Task files without `"standard"` behave exactly as today (same scores, same result keys).
- Grades and keys never contain arm or model names in the blind export; the vault guard stays on export paths.
- Points per repetition stay within `0..max_points`; an override without a reason is rejected.

## Acceptance criteria

1. A `bench-standard-v1` task missing `domain`, `capabilities` (or with more than 3 or unknown values), `level`,
   `provenance`, or a finite-number or nonempty-string `reference`, or an `L4` task without a rubric summing to
   `max_points`, makes `run_eval` raise before any request.
2. A `literature` provenance without a DOI is rejected.
3. Under `bench-standard-v1`, a repetition with all content checks passed and a failed `tool_called` check scores
   `max_points`; the opposite case scores by content only and is labelled `right_tool_wrong_answer`. L1–L3 require
   a content check; an L4 case with a valid rubric may have none. Its deterministic score is unavailable, and its
   final score requires a reviewer grade under that rubric, including through blind export, import and reporting.
4. Blind export and grade import work for one run and for three runs; the export includes the reference answer and
   holds no run label or model name.
5. A grade with `invented` scores 0 and the report shows the would-be score and the invented item.
6. The `report` subcommand prints one row per occupied domain × capability cell and per level, with time, tokens and
   tool calls in separate columns from the score.
7. `new_functions_report.py` produces the same comparison numbers as before for the existing spec 418 test fixtures.
8. Existing task files (`new_functions_tasks.json`, `long_multipart_tasks.json`, `example_tasks.json`) load and score
   as before.

## Required tests

- `backend/tests/test_bench_standard_422.py`: schema validation (criteria 1–2), outcome-only scoring (3), blind
  export/import for 1 and 3 runs (4), invention zeroing (5), per-cell report rows (6).
- Existing `backend/tests/test_new_functions_bench_418.py` and agent eval tests pass unchanged (7–8).

## Benchmark cases in the definition of done

This spec builds the standard itself; its 2–5 cases are the first `bench-standard-v1` sample file used by the tests:
three generic public cases (one L1 calculation, one L1 project-memory, one L4 with rubric and a missing-datum trap).

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated, `docs/MODULES.md` regenerated if the
module description changes. Medium risk (eval tooling with offline tests): CI green on the exact head and one severe
diff review.
