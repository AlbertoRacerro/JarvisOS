# 459 — Unreferenced symbols in Process, CAD and the assistant path

Status: merged
Depends on: none

## Goal

Top-level functions and classes in the Process, CAD and assistant modules that nothing in the repository or the
private pack calls are gone. Behaviour does not change.

## Why

Directive d5de §2 (clean-up before the C1–C9 walks, scope Process, CAD/CFD and the assistant tool path): delete what
is superseded. Each symbol below is left over from an earlier version whose callers were removed; a reader still has
to check whether it runs.

## Removes or replaces

Removes, with no replacement (each name occurs only at its own definition in `backend`, `frontend/src`, `scripts`,
`bench`, `e2e`, `eval` and `docs`, and not in the private pack):

- `backend/app/modules/process_stack/culture.py::_reachable`
- `backend/app/modules/process_stack/mixed.py::_flatten_state`
- `backend/app/modules/process_stack/optics_t2.py::source_geometry`
- `backend/app/modules/process_stack/editor_models.py::EditorUnavailableRead`
- `backend/app/modules/bluecad/evidence_verdict.py::_clean_reason`
- `backend/app/modules/ai/contracts.py::GateDecision`, `::AuthorityDecision`
- `backend/app/modules/ai/execution.py::_local_model`, `::_scaleway_ready`
- `backend/app/modules/ai/retrieval_owners.py::_records`
- `backend/app/modules/ai/routing/bridge.py::build_auto_decision` (callers use `build_auto_decision_bundle`)
- `backend/app/modules/ai/context_builder.py::ContextBudgetError`
- `backend/app/modules/ai/token_guard.py::metadata_with_reported_usage`
- Imports, constants and private helpers that become unused because of these deletions (for example `import os` in
  `execution.py`; any `optics_t2.py` helper left with no caller once `source_geometry` is gone).

## What you will see

Nothing changes in the interface; no direction notice is needed (supervisor-internal clean-up).

## Code facts checked at `7487f21d`

- `git grep -w <name>` returns only the defining file for every symbol listed above (`-w` treats `_` as a word
  character, so `build_auto_decision_bundle` does not match); a grep of the private pack for every name is empty.
- `optics_t2.py::build_layout` is also unreferenced in this repository but is imported by private-pack case scripts; it stays.
- `bio_models/cylinder.py::cylinder_response_average`, `::diffuse_field`, `::beam_field` are unreferenced but form the
  documented light-model kernel; they stay (outside this slice).
- `ai/egress_runtime.py::_release_before_network_strict` and `bluecad/evidence_egress.py::_current_lineage_sight` are
  unreferenced but sit in egress code (high risk); they stay (outside this slice).

## Scope

In scope: delete the listed symbols and what becomes unused because of it.

Out of scope (binding non-goals): any other edit, any rename, any change to result shapes, error codes or routes;
the symbols named as staying above.

## Files likely touched

The nine files named in "Removes or replaces".

## Design constraints

- Pure deletion: no line is added except where an import line must be shortened.
- No test is deleted or relaxed.

## Acceptance criteria

1. `git grep -nw` for each removed name returns nothing.
2. The net diff only deletes lines (plus shortened import lines).
3. Ruff, the mypy ratchet, and the backend suite pass in CI.

## Required tests

None new; the removed code had no caller and no test.

## Review

Adversarial review call 1 (reviewer prompt, 2026-12-07): GO, five minor points; accepted (named the follow-on unused
imports and helpers, recorded the pack grep and the `-w` note). No major problem, so call 2 is the GO itself.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated.
