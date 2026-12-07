# 448 — Headless steady-unit evaluator returns its outputs

Status: ready
Depends on: 447

## Goal

`PbrUnitT1Evaluator` returns `succeeded` with its declared outputs instead of failing on every request, and the
spec 447 checks run on it as well as on the kernel.

## Why

Spec 447 found that the headless steady-unit evaluator fails on every request: two output unit tokens in its
contract are rejected by the shared unit parser. Studies and comparisons that run the process unit through the
shared evaluator protocol need this evaluator to work. The physics underneath is already checked by 447 on the
kernel path; only the unit spelling at the boundary is broken.

## Code facts checked at `d639920e`

- `backend/app/modules/process_stack/pbr_adapter.py::PbrUnitT1Evaluator` builds outputs from `_OUTPUTS`, which
  declares `volumetric_productivity` as `kg/(m3*d)` and `circulation_flow_m3_h` as `m3/h`.
- `backend/app/modules/process_kernel/units.py::parse_unit_token` accepts semantic units and the spellings in
  `_PINT_UNIT_ALIASES` (for example `m3`, `kg/m3`), then plain Pint expressions; `m3/h` and `kg/(m3*d)` are in
  neither and are rejected as `unit_unknown`.
- `backend/tests/test_pbr_circulation_184.py` asserts the literal `_OUTPUTS` spelling `m3/h`.
- `backend/tests/test_physics_metamorphic_447.py` marks every adapter check `xfail(strict=True)` with reason
  `ADAPTER_BROKEN`.

## Scope

In scope:
- Add to `_PINT_UNIT_ALIASES` the spellings `m3/h`, `m3/s` and `kg/(m3*d)` mapped to their Pint expressions,
  keeping the repository's compact spelling as the one used in contracts.
- Remove the `ADAPTER_BROKEN` xfail markers and their helper from the 447 test file so the adapter rows run as
  ordinary tests.

Out of scope (binding non-goals):
- Changing the spelling in `_OUTPUTS`, any numerical result, or the kernel.
- A general rewrite of the unit parser (for example parsing every `m3` inside arbitrary expressions); spec FW-02
  style unit-convention work is a separate slice.

## Files likely touched

- `backend/app/modules/process_kernel/units.py`
- `backend/tests/test_physics_metamorphic_447.py`
- a focused unit test for the new aliases (existing units test file if one exists)

## Design constraints

- Each new alias resolves to the same Pint unit as its explicit `**` form.
- No existing alias changes meaning.

## Acceptance criteria

1. `parse_unit_token("m3/h")`, `parse_unit_token("m3/s")` and `parse_unit_token("kg/(m3*d)")` return the same
   unit as `meter**3/hour`, `meter**3/second` and `kilogram/(meter**3*day)`.
2. A valid `PbrUnitT1Evaluator` request (the 447 reference case) returns `succeeded` with all nine `_OUTPUTS`.
3. All 447 adapter checks pass without xfail markers, with the tolerances 447 states; any adapter check that
   still fails is reported in the PR and kept as a strict xfail with its measured spread.
4. `test_pbr_circulation_184.py` and `test_pbr_unit_170*.py` pass unchanged.

## Required tests

- Alias assertions for criterion 1.
- The 447 file with adapter markers removed.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, STATUS row moved to `merged` by the reconciliation.
