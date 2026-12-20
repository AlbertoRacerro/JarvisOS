# 495 — Historical commitment register migration (`COMMITMENT-REGISTER-3`)

Status: ready
Depends on: 493, 494
Per il maintainer: importa una tantum le richieste storiche nel registro unico, con verifica separata sul codice e conteggi in italiano senza bloccare il lavoro.

## Goal

After this slice, the existing historical directive backlog in `<control>/ledger.jsonl` can be imported once into the append-only commitment register (`<control>/commitments/events.jsonl`) from an operator-prepared point-mapping bundle through the existing locked CLI (`scripts/commitments.py`). The import validates 100% coverage of all authoritative active historical directives and every numbered point or legacy source unit, supports a zero-write `--dry-run` and safe idempotent restart after interruption or partial completion, preserves immutable origin provenance, keeps imported rules live (`kind="rule"`, `status="open"`), and initializes newly imported historical tasks in `unverified` status (counted as open in queues, recovery, staleness, and Coding counts). A separate, non-blocking coordinator verification step checks `unverified` historical tasks against `origin/master` and promotes proven tasks to `done` only through the normal Spec 493 proof gates, while maintainer-facing reporting surfaces plain-Italian aggregate counts per group and contradictions only, never blocking ongoing work.

## Why

Spec 493 created the append-only register and Spec 494 added operational checks, Italian digest lines, and the read-only Coding panel, but both explicitly left R15 (migrating the historical ledger directives) out of scope. Until historical directives are imported with verified 100% coverage, `devctx.py recover` keeps carrying a growing `"Unintaken directives (pending intake)"` backlog and older maintainer asks cannot be tracked, reviewed, ordered, superseded, or verified against `origin/master` through one register.

## Removes or replaces

Extends `scripts/commitments.py` (minimal generic migration and verification subcommands plus `unverified` initial-task support) and `scripts/relay_observe.py` (plain-Italian grouped aggregate counts and contradiction reporting). `backend/app/modules/coding/commitments_view.py::projection` and `frontend/src/components/coding/CommitmentsPanel.tsx` already classify `status == "unverified"` tasks under `counts["open"]` with `"Prova da verificare"` and zero raw IDs/paths, so no Coding UI change is needed in this slice. Nothing existing is deleted; once historical active directives receive `intake` records in `<control>/commitments/events.jsonl`, `scripts/devctx.py::commitments_summary` naturally drops them from `"Unintaken directives (pending intake)"` without changing `devctx.py` fallback behavior.

## What you will see

Nella schermata Coding (**Richieste e regole** in `CodingWorkbench.tsx`) e nel riepilogo periodico in italiano compaiono solo i conteggi aggregati per gruppo delle richieste storiche importate (incluse quelle aperte da verificare e le regole attive) e le eventuali contraddizioni emerse nella verifica. Nessun elenco individuale di massa intasa il riepilogo e nessuna contraddizione o richiesta storica ancora da verificare blocca il lavoro normale. Tutti i dati mostrati restano in italiano semplice, senza codici interni o percorsi di sistema.

## Code facts checked at `e604927e`

- `scripts/commitments.py::SCHEMA`, `scripts/commitments.py::KINDS`, and `scripts/commitments.py::STATUSES` define the append-only event schema (`commitments.v1`), requirement kinds (`task`, `rule`), and lifecycle statuses (`open`, `unverified`, `done`, `superseded`).
- `scripts/commitments.py::_locked_mutate` serializes all writes to `<control>/commitments/events.jsonl` under an exclusive `fcntl.flock`, groups multi-event writes with `tx`/`commit`, and leaves prior bytes untouched.
- `scripts/commitments.py::_filter_committed_tx` ignores uncommitted partial `tx` sequences on replay and surfaces warnings.
- `scripts/commitments.py::replay` initializes every `op == "add"` requirement with `status = "open"`, only transitions `op == "unverify"` when `req["status"] == "done"`, preserves first-seen `intake` records, and counts `open` and `unverified` together in lane ordering and `next`.
- `scripts/commitments.py::_validate_event` and `scripts/commitments.py::_build_add_event` validate event schemas, `text` length/lines, `origins`, `lane`, `after`, `surface`, and `devctx.find_secret` checks.
- `scripts/commitments.py::_load_ledger_directive`, `scripts/commitments.py::extract_numbered_points_with_text`, `scripts/commitments.py::extract_legacy_units`, `scripts/commitments.py::_canonical_point_map`, `scripts/commitments.py::_verify_legacy_coverage`, and `scripts/commitments.py::_has_anchor_overlap` verify verbatim directive files (`sha256`), numbered points, legacy unnumbered coverage, and per-point content anchoring.
- `scripts/commitments.py::intake_directive`, `scripts/commitments.py::review_intake`, `scripts/commitments.py::supersede_requirements`, `scripts/commitments.py::move_requirement`, `scripts/commitments.py::mark_done`, and `scripts/commitments.py::stale_tasks` implement normal intake, cross-family review, supersession, lane reordering, proof-gated `done`, and staleness proposals.
- `scripts/devctx.py::read_ledger`, `scripts/devctx.py::commitments_summary`, `scripts/devctx.py::render`, and `scripts/devctx.py::find_secret` read active ledger directives, compute `unintaken_directives` (flagging `unverified` tasks as `[UNVERIFIED]` under `Open tasks`), and check secrets.
- `scripts/relay_observe.py::commitments_digest_lines` and `scripts/relay_observe.py::digest_text` emit compact plain-Italian register summary lines capped by `MAX_MESSAGE` with machine-marker and reference filtering.
- `backend/app/modules/coding/commitments_view.py::projection` already classifies `status == "unverified"` tasks under `counts["open"]` and `open_items` with `"Prova da verificare"` while enforcing zero raw IDs/paths.

## Capability map entries touched

- `none`: all migration CLI commands and Italian grouped aggregate/contradiction lines live in `scripts/commitments.py` and `scripts/relay_observe.py::commitments_digest_lines`, while `GET /api/coding/commitments` (`backend/app/modules/coding/commitments_view.py::projection`) keeps its existing `wired` read-only projection unchanged.

## Scope

In scope:
1. **Unverified initial status for historical tasks (minimal generic register extension):**
   - Extend `scripts/commitments.py` (`_validate_event`, `_build_add_event`, `replay`) so `op == "add"` accepts an optional `"status": "unverified"` field ONLY when `kind == "task"` (default `"open"`; any other value or any non-`"open"` status on `kind == "rule"` is rejected). Normal `add`, `intake`, and `review-intake` paths always emit `"status": "open"`; only `migrate-history` emits `"status": "unverified"` for newly imported historical tasks, preserving `op == "unverify"` for its existing `done -> unverified` semantics.
   - Keep `rule` requirements (`kind="rule"`) starting and staying live (`status="open"`), never `unverified` and never `done`.
   - Confirm `unverified` tasks are counted as open across `next`, `list`, `stale_tasks`, `devctx.py::commitments_summary`, and `commitments_view.py::projection`.
2. **Locked historical migration import (`scripts/commitments.py`):**
   - Add a minimal subcommand (`migrate-history <mapping-source> [--dry-run] [--batch-id ...] [--cutoff-ts ...] [--json]`) inside `scripts/commitments.py`, writing exclusively through `_locked_mutate` (`fcntl.flock`, atomic `tx`/`commit` transactions).
   - Consume operator-prepared point mappings from an external local path outside the repository (either a single `.json`/`.jsonl` file or a directory containing `requirements.jsonl` / per-directive JSON files, e.g. under `JARVIS_CONTROL_DIR`), without embedding private inputs, live data, or network requests in the repo. Each directive mapping record carries `directive_id`, `points` (same point-link structure as `intake`: `new` with `kind`, `text`, `lane`, `done_criterion`/`after`/`specs`, `covered` with `req_id`, or `replaces` with `replaces_ids` + `reason`), optional `group` label (plain-Italian area/group name for aggregate counts), and optional `evidence_hint` / `claimed_done` metadata (stored as immutable provenance for the separate `verify-history` step, never used to auto-mark `done` during import).
   - **100% authoritative historical directive and point coverage validation:**
     - Read all active (non-superseded) directives from `<control>/ledger.jsonl` (up to an optional explicit `--cutoff-ts` or the full active directive set present at migration time) and load every directive verbatim via `_load_ledger_directive` (`sha256` verified).
     - Fail closed (zero events written) if any active historical directive in scope is missing from the operator-prepared mapping, if the mapping cites an unknown or superseded directive ID without explicit resolution, if any directive fails `sha256`/file checks, or if any directive fails Spec 493 point extraction / canonical point mapping / lexical anchor overlap / legacy unit coverage / `devctx.find_secret` checks.
   - **Dry run and safe idempotent restart:**
     - `--dry-run` performs the full authoritative validation, cross-reference resolution, contradiction precheck, and dry-run count summary without touching or creating `<control>/commitments/events.jsonl`.
     - Live apply writes atomic committed transactions (`tx` + `commit`); uncommitted partial `tx` records from a crash are ignored on replay via `_filter_committed_tx`. Re-running the migration over the same mapping bundle detects directives already imported by that migration cleanly (no-op skip with exact counts) and finishes any remaining unintaken directives without duplicating requirements, rules, lane items, or `intake` events. If a directive already has a conflicting non-identical `intake` record, fail explicitly with a contradiction rather than overwriting or duplicating.
   - **Immutable provenance:**
     - Every imported requirement preserves exact `origins`, `specs`, `created_at` / event `ts`, and immutable migration provenance metadata (e.g. `provenance` / `migration_batch` / mapping digest) in append-only events; requirement `text` remains immutable after `add`.
   - **Preserve review, order, supersession, and normal intake:**
     - Preserve explicit lane assignment and ordering (`lane`, `after`), cross-directive `covered` (`link_origin`) and `replaces` (`supersede`) chains, and standard `intake` records so `review-intake`, `move`, `supersede`, `reopen`, `mark_done`, and normal post-migration `intake` / `add` behave identically.
3. **Separate coordinator verification against `origin/master`:**
   - Provide a separate read/verify helper or command (e.g. `verify-history --repo <path> [--apply] [--json]`, or coordinator-driven pass calling `mark_done`) distinct from import:
     - Inspects `unverified` historical tasks against `origin/master` (and PR/test/guard evidence).
     - Any historical task proven already implemented on `origin/master` moves from `unverified` to `done` **only** by passing the normal `mark_done` proof gates (merged PR covering requirement/origin/linked spec, valid `--guard` on `origin/master`, and verifiable `--test` or UI+AI evidence). Never auto-mark `done` during import and never bypass proof gates.
     - Unproven tasks remain `unverified` (open); mismatches between mapping claims/references and `origin/master` or register state are recorded/reported as non-blocking contradictions.
4. **Italian aggregate counts per group and contradictions only (non-blocking):**
   - Emit plain-Italian aggregate counts per group (for example by status/area group: da verificare, chiuse con prova, regole attive, per gruppo/area) and plain-Italian contradiction summaries only — no raw IDs (`req-...`, `L20...`, `#NNN`), no host file paths, no per-item migration flood, and never blocking normal work, intake, review, or digest delivery.
   - Surface compact plain-Italian aggregate/contradiction lines in `scripts/relay_observe.py::commitments_digest_lines` (keeping `commitments_view.py` and `CommitmentsPanel.tsx` unchanged).

Out of scope (binding non-goals):
- Checking in any real directive text, private operator-prepared mappings, live `JARVIS_CONTROL_DIR` snapshots, or customer/project names into the repository.
- Making external network requests from tests or offline migration validation (`gh` lookup for separate `origin/master` verification uses the existing injectable `gh` callback in tests and runs only during explicit verification, never during import).
- Auto-promoting historical tasks to `done` on operator claim alone without Spec 493 `mark_done` proof gates.
- Changing normal post-migration `add`, `intake`, `review-intake`, `move`, or `supersede` semantics, or introducing a new database/service/daemon.
- Blocking coordinator turns, normal directive intake, or Slack digest delivery when unverified tasks or contradictions exist.

## Files likely touched

- `scripts/commitments.py` (minimal generic migration import, `unverified` initial task status support, separate `origin/master` verification report/check helper)
- `scripts/relay_observe.py` (plain-Italian grouped aggregate counts and contradiction digest lines, non-blocking)
- `backend/tests/test_commitments_migration.py` (new, offline synthetic tests)
- `backend/tests/test_commitments_register.py` and `backend/tests/test_commitments_ops.py` (regression coverage confirming unchanged normal behavior)

## Design constraints

- **Risk: High (R15 one-time historical data migration).** Requires full coordinator review, independent second-session/cross-family full diff review, and staging execution proof on an isolated copy of a real control directory before live cutover (`AGENTS.md` "Evidence by risk").
- **Single locked writer & append-only integrity:** all writes go through `scripts/commitments.py::_locked_mutate` (`fcntl.flock` + atomic `tx`/`commit`); no command mutates or deletes existing lines in `events.jsonl` or `<control>/ledger.jsonl`.
- **Two-phase separation (import vs verification):** historical import never marks tasks `done` and never requires `gh` or `origin/master` proof gates to finish importing; separate verification against `origin/master` uses normal `mark_done` proof gates and leaves unproven tasks `unverified` (counted open).
- **100% coverage fail-closed:** missing active directives, missing directive points, unanchored links, sha256 mismatches, bad cross-references, or secret hits abort `--dry-run` and apply with zero events appended.
- **Plain Italian, zero raw IDs, non-blocking:** all maintainer-facing summaries (Coding panel and `relay_observe.py` digest) show Italian aggregate counts per group and contradictions only, stripped of raw IDs/paths, and never block ongoing work.
- **No private inputs, no live data, no external requests in code/tests/spec:** tests run completely offline on temporary directories with synthetic directives and mocked/injected `gh`.

## Acceptance criteria

1. **100% authoritative directive and point coverage:** `migrate-history` loads active directives and verbatim files (`sha256`-verified) from `<control>/ledger.jsonl`, validates 100% directive coverage plus Spec 493 numbered-point / legacy-unit coverage and content anchoring, and fails closed with zero writes on any missing directive, missing point, unanchored entry, tampered file, invalid reference, or secret match (tests).
2. **Dry run and safe idempotent restart:** `--dry-run` performs complete validation and emits the planned aggregate report without creating or modifying `events.jsonl`; interrupting/simulating an uncommitted `tx` leaves state intact on replay; re-running `migrate-history` on a partially or fully migrated register completes only remaining directives with zero duplicate requirements, rules, lane entries, or `intake` records, and rejects conflicting re-imports rather than overwriting (tests).
3. **Unverified initial status, open counting, live rules, and immutable provenance:** imported historical tasks start in `status="unverified"` and are counted as open in `next`, `stale_tasks`, `devctx.py recover` (`[UNVERIFIED]`), and `GET /api/coding/commitments` (`counts["open"]`, `open_items`), while normal `add` and `intake` continue starting new tasks as `open`; imported historical `rule` items start and remain live (`kind="rule"`, `status="open"`); immutable provenance metadata and `origins` persist identically across replay (tests).
4. **Separate `origin/master` verification with normal proof gates:** verifying `unverified` historical tasks against `origin/master` transitions a task to `done` only when `mark_done` proof gates pass (merged PR covering requirement/origin/spec + valid `--guard` on `origin/master` + verifiable `--test` or UI+AI evidence), rejects missing/invalid proof, keeps unproven tasks `unverified`, and records contradictions without auto-closing or blocking work (tests with fake `gh` and local bare/worktree git `origin/master`).
5. **Preserved register semantics:** migrated directives and requirements work seamlessly with `review-intake` (cross-family disagreement defaults to `new`), lane ordering (`after` and `move` preserved across replay and `next`), `supersede` / `replaces` chains across historical directives, and normal post-migration `intake` / `add` (tests).
6. **Italian aggregate counts per group and contradictions only, non-blocking:** `scripts/relay_observe.py::commitments_digest_lines` / `digest_text` (and `GET /api/coding/commitments` / `CommitmentsPanel.tsx` if updated) surface plain-Italian grouped aggregate counts and contradictions only, free of raw requirement/directive/PR IDs and filesystem paths, without flooding or blocking normal digest or Coding views even with large migrated counts (tests; plus clean-profile Playwright walk if Coding UI markup changes).

## Required tests

- **Offline unit & integration tests (`backend/tests/test_commitments_migration.py`, synthetic temporary `JARVIS_CONTROL_DIR`, no live data, no external requests):**
  - 100% directive coverage failure cases (missing active directive, unknown directive, `sha256` mismatch, missing point, unanchored point, legacy unnumbered gap, secret rejection) verifying zero bytes written.
  - `--dry-run` vs apply parity and non-creation of `events.jsonl` on `--dry-run`.
  - Crash/partial-`tx` recovery and idempotent restart (partial run -> interrupt -> re-run -> exact expected counts; second full run -> 0 new events; conflicting re-import -> explicit refusal).
  - Status & provenance verification: historical tasks start `unverified` and are counted open in `next`, `stale_tasks`, `devctx.py recover`, and `commitments_view.py::projection`; normal `add` / `intake` still create `open` tasks; rules remain live (`open`, never `unverified`/`done`); immutable provenance fields survive replay unchanged.
  - Separate `origin/master` verification using a local temporary git repo with `origin/master` and fake `gh`: valid Spec 493 proofs transition `unverified` -> `done`; missing guard/test/PR-coverage fails gate; contradicting claims produce contradiction summaries without transitioning to `done` or blocking other tasks.
  - Compatibility regression tests: `review-intake`, lane ordering (`after`/`move`), multi-directive `supersede` / `replaces` chains, and normal `intake` on post-migration directives.
  - Italian digest & projection tests: grouped aggregate counts and contradiction lines in plain Italian with zero raw IDs/paths, accurate totals above display caps, and non-blocking behavior when register has contradictions or absent files.
- **Existing regression suites:** `backend/tests/test_commitments_register.py`, `backend/tests/test_commitments_ops.py`, `backend/tests/test_devctx.py`.

## Operational evidence required (High risk)

Before merging and before live cutover, all of the following evidence is required (none committed with private data):
1. **Repository & CI gates:** `(cd backend && .venv/bin/python -m ruff check app tests)`, `LANG=C.UTF-8 LC_ALL=C.UTF-8 scripts/test_backend_sharded.sh`, `scripts/check_spec_status.py`, `scripts/check_code_facts.py`, `scripts/check_doc_paths.py`, `scripts/check_architecture_enforcement.py`, `scripts/check_typecheck_ratchet.py`, leak guard (`scripts/check_ip_denylist.py` / CI `leak-guard`), plus `(cd frontend && npm run build)` and a clean-profile `e2e/` browser walk if any Coding UI files change.
2. **Independent second-session diff review:** per `AGENTS.md` ("Evidence by risk" -> High), full diff review by a second qualified session (preferring another model family per `docs/PROCESS.md`) in addition to the coordinator's severe review.
3. **Isolated real-copy staging run (never touching live control dir during verification):**
   - Copy `<control>` to a temporary isolated `JARVIS_CONTROL_DIR` and run `migrate-history --dry-run` against the operator-prepared point-mapping bundle; verify 100% directive and point coverage, zero missing/unverified ledger hashes, and clean grouped counts.
   - Execute `migrate-history` on the isolated copy, verify `devctx.py recover` shows zero `"Unintaken directives (pending intake)"`, all live rules preserved, and imported tasks listed as `[UNVERIFIED]` open; re-run `migrate-history` to prove idempotent 0-event restart.
   - Run the separate coordinator verification against `origin/master` on the isolated copy and record the resulting Italian grouped aggregate counts and any surfaced contradictions (with zero private directive text committed to git).
4. **Live cutover discipline:** take a timestamped backup of the live `<control>` directory before running the one-time migration (`--dry-run` first, then apply), confirm `events.jsonl` integrity and `devctx.py recover` output post-cutover, and verify `git status` remains clean of private data.

## Definition of done

All acceptance criteria and required offline tests pass, CI gates are green on the exact head, coordinator and independent second-session High-risk reviews pass, isolated real-copy staging evidence is recorded without leaking private data, `docs/specs/STATUS.md` is updated (`in_review` -> `merged` with implementation PR), and the summary is written.
