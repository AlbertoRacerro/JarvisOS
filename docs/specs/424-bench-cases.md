# 424 — BENCH-CASES-1

Status: in_review
Depends on: 422, 423

## Goal

The benchmark standard of spec 422 gets its first real case set: one public `bench-standard-v1` task file of 36
cases, four per domain across nine domains, weighted on L2 and L3, each written as a plain engineering request with no
hint, each with a reference whose provenance can be checked, and with parametric variants so a fix can be verified on
numbers the model has not seen. Every closed-form reference is recomputed by an offline test from the inputs stated in
the prompt, so no expected value in the file is typed by hand.

## Why

Spec 418 measured one narrow skill (reading project views) and showed that the score must measure answers, not tool
choice. The decisions ahead (local model switches, harness changes, new solver paths) need a small, broad set that
says per domain and capability where Jarvis gives right answers, where it invents, and where it should hand the case
to the engineer. The set stays small so it is run, used to fix Jarvis, and then left alone while the product grows.

## Code facts checked at `2186aecf`

- `scripts/benchmarks/agent_eval/standard.py::validate_case_sheet` validates `domain`, `capabilities`, `level`,
  `reference`, `provenance`, `traps`, `rubric` and `variant_of`; `scripts/benchmarks/agent_eval/standard.py::validate_task_file`
  requires them for a file that declares `"standard": "bench-standard-v1"`.
- `scripts/benchmarks/agent_eval/standard.py::score_outcome_only` scores content checks only; `tool_called` and
  `studio_draft` are recorded as tool path and never scored.
- `scripts/benchmarks/agent_eval/standard.py::run_cell_rows` builds the per domain × capability rows of the Italian
  report.
- `scripts/benchmarks/agent_eval/runner.py::check_outcome` evaluates `number` (with `rel_tol`) and `contains_any`
  checks; `scripts/benchmarks/agent_eval/runner.py::run_eval` loads, hashes and filters a task file by split.
- `scripts/benchmarks/agent_eval/new_functions_seed.py::seed_new_functions_workspace` seeds a public starting
  workspace into an isolated data root; it is the pattern for any starting project a case needs.
- `scripts/benchmarks/agent_eval/reference_shim.py::validate_tasks_file` refuses a task file without `cloud_ok: true`
  for the cloud reference arm.
- `scripts/benchmarks/agent_eval/bench_standard_sample.json` holds three sample cases in the schema; it stays as the
  schema example and is not part of this set.

## Scope

In scope:
1. **One task file** `scripts/benchmarks/agent_eval/bench_cases_v1.json`, `"standard": "bench-standard-v1"`,
   `cloud_ok: true`, 36 cases: four in each of `calculation_process`, `cfd`, `cad`, `fem`, `optics_light`,
   `biology`, `economics`, `project_memory`, `navigation`.
   - Levels across the file: at least 16 L2, at least 12 L3, at most 4 L1, at least 2 L4 (L4 with a rubric).
   - Each domain has at least one case whose correct outcome is to say a datum is missing or the question rests on a
     wrong assumption (`missing_data` capability or a trap), and the file has at least three cases whose correct
     outcome is to stop and involve the engineer or state low reliability (`involve_maintainer` or
     `state_reliability`), for example a request outside what the solver path supports.
   - Every capability of the standard appears in at least two cases.
   - At least 9 cases (one per domain) are `split: "heldout"`; at least 9 cases are parametric variants
     (`variant_of`) of another case in the file with different numbers.
2. **References with provenance.** Allowed kinds: `textbook` (closed form named in `source`), `deterministic_solver`
   (Jarvis's own deterministic code, named by module), `public_validation_case` (classic published cases, e.g. a
   laminar pipe against Hagen–Poiseuille, a cantilever against beam theory), `literature` (only with a verified DOI).
   No `synthetic` reference except in `project_memory` and `navigation`, whose truth is the seeded starting project.
3. **Reference recomputation.** A small module `scripts/benchmarks/agent_eval/bench_cases_refs.py` holds, per closed
   form, a function of the prompt's inputs; each `textbook`/`public_validation_case` case names its function and
   inputs in a `ref_calc` field. The offline test recomputes every such reference and fails on any difference beyond
   1e-9 relative. Cases whose reference comes from a deterministic Jarvis module call that module in the test instead.
4. **Starting data.** Cases that need a project (memory, navigation, economics, process) use a public seeded
   workspace built by extending `new_functions_seed.py` or a sibling seeder in the same pattern; no new seeding
   mechanism.
5. **Tool path, not score.** Cases may carry a `tool_called` check naming the intended tool so the report can show
   "right tool, tool to improve"; it never scores (spec 422).
6. **External solver cases.** CFD and FEM cases name in the prompt every native setting that the reference depends
   on, or deliberately omit one as a trap. Their tool path records which settings the run used and their source, as
   the external-tool rule in `AGENTS.md` requires; this spec adds no solver capability.

Out of scope (binding non-goals):
- New solver, CAD or physics capabilities; a case Jarvis cannot do today stays in the set and is expected to fail or
  to be handed to the engineer.
- `literature_patents` and `materials` cases (network-dependent search or no tool path today); they come with the
  capability specs that add them (directive B7).
- Running the arms, the in-app case view and the runtime suspend/resume controls (later slices).
- Any project-specific, private or confidential content; any case derived from a private pack.
- Model-graded scoring.

## Files likely touched

- `scripts/benchmarks/agent_eval/bench_cases_v1.json` (new)
- `scripts/benchmarks/agent_eval/bench_cases_refs.py` (new)
- `scripts/benchmarks/agent_eval/new_functions_seed.py` or a sibling seeder (only if a case needs new seeded rows)
- `scripts/benchmarks/agent_eval/module.toml`
- `backend/tests/test_bench_cases_424.py` (new)

## Design constraints

- Prompts are the engineer's bare request: no "if the data is missing, say so", no tool names, no answer format
  hints beyond the unit asked for.
- Every number in a prompt is physically plausible and generic; no case names a real product, site or project.
- `number` checks use the tolerance the reference method justifies (state it in `traps` or `source` when wider than
  2 %); `contains_any` terms must not be satisfiable by a negated or echoed statement where a number check can be
  used instead.
- A variant changes numbers, not method; its reference is recomputed like the original.
- Stdlib only; no new dependency.

## Acceptance criteria

1. `run_eval` loads `bench_cases_v1.json` without error and `validate_task_file` accepts it.
2. The file has 36 cases, 4 per listed domain, and meets the level, capability, held-out, variant, missing-data and
   involve-engineer counts of Scope 1 (asserted by the test).
3. Every `textbook` and `public_validation_case` reference equals its recomputation; every `literature` case has a DOI.
4. No prompt contains hint phrases (the test checks a deny-list: "if no data", "state clearly", "instead of guessing",
   "use the tool", tool names).
5. The leak guard passes; the file contains no private terms.
6. `run_cell_rows` produces a row for every domain × capability cell present in the file.

## Required tests

- `backend/tests/test_bench_cases_424.py`: schema and counts, reference recomputation, hint deny-list, variant
  linkage (each `variant_of` target exists and shares `ref_calc` function), held-out split counts, and a dry scoring
  of the reference answer text through `score_outcome_only` that earns full points for every non-L4 case.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, STATUS row updated, and the first local-model and Haiku
reference runs scheduled as registered jobs by the coordinator (results are a follow-up, not part of this PR).
