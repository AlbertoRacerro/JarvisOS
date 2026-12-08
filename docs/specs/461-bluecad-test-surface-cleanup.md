# 461 — BLUECAD-TEST-SURFACE-CLEANUP-1

Status: draft
Depends on: none

## Goal

Keep the BlueCAD candidate ledger and FEM verification package focused on their runtime owners. Tests retain the same fake adapter and verification assertions without importing a test fake from production persistence code or a re-export-only verification module.

## Why

The CAD/CFD senior review found two test-only structures in production paths. Removing them reduces the code read for the C1–C9 walks while preserving the live candidate ledger and the FEM verification battery.

## Removes or replaces

- Remove `ScriptedFakeBluecadAdapter` from `ledger.py`; place the same offline fake in BlueCAD test support and change its test imports.
- Delete the `fem_verification.py` re-export façade; tests import the owning verification modules directly.
- Keep `workbenchStateHarness.ts` for this slice: its assertions are not registered in the frontend build, but deleting them without an equivalent executed test would discard evidence. No production behavior replaces them here.

## Code facts checked at `9fcbca8f`

- `backend/app/modules/bluecad/ledger.py::ScriptedFakeBluecadAdapter` is imported by BlueCAD tests; no production caller was found by a repository search.
- `backend/app/modules/bluecad/fem_verification_runner.py::run_fem_verification_battery` is imported directly by the real-tool battery tests and does not depend on the façade.
- `backend/app/modules/bluecad/fem_verification_parsers.py::parse_inp_mesh` is re-exported by the façade and can be imported directly by its tests.
- `backend/app/modules/bluecad/fem_verification_analytics.py::beam_tip_displacement` is re-exported by the façade and can be imported directly by its tests.

## Scope and constraints

- Move the fake without changing its responses, token usage, error behavior, or test assertions. No paid provider is used.
- Preserve every FEM verification implementation module, battery, fixture and numerical assertion. Tests import from the original owner modules.
- Remove the façade only after a repository-wide caller check at the implementation head. Update any module index generated from this deletion.
- Do not alter CAD, FEM, CFD, or AI runtime behavior, public routes, settings, or data schemas.

## Acceptance criteria

1. No production module defines or imports the scripted fake; all existing BlueCAD fake-adapter tests pass unchanged in behavior.
2. No `fem_verification.py` façade remains; FEM verification tests and the real-tool battery import their owner modules and pass.
3. Repository code and file counts decrease. The PR reports before and after counts and shows no new runtime dependency.

## Required evidence

- Focused offline BlueCAD loop and FEM verification tests, including `test_fem_verification_parser_real_inp.py`.
- Ruff, generated module index check and CI on the exact head; severe diff review before merge.
- No browser walk is required because the UI and runtime paths are unchanged.
