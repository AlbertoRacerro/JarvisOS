# NNN — <Title>

Status: draft
Depends on: <spec numbers or "none">
Per il maintainer: <one plain-Italian sentence, at most 160 characters, saying what the work is for; no numbers,
ids, code or file names. The Slack digest shows it.>

## Goal

One paragraph: what exists after this slice that did not exist before.

## Why

2–4 lines linking the slice to strategy. Enough for an agent to make small in-scope
judgment calls correctly.

## Removes or replaces

What this slice deletes or supersedes (code, specs, documents), or why nothing.

## What you will see

Only when the maintainer will see the result: three plain Italian lines, what he sees at the end and where he clicks
(`docs/PROCESS.md` section 3 rule 8). Otherwise delete this section.

## Code facts checked at `<commit>`

The facts about existing code this spec relies on, one per line, each naming its symbol as a backticked
`<path>::<Symbol>` or `<path>::<Class>.<method>` reference (for example a function in `scripts/<tool>.py`).
For a `ready` spec numbered 270 or higher, `scripts/check_code_facts.py` (CI) fails when a reference no longer
resolves. `python scripts/code_index.py <path>` lists the symbols of a file or directory with their lines.

- `<path>::<Symbol>` does ...

## Capability map entries touched

The `docs/MODULES.md` capability-map rows (backend module, route, AI capability or declared backend-only item) this
spec adds or changes, and the state each should have after it (`wired`, or `backend-only` with its reason). Specs
from 481 on fill this section; write "none" when no backend capability changes.

- `<backend module or "METHOD /path">`: ...

## Scope

In scope:
- ...

Out of scope (binding non-goals):
- ...

## Files likely touched

Verify against actual code before starting; report conflicts instead of guessing.

- `path/one`
- `path/two`

## Design constraints

- Hard requirements the implementation must respect (schema shapes, invariants,
  patterns to follow, things that must NOT change).

## Acceptance criteria

Checkable statements. Each one must be objectively verifiable from the diff or a test.

1. ...
2. ...

## Required tests

- Concrete tests to add, offline-only, using fake providers/fixtures.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated,
summary written.
