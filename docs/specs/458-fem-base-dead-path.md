# 458 — FEM base dead path

Status: in_review
Depends on: none

## Goal

The CalculiX FEM adapter has one solve path. The superseded first solve path in `fem_adapter_base.py`, its own
deck writer and mesh parser, and the run-time monkeypatch that swapped its reaction parser are gone. Behaviour of
the live solve (pressure-aware deck, solid solver mesh, reaction resultant) does not change.

## Why

Directive d5de §2 (CAD/CFD clean-up before the C1–C9 walks): delete what is superseded by a better version.
`fem_adapter.py` wraps `fem_adapter_base.py` and replaces its solve, deck and mesh parsing; the base copies are
still there and a reader has to work out which one runs. The base reaction parser is replaced at import time by
assigning into the base module.

## Removes or replaces

- `fem_adapter_base.py::solve_static_analysis`, `::_deck_text`, `::_parse_mesh` (no production or test caller; the live versions are in `fem_adapter.py` and
  `fem_pressure_integration.py`), and the base's own synthetic-only `::_parse_reactions`, which is overwritten at import
  by the hardened native/synthetic parser in `fem_reactions.py` and so never runs.
- The module-global hook assignment `_base._parse_reactions = _parse_reactions` in `fem_adapter.py`: the base imports
  `_parse_reactions` from `fem_reactions.py` directly.
- Unused re-export aliases at the bottom and top of `fem_adapter.py` that nothing imports.
- Base-only constants and imports that become unused.

## Code facts checked at `cd8c96d6`

- `backend/app/modules/bluecad/fem_adapter.py::solve_static_analysis` is the solve used by `loop.py`, `fem_verification_runner.py` and `engineering/bench.py`.
- `backend/app/modules/bluecad/fem_adapter_base.py::solve_static_analysis` has no caller outside its own module.
- `backend/app/modules/bluecad/fem_adapter_base.py::_deck_text` is called only by the base `solve_static_analysis`; the live deck is `backend/app/modules/bluecad/fem_pressure_integration.py::_deck_text`.
- `backend/app/modules/bluecad/fem_adapter_base.py::_parse_mesh` is called only by the base `solve_static_analysis`; tests and the live solve import `backend/app/modules/bluecad/fem_pressure_integration.py::_parse_mesh` through `fem_adapter`.
- `backend/app/modules/bluecad/fem_adapter_base.py::_parse_outputs` calls the module-global `_parse_reactions`, which `fem_adapter.py` overwrites with `backend/app/modules/bluecad/fem_reactions.py::_parse_reactions`; `fem_reactions.py` imports only the standard library.
- `backend/app/modules/bluecad/fem_adapter_base.py::append_tier3_checks` and `::_parse_outputs` stay; they are used through `fem_adapter.py`.
- `fem_pressure_integration.py` uses `_artifact_map`, `_integer_values`, `_parse_header`, `_require_element_set`, `_require_node_set` from the base; these stay.

## Scope

In scope:
- Delete the items listed above; import `_parse_reactions` from `fem_reactions` in the base.
- Keep every name that `fem_adapter` is imported for today by tests or production
  (`solve_static_analysis`, `append_tier3_checks`, `_parse_reactions`, `_parse_mesh`, `ToolRegistryError`,
  `resolve_tool`, `run_tool`, `_artifact_map`, `_error`, `_ERROR_PATTERN`, `_DIVERGED_PATTERN`, `_parse_outputs`).

Out of scope (binding non-goals):
- Merging the two modules into one file, renaming modules, or changing any result shape, error code or deck text.
- Any change to `fem_pressure_integration.py` beyond removing what becomes unused.

## Files likely touched

- `backend/app/modules/bluecad/fem_adapter_base.py`
- `backend/app/modules/bluecad/fem_adapter.py`

## Design constraints

- No behaviour change: the same deck text, results and error codes for the same inputs.
- The string `"SOLVE_DIVERGED"` must stay present in `fem_adapter.py` or `fem_adapter_base.py`
  (`test_engineering_evaluator_contracts.py` reads both files).
- No test is deleted or relaxed. Tests are not edited unless a test imports a removed name, which none does today.

## Acceptance criteria

1. `git grep -n "def solve_static_analysis\|def _deck_text\|def _parse_mesh" backend/app/modules/bluecad/fem_adapter_base.py` returns nothing.
2. `git grep -n "_base._parse_reactions =" backend/` returns nothing.
3. The net diff deletes lines and adds none outside the import change.
4. `backend/tests/bluecad/test_fem_adapter.py`, `test_pressure_mapping*.py`, `test_mesh_adapter.py`, `test_loop_*`,
   `test_pressure_solver_mesh.py`, `test_fem_solver_mesh_format.py`, `test_fem_verification_real_tools.py`,
   `backend/tests/test_engineering_bench.py`, `test_engineering_evaluator_contracts.py` and
   `test_283_bench_agent_tools.py` pass; ruff and the mypy ratchet pass.

## Required tests

- None new: the existing FEM tests cover the live path. The removed code had no test.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated.
