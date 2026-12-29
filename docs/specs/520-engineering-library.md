# 520 — Engineering library, first slice: heat transfer and pressure drop in a round tube

Status: in_review
Depends on: none
Per il maintainer: Jarvis ha una libreria di formule di ingegneria che trova da solo e calcola, con fonte, limiti di validita e un esempio per ognuna.

## Goal

A structured library of standard formulas, found by words and calculated for the values the user gives, with one broker tool
(`jarvis_formulas`) and one import in `jarvis_python`. First slice: friction, entry lengths, laminar and turbulent Nusselt
correlations, helical coils, outlet temperature with an isothermal wall and fouling, with three kinds of honest levels.

## Why

A local model needs to find the right correlation, see its validity range and use it without copying it from memory. What
tells similar formulas apart (regime, geometry, assumption) is shown with the answer.

## Removes or replaces

Nothing is removed. The static bench cards (`engineering/bench_cards.py`) and method sheets (`consult/method_sheets.py`) stay;
problem types link to the method sheets instead of copying them.

## What you will see

Nothing in the interface yet: the chat gets one more tool, and calculation scripts can import the library.

## Code facts checked at `3fa8878e`

- `backend/app/modules/studio_runtime/runtime.py::_args` builds the bubblewrap command; the library is bound read-only at `/opt/lib/engineering_library`.
- `backend/app/modules/studio_runtime/worker.py::main` adds `/opt/lib` to `sys.path` before running the user code.
- `backend/app/modules/agents/hermes/supervisor.py::dispatch_tool` dispatches session-scoped tools without a grant, as for `jarvis_consult_read`.

## Capability map entries touched

`engineering_library` module: `backend-only` (tool and import; no route, no screen).

## Risk

High: it changes the calculation sandbox (a read-only bind mount and one `sys.path` entry). The package imports nothing from
`app`. The tests run it in the real sandbox, also that it cannot be written to.
