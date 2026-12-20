# 493 — Commitment register for maintainer requirements (`COMMITMENT-REGISTER-1`)

Status: ready
Depends on: none
Per il maintainer: un registro unico delle richieste e delle regole, con stato fatto solo su prova, così nessuna richiesta vecchia esce dalla vista.

## Goal

After this slice a single append-only register of maintainer requirements exists outside the repository, written only
through one locked command-line tool. Each requirement is a short, never-edited unit (a `task` or a `rule`) linked to
its origin directive(s); tasks sit in ordered lanes and become done only with proof. A deterministic intake check
refuses to save the intake of a directive unless every point of it is linked. The recovery packet shows all live rules
and the first open tasks of each lane instead of the last four directives.

## Why

The control ledger holds a few hundred directives, all `accepted`, none ever done, and the recovery packet shows only
the latest four, cut to 160 characters. Older asks and standing rules fall out of view, so work the maintainer believes
is queued is invisible to the coordinator. A register with a done state, proof and per-lane order makes the queue one
readable place and lets later cycles drive from it.

## Removes or replaces

Replaces the "Maintainer directives (latest first)" four-entry block of the recovery packet with a register block when
the register exists (the old block stays as a fallback when the register file is absent, so tests and fresh machines
keep working). Nothing else is deleted; directives stay in the ledger as the origin record.

## Code facts checked at `7cbc76c4`

- `scripts/devctx.py::default_env` resolves the control directory from `JARVIS_CONTROL_DIR` (default
  `~/jarvis-control/work`); the register file lives under that directory.
- `scripts/devctx.py::append_entry` appends one JSON line under an exclusive `fcntl.flock`; the register tool follows
  the same locking pattern.
- `scripts/devctx.py::render` prints the directive block from `directives[-4:]`; this is the block replaced.
- `scripts/devctx.py::record_directive` records a directive's full text to a file and a ledger entry with its id; the
  register cites those ids as origins.
- `scripts/devctx.py::build_packet` assembles the packet dictionary that `render` prints.

## Capability map entries touched

none (developer tooling under `scripts/`, no backend capability).

## Scope

In scope:
- `scripts/commitments.py`: a stdlib-only CLI over an append-only JSON-lines event file
  `<control>/commitments/events.jsonl`, every write under an exclusive file lock, current state recomputed from events.
- Requirement fields: `id` (stable, generated), `kind` (`task` | `rule`), `text` (1–3 lines, at most 400 characters),
  `origins` (one or more directive/decision ids), `lane` and `position` for tasks, `done_criterion` for tasks,
  optional `specs` (spec numbers linked, state read from `docs/specs/STATUS.md`, never copied), `status` derived:
  `open`, `unverified`, `done`, `superseded`. Rules never become done.
- Commands: `add` (one requirement), `intake <directive-id> <intake.json>`, `next [--lane L] [--limit N]`,
  `done <req-id> --pr N --guard <test-id-or-capability-row>` (or `--test <test-id>` for non-PR work), `reopen <req-id>
  --reason`, `supersede <new-id> --replaces <ids> --reason`, `move <req-id> --lane L --after <req-id>` (records the
  directive id that authorises the move), `show <req-id>`, `list [--status S] [--lane L]`, `rules`.
- Intake file: one entry per numbered point of the directive, each `{"point": "...", "link": "new" | "covered" |
  "replaces", "requirement": {...} | "covered_by": id | "replaces": [ids], "reason": "..."}`. The tool refuses to save
  (exit non-zero, nothing written) unless the set of points equals the set the caller declares for that directive and
  every point has a valid link; `covered` and `replaces` must cite existing live requirement ids.
- `done` refuses without proof: a PR number that `gh pr view` reports `MERGED` (injected function in tests), plus a
  non-empty guard reference; the proof is stored in the event.
- Ordering: no numeric priorities; a task added without a position goes to the end of its lane.
- `devctx.py recover`: when the register file exists, print "Live rules" (short form, all) and "Open tasks" (first
  three per lane, in order) and "New since last cycle" (requirements added after the latest coordinator note), and drop
  the four-directive block; otherwise keep the current block unchanged.

Out of scope (binding non-goals):
- Migrating the existing directives into the register (next slice, R15), the second-family intake review, the nightly
  guard re-check, the weekly staleness list, the Italian digest and the Coding-screen page.
- Any database, service, network call (other than the injected `gh` lookup) or new dependency.
- Writing private directive text into the repository; tests use synthetic directives.

## Files likely touched

- `scripts/commitments.py` (new)
- `scripts/devctx.py` (recovery block)
- `backend/tests/test_commitments_register.py` (new; next to `backend/tests/test_devctx.py`)
- `docs/PROCESS.md` (one line: the register drives the queue once migrated)

## Design constraints

- Append-only: no command rewrites or deletes an existing line; a requirement's `text` cannot change after `add`
  (there is no code path that edits it; supersede creates a new requirement).
- State is a pure function of the event file: replaying the same file gives the same state.
- Concurrent writers (two processes appending at once) cannot interleave partial lines or lose events.
- A malformed line is reported and skipped by readers, never silently repaired by rewriting the file.
- The tool never prints or stores secrets; the existing `devctx.py` secret finder is reused on requirement text.

## Acceptance criteria

1. `add`, `show`, `list`, `next`, `rules` work on a temporary control directory; state replays identically from the file.
2. Two processes appending 200 events each concurrently yield 400 well-formed events and the expected state (test).
3. No command edits or removes an existing requirement's text; `supersede` keeps the old requirement, marked
   `superseded` with the new id and reason (test enumerating every command).
4. `intake` saves when every declared point is linked and rejects, writing nothing, a deliberately incomplete intake
   or one citing a non-existent requirement (test).
5. `done` refuses without a merged PR or test reference and without a guard; succeeds with both; `reopen` returns it
   to `open`; rules refuse `done` (tests).
6. `devctx.py recover` with a register file shows live rules and open tasks, including those from directives older
   than the latest four; without the file it prints the current directive block unchanged (tests).

## Required tests

- Offline unit tests for criteria 1–6 with a temporary `JARVIS_CONTROL_DIR`, a fake `gh` lookup and synthetic
  directive ids; a real multi-process concurrency test (no mock of the lock).

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated, summary written.
