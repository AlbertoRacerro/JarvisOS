# 493 — Commitment register for maintainer requirements (`COMMITMENT-REGISTER-1`)

Status: ready
Depends on: none
Per il maintainer: un registro unico delle richieste e delle regole, con stato fatto solo su prova, così nessuna richiesta vecchia esce dalla vista.

## Goal

After this slice a single append-only register of maintainer requirements exists outside the repository, written only
through one locked command-line tool. Each requirement is a short, never-edited unit (a `task` or a `rule`) linked to
its origin directive(s); tasks sit in ordered lanes and become done only with verifiable proof. A deterministic intake
check verifies every numbered point directly against the source ledger and full directive text (and enforces
conservative source coverage for legacy unnumbered directives), rejecting incomplete or duplicate intakes. The recovery
packet shows all live rules without budget truncation, open and unverified tasks per lane, and any active directives
still pending intake so no directive disappears before migration or intake completes.

## Why

The control ledger holds a few hundred directives, all `accepted`, none ever done, and the recovery packet shows only
the latest four, cut to 160 characters. Older asks and standing rules fall out of view, so work the maintainer believes
is queued is invisible to the coordinator. A register with a done state, proof and per-lane order makes the queue one
readable place and lets later cycles drive from it.

## Removes or replaces

Replaces the `"Maintainer directives (latest first)"` four-entry block of the recovery packet with the register blocks
when the register exists (keeping any unintaken active ledger directives visible in `"Unintaken directives (pending intake)"`
until each directive has an intake record, and keeping the old block unchanged as a fallback when the register file is
absent). Nothing else is deleted; directives stay in the ledger as the origin record.

## Code facts checked at `7cbc76c4`

- `scripts/devctx.py::default_env` resolves the control directory from `JARVIS_CONTROL_DIR` (default
  `~/jarvis-control/work`); the register file lives under that directory.
- `scripts/devctx.py::append_entry` appends one JSON line under an exclusive `fcntl.flock`; the register tool follows
  the same locking pattern.
- `scripts/devctx.py::render` prints the directive block from `directives[-4:]`; this is the block replaced once
  directives are intaken.
- `scripts/devctx.py::record_directive` records a directive's full text to a file and a ledger entry with its id; the
  register cites those ids as origins and `intake` verifies the full directive text from this ledger record.
- `scripts/devctx.py::read_ledger` reads `ledger.jsonl` entries used as the independent source for directive intake.
- `scripts/devctx.py::build_packet` assembles the packet dictionary that `render` prints.
- `scripts/devctx.py::find_secret` checks text against secret patterns and is reused on requirement text.

## Capability map entries touched

none (developer tooling under `scripts/`, no backend capability).

## Scope

In scope:
- `scripts/commitments.py`: a stdlib-only CLI over an append-only JSON-lines event file
  `<control>/commitments/events.jsonl`, every write under an exclusive file lock, current state recomputed from events.
- Requirement fields: `id` (stable, generated), `kind` (`task` | `rule`), `text` (1–3 lines, at most 400 characters),
  `origins` (one or more directive/decision ids), `lane`, `position`, and `surface` (`non-ui` | `ui`) for tasks,
  `done_criterion` for tasks, optional `specs` (spec numbers linked, state read from `docs/specs/STATUS.md`, never
  copied), `status` derived: `open`, `unverified`, `done`, `superseded`. Rules never become done.
- Commands: `add` (one requirement, optional `--surface ui|non-ui`), `intake <directive-id> <intake.json>`,
  `next [--lane L] [--limit N]` (returns `open` and `unverified` tasks in lane order),
  `done <req-id> --pr N --guard <guard-ref> (--test <path>::<name> | --ui-evidence <ref> --ai-evidence <ref>)`,
  `reopen <req-id> --reason`, `supersede <new-id> --replaces <ids> --reason`,
  `move <req-id> --lane L --after <req-id>` (records the directive id that authorises the move),
  `show <req-id>`, `list [--status S] [--lane L]`, `rules`.
- Intake verification: one entry per point of the directive, each `{"point": "...", "link": "new" | "covered" |
  "replaces", "requirement": {...} | "covered_by": id | "replaces": [ids], "reason": "..."}`.
  - Rejects duplicate intake for any directive that already has an intake record (replay also preserves the first
    intake record rather than overwriting it).
  - Looks up `<directive-id>` in `<control>/ledger.jsonl` and verifies the full directive file (including `sha256` when
    recorded). When the full directive contains numbered points (including `D1`–`D11`, `R`-numbered, `§`-numbered, or
    integer-numbered points), extracts each point label and body independently from the directive text, rejects any intake
    whose entries omit, add, or mismatch extracted points (never trusting caller `declared_points` alone), and requires
    independently anchored linked requirement content per source point so trivially unrelated numbered links are rejected
    while keeping semantic judgement with the coordinator (no claim of semantic certainty). For legacy unnumbered
    directive text, extracts substantive bullets/paragraphs/clauses and verifies conservative independent source coverage
    against the linked requirements.
  - `covered` and `replaces` must cite existing live requirement ids.
- `done` proof gate:
  - Requires a merged PR (`--pr N` reported `MERGED` by `gh pr view`, plus explicit linkage covering the requirement:
    explicit requirement id or origin id in PR metadata, or an unambiguous linked spec reference in `STATUS.md` or PR
    metadata — never bare digits, shared file paths, or bag-of-words overlap) AND a valid `--guard` resolved in `--repo`
    (an existing test/check file or symbol, or a capability row/module in `docs/MODULES.md`).
  - For non-UI tasks, requires a verifiable named test (`--test <path>::<test_name>`) resolved in `--repo`.
  - For UI tasks (`--surface ui`, `ui`/`frontend` lane, or `--ui`), requires actual successful UI execution evidence
    (`--ui-evidence`, such as a passing walk evidence directory or execution report — never mere script presence and
    never requiring committing private proof to the public repository) and AI reachability evidence (`--ai-evidence`).
  - Arbitrary non-empty strings for `--test`, `--guard`, `--ui-evidence`, or `--ai-evidence` are rejected.
- Ordering: no numeric priorities; a task added without a position goes to the end of its lane.
- `devctx.py recover`: when the register file exists, print `"Live rules"` (all live rules, never dropped by default
  budget truncation), `"Open tasks"` (first three `open` or `unverified` tasks per lane, in order, flagging
  `[UNVERIFIED]`), `"New since last cycle"` (requirements added after the latest coordinator note), and
  `"Unintaken directives (pending intake)"` rendering all pending directive IDs (including `>10` pending directives and
  when many lanes exceed the default character budget) whenever any active ledger directive lacks an intake record; drop
  the legacy four-directive block only once unintaken directives are empty. Otherwise keep the current block unchanged.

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
  (there is no code path that edits it; supersede creates a new requirement). If an interrupted write left the log
  without a trailing newline, a subsequent write appends a newline separator before the new event and surfaces a
  warning without modifying prior bytes.
- Multi-event writes (such as `intake`) are grouped in a transaction (`tx` + `commit` event); uncommitted partial
  transactions are ignored on replay with a warning.
- State is a pure function of the event file: replaying the same file gives the same state.
- Concurrent writers (two processes appending at once) cannot interleave partial lines or lose events.
- Malformed or schema-invalid event lines (including objects with missing required fields) are reported as warnings and
  skipped by readers without crashing recovery, never silently repaired by rewriting the file.
- The tool never prints or stores secrets; the existing `devctx.py` secret finder is reused on requirement text.

## Acceptance criteria

1. `add`, `show`, `list`, `next`, `rules` work on a temporary control directory; state replays identically from the file;
   unverified tasks appear in `next` and recovery.
2. Two processes appending 200 events each concurrently yield 400 well-formed events and the expected state (test).
3. No command edits or removes an existing requirement's text; `supersede` keeps the old requirement, marked
   `superseded` with the new id and reason (test enumerating every command).
4. `intake` validates numbered points (including `D1`–`D11`) and per-point content anchors independently from the source
   ledger and full directive text (rejecting trivially unrelated numbered links without claiming semantic certainty),
   enforces conservative coverage for legacy unnumbered directives, rejects duplicate intake for the same directive, and
   rejects incomplete or invalid-reference intakes writing nothing (tests).
5. `done` refuses without a merged PR explicitly referencing the requirement, origin, or unambiguous linked spec (not
   bare digits or shared files), without a valid guard, without a verifiable named test (non-UI), or without actual
   successful UI execution evidence (not mere script presence; private proof may live outside the repo) and AI
   reachability evidence (UI); succeeds with valid proofs; `reopen` returns it to `open`; rules refuse `done` (tests).
6. `devctx.py recover` with a register file shows all live rules (preserved even past the default character budget),
   open/unverified tasks per lane, and all pending unintaken directive IDs (including `>10` pending directives and across
   100+ lanes past budget); once all active directives are intaken it drops the unintaken block; without the register
   file it prints the current directive block unchanged (tests).
7. Malformed JSON, schema-invalid events (e.g. `{"op": "add"}`), interrupted partial lines without trailing newline,
   and uncommitted partial transactions fail safely with warnings without losing recovery or violating append-only
   semantics (tests).

## Required tests

- Offline unit tests for criteria 1–7 with a temporary `JARVIS_CONTROL_DIR`, a fake `gh` lookup and synthetic
  directives; a real multi-process concurrency test (no mock of the lock).

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated, summary written.
