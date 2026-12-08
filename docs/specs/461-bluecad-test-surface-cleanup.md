# 461 — BLUECAD-TEST-SURFACE-CLEANUP-1

Status: ready
Depends on: none

## Goal

Keep the BlueCAD candidate ledger and FEM verification package focused on their runtime owners. Tests retain the same fake adapter and verification assertions without importing a test fake from production persistence code or a re-export-only verification module.

## Why

The CAD/CFD senior review found two test-only structures in production paths. Removing them reduces production code to read before the C1–C9 walks while preserving the live candidate ledger and the FEM verification battery. This is a low-risk cleanup kept separate from the CFD admission fix, which has its own user-visible proof and direction check.

## Removes or replaces

- Remove `ScriptedFakeBluecadAdapter` from `ledger.py`; place the same offline fake in `backend/tests/bluecad/scripted_adapter_support.py` and change its test imports.
- Delete the `fem_verification.py` re-export façade; tests import the owning verification modules directly.

## Code facts checked in the implementation diff from `3196529e`

- `backend/tests/bluecad/scripted_adapter_support.py::ScriptedFakeBluecadAdapter` is imported by six BlueCAD test files; no production caller was found by a repository search across backend, frontend, scripts and e2e.
- `backend/app/modules/bluecad/fem_verification_runner.py::run_fem_verification_battery` is imported directly by the real-tool battery tests and does not depend on the façade.
- `backend/app/modules/bluecad/fem_verification_parsers.py::parse_inp_mesh` was re-exported by the deleted façade and is now imported directly by its tests.
- `backend/app/modules/bluecad/fem_verification_analytics.py::beam_tip_displacement` was re-exported by the deleted façade and is now imported directly by its tests.
- `backend/app/modules/bluecad/fem_verification_common.py::FemVerificationError` was re-exported by the deleted façade. A repository search found façade imports only in `test_fem_verification.py`, `test_fem_verification_parser_real_inp.py` and `test_fem_verification_real_tools.py`; no production caller, documentation reference or frozen conformance test was found. External imports outside this repository were not checked.

## Scope and constraints

- Move the fake without changing its responses, token usage, error behavior, lazy contract import or test assertions. Its current importers are `test_023_adversarial_proposal_corpus.py`, `test_alpha_real_tools.py`, `test_loop_sim_wire.py`, `test_loop_stage2.py`, `test_loop_structural_contract.py` and `test_loop_structural_repair.py`. Split the mixed `ledger.py` import in `test_alpha_real_tools.py`. No paid provider is used.
- Preserve every FEM verification implementation module, battery, fixture and numerical assertion. Tests import from the original owner modules.
- Remove the façade only after a repository-wide caller check at the implementation head. Regenerate `docs/MODULES.md` with `scripts/gen_modules.py`, then check for generator drift.
- Do not alter CAD, FEM, CFD, or AI runtime behavior, public routes, settings, or data schemas.

## Acceptance criteria

1. No production module defines or imports the scripted fake; all existing BlueCAD fake-adapter tests pass unchanged in behavior.
2. No `fem_verification.py` façade remains; FEM verification tests and the real-tool battery import their owner modules and pass.
3. The PR reports before and after repository and production code/file counts without imposing an artificial net target. It adds no runtime dependency or behavior.

## Required evidence

- Focused offline BlueCAD loop and FEM verification tests, including `test_fem_verification.py`, `test_fem_verification_parser_real_inp.py`, `test_fem_verification_real_tools.py`, `test_fem_verification_battery.py` and `test_fem_verification_battery_real_tools.py`; real-tool-marked tests may skip when the tool is absent, without changing their assertions or marks.
- Ruff, generated module index check and CI on the exact head; severe diff review before merge.
- No browser walk is required because the UI and runtime paths are unchanged.

## Adversarial review response

Call 1: the reviewer found no P0 and identified three P1 scope/claim issues and four P2 precision issues. Accepted: the numerical cleanup criterion was removed; the fake's six importers and concrete test-support destination are named; the façade's stated public purpose and the absence of repository consumers or documentation are recorded, with external use unverified; actual façade importers and required tests are named; the module generator command is explicit. The workbench harness note was removed as out of scope. I retain a separate low-risk cleanup because combining test-only removal with the CFD admission guard would widen that safety change and its browser proof. The final count is evidence, not a goal to game.
Call 2: GO. No P0/P1 blocker remained. The owner modules for each façade name are already visible in its import blocks; the implementer should use those imports directly. Battery tests were added to the evidence list.
