# 431 — Quantity-aware benchmark scoring

Status: ready
Depends on: 422, 424

## Goal

Score physical quantities as numbers with compatible units, then rescore saved benchmark answers without rerunning models. Keep score versions separate so earlier results remain auditable.

## Code facts checked at `04a95190`

- `scripts/benchmarks/agent_eval/runner.py::_check_number` accepts a matching bare number anywhere in an answer; `_check_contains_any` compares literal lowercase substrings. Thus `mm^2` misses `mm²`, and a number paired with a wrong unit can pass two separate checks.
- `scripts/benchmarks/agent_eval/standard.py::score_outcome_only` reuses `runner.check_outcome`; saved `results.json` files retain answers, task ids and repetition ids. The public `bench_cases_v1.json` has nine quantity/unit check pairs, including area, volume, irradiance, pressure, displacement and velocity.
- Pint 0.25.3 is already pinned in `backend/requirements.txt`; the eval package currently uses the standard library.

## Scope

1. Add a versioned `quantity` content check with a reference value, reference unit and tolerance. Parse a number adjacent to its unit, accepting common Unicode superscripts and equivalent Pint units. Require dimensional compatibility and compare converted magnitudes. Reject a matching number attached to an incompatible unit and a unit mentioned elsewhere in prose. Preserve the existing `number` and ordinary `contains_any` checks for non-quantity content.
2. Replace the paired number plus unit-string checks in the public case set where the reference is a physical quantity. Keep each case's prompt, reference calculation, variant relation and expected physical value true. Add focused tests for `mm²`/`mm^2`, `m³`/`m^3`, `W/m²`/`W/m^2`, compatible conversions, wrong dimensions, and separate number/unit mentions.
3. Give this checker a new score version. Rescore saved answers from specs 418, 421, 424 and the full Claude Code reference arm where public inputs permit it; preserve original result files. Write the new per-arm scores, denominators, changed repetitions and network/access labels to the control area. Mark unavailable answers or mismatched task hashes explicitly. Do not compare unlike case sets as one mean.
4. Revisit the 421 default decision using corrected scores and blind answer grades. Report quality first; time, tokens and tool counts remain descriptive. Do not enable the default from automatic scores alone.

## Boundaries

- No model rerun, no changed engineering reference answer, no private task text or answer in the public repository.
- No dependence on words alone for quantity correctness; leave qualitative rubric grading to reviewers.
- Reuse installed Pint. Do not add a dependency or alter product calculation paths.

## Acceptance

- Focused offline tests prove Unicode and equivalent-unit parity, wrong-unit rejection, and no regression of non-quantity checks.
- Existing public reference-answer tests pass with the revised cases; the saved-run rescore can be reproduced from the recorded task file and result files without editing either.
- A reviewer can identify every changed score and its cause; incomplete or unavailable evidence is labelled rather than inferred.
- Lint and exact-head CI pass. Medium risk: coordinator diff review before merge.
