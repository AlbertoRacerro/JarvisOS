# 494 — Commitment register operations, nightly guard check, traceability, and maintainer view (`COMMITMENT-REGISTER-2`)

Status: ready
Depends on: 493
Per il maintainer: vista in italiano delle richieste aperte, chiuse con prova, riaperte e ferme in Coding e nel riepilogo, con controllo notturno delle prove.

## Goal

Complete the operational loop around the append-only commitment register built in Spec 493 (`scripts/commitments.py`):
1. **Non-blocking second check (R5):** record a cross-family intake review; any disagreement defaults to opening a `new` requirement and appears in the Italian digest without blocking work.
2. **Nightly guard re-check (R7):** deterministically verify every `done` task's guard against the repository; any missing guard automatically reopens the task and surfaces in the digest.
3. **Traceability (R11):** check merged PRs and cycle notes for requirement citations (requirement ID or linked spec); flag unmatched work in the digest.
4. **Weekly staleness (R13):** list open/unverified tasks untouched for more than 28 days with a one-line proposal (`farlo` or `scartarlo` with reason) in the weekly digest.
5. **Maintainer view (R16):** add a read-only Coding API route and plain-Italian Coding screen panel (open, closed with proof, reopened, stale — no raw internal IDs) plus compact plain-Italian register lines in `scripts/relay_observe.py::digest_text`.

## Why

Spec 493 delivered the append-only store, locked CLI, intake coverage gate, proof-gated `done`, and recovery packet block. Without automated guard re-checks, traceability checks, non-blocking intake review, weekly staleness, and a plain-Italian Coding UI + digest view, closed proofs can silently rot and the maintainer still cannot inspect the register directly in Jarvis.

## Removes or replaces

Extends `scripts/commitments.py`, `scripts/relay_observe.py`, `backend/app/modules/coding/runtime_routes.py`, and `frontend/src/pages/CodingWorkbench.tsx`. Nothing existing is removed; when `<control>/commitments/events.jsonl` is absent, both the Coding view (`available: false`) and the Italian digest degrade cleanly without error.

## What you will see

In the Coding screen (`CodingWorkbench.tsx`), a dedicated plain-Italian panel **Richieste e regole** displays four grouped views — **Aperte**, **Chiuse con prova**, **Riaperte**, and **Ferme da oltre 4 settimane** — with plain-Italian text and proof/status summaries and zero raw requirement/directive IDs. In Slack, the 2-hour Italian digest adds short plain-Italian lines whenever a nightly guard check reopens a task, a cross-family intake review disagrees, recent work has no matching requirement, or the weekly staleness check reports untouched open tasks.

## Code facts checked at `1c0b2e44`

- `scripts/commitments.py::replay` (line 232) and `scripts/commitments.py::load_state` (line 353) replay `<control>/commitments/events.jsonl` into the derived register state.
- `scripts/commitments.py::_verify_guard_ref` (line 1110) validates a guard reference (test path or capability-map row) against the repository tree.
- `scripts/commitments.py::default_control_dir` (line 80) resolves `JARVIS_CONTROL_DIR` (default `~/jarvis-control/work`).
- `scripts/relay_observe.py::digest_text` (line 493) formats the plain-Italian Slack digest (`*Sto facendo:*`, `*Fatto:*`, `*Prossimo:*`, `*Serve il tuo intervento:*`) with `MAX_MESSAGE` truncation and `machine_marker` / `_ISSUE_REF_RE` filtering.
- `backend/app/modules/coding/runtime_routes.py` mounts read-only `/api/coding/...` endpoints (`relay-monitor`, `provider-quotas`, `activity`, `simulation-reports`); `backend/app/modules/coding/relay_monitor.py` (line 60) resolves `~/jarvis-control/work` for live read-only status.
- `frontend/src/pages/CodingWorkbench.tsx` renders `<Panel>` sections (`Repository`, `Jarvis Coding`, `Runtime`, `Development pipeline`) and hosts `LocalModelPanel`, `RelayMonitorPanel`, `ProviderQuotaPanel`, and `CapabilityProvenancePanel`.

## Capability map entries touched

- `GET /api/coding/commitments` (`backend/app/modules/coding/runtime_routes.py` -> `backend/app/modules/coding/commitments_view.py`): wired to `frontend/src/api/client.ts` and `frontend/src/components/coding/CommitmentsPanel.tsx`.

## Scope

In scope:
1. **CLI extensions (`scripts/commitments.py`):**
   - `review-intake <directive-id> <review.json>`: appends a non-blocking `intake_review` event (`reviewer_model`, `reviewer_family`, `verdict: "agree" | "disagree"`, `disagreements: [{point, original_link, reason, text, kind, lane, done_criterion}]`). For each disagreement where the original intake was `covered` or `replaces`, atomically appends a `new` requirement (inside the same `tx`/`commit`) so disagreements default to `new` (R5). Rejects unknown directive IDs or secrets via `devctx.find_secret`.
   - `verify-guards [--repo <path>] [--apply] [--json]`: checks every `done` task's `guard` via `_verify_guard_ref(repo, guard)`. With `--apply`, appends a `reopen` event (`reason="guard missing: <guard>"`, `reopened_by="nightly_guard_check"`) for each missing guard and returns the list of reopened tasks (R7).
   - `trace-check [--repo <path>] [--since <iso>] [--json]`: scans merged PRs (from git log merge commits since `--since`) and ledger cycle notes since `--since` for requirement IDs (`R-...`) or linked spec numbers present in the register; returns untraced PRs/notes (R11).
   - `stale [--days 28] [--json]`: lists open/unverified tasks whose latest state-changing event is older than `--days` days, each with a deterministic one-line Italian proposal (`Da fare: ...` when in an active lane or linked to an active spec; `Da scartare: ferma da oltre 4 settimane senza specifica attiva` otherwise) (R13).
2. **Observer & Italian digest integration (`scripts/relay_observe.py`):**
   - Add a helper `commitments_digest_lines(control_dir, repo, now, state)` that reads `<control>/commitments/events.jsonl` (when present):
     - runs `verify-guards --apply` at most once per UTC day (tracked by `last_guard_check_date` in observer state) and reports any newly reopened tasks in plain Italian;
     - reports unresolved cross-family intake disagreements since the last digest in plain Italian;
     - reports untraced merged work since `since` in plain Italian;
     - once every 7 days (`last_stale_digest_at`), reports the count and up to 3 plain-Italian proposals for tasks untouched > 28 days.
   - `digest_text(..., register_lines: list[str] | None = None)` appends a compact `*Registro richieste:*` section when `register_lines` is non-empty, stripping/forbidding raw requirement IDs (`R-...`), directive IDs (`L...`), and PR numbers (`#...`) per `8329`.
3. **Read-only Coding backend (`backend/app/modules/coding/commitments_view.py`, `runtime_routes.py`):**
   - `GET /api/coding/commitments`: read-only projection over `<control>/commitments/events.jsonl` (resolved via `JARVIS_CONTROL_DIR` or `~/jarvis-control/work`), returning `available: bool`, counts (`open`, `done`, `reopened`, `stale`, `rules`), and four sanitized plain-Italian item lists (`open_items`, `done_items`, `reopened_items`, `stale_items`) plus `intake_disagreements` and `untraced_count`. Each item carries plain-Italian summary text, lane label, status label, proof summary (without raw file paths or internal IDs in display fields), and stale proposal when applicable. Never writes to the register; unreadable or missing register returns `available: false` cleanly.
4. **Maintainer UI (`frontend/src/components/coding/CommitmentsPanel.tsx`, `CodingWorkbench.tsx`, `frontend/src/api/client.ts`):**
   - Render `<CommitmentsPanel />` in `CodingWorkbench.tsx` with four filterable tabs/sections (**Aperte**, **Chiuse con prova**, **Riaperte**, **Ferme**) showing counts and plain-Italian cards with no raw IDs (`R-...`, `L20...`).
   - Clean-profile Playwright browser walk (`e2e/commitments_panel_walk.mjs`) proving reachability from `/` -> Coding -> **Richieste e regole** panel with seeded fixture data.

Out of scope:
- R15 historical migration of the ~260 directives (handled separately via the consultant's draft in `~/jarvis-control/work/register-draft/` or coordinator migration pass).
- Editing or closing requirements from the Coding UI (the Coding screen view is strictly read-only; writes stay in the locked `scripts/commitments.py` CLI).

## Files likely touched

- `scripts/commitments.py`
- `scripts/relay_observe.py`
- `backend/app/modules/coding/commitments_view.py` (new)
- `backend/app/modules/coding/runtime_routes.py`
- `frontend/src/api/client.ts` and `frontend/src/api/generated/*`
- `frontend/src/components/coding/CommitmentsPanel.tsx` (new)
- `frontend/src/pages/CodingWorkbench.tsx`
- `backend/tests/test_commitments_ops.py` (new)
- `frontend/tests/commitments_panel.test.mjs` (new) and `frontend/package.json`
- `e2e/commitments_panel_walk.mjs` (new)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Design constraints

- **Append-only & read-only separation:** `commitments_view.py` never acquires a write lock or mutates `events.jsonl`; only `scripts/commitments.py` writes, under its existing exclusive `fcntl.flock` and `tx`/`commit` transaction boundary.
- **Plain Italian, zero raw IDs (R16 / `8329`):** display labels and text in `CommitmentsPanel.tsx` and `digest_text` never expose raw `L20...`, `R-...`, `#NNN`, or host filesystem paths.
- **Fail-soft observation:** a missing or unreadable register file never breaks `CodingWorkbench.tsx` or `relay_observe.py` digests.
- **Risk: Medium** (developer tooling, observer digest, read-only Coding API + UI; no SQLite migration, no external provider or egress changes).

## Acceptance criteria

1. `scripts/commitments.py review-intake` records a non-blocking cross-family review and automatically opens a `new` requirement for every disputed `covered`/`replaces` point without blocking or mutating existing requirement text (test).
2. `scripts/commitments.py verify-guards --apply` deterministically detects a deleted/missing guard on a `done` task, appends a `reopen` event, and leaves tasks with intact guards `done` (test).
3. `scripts/commitments.py trace-check` flags merged PRs and cycle notes that cite neither a requirement ID nor a linked spec, and passes cited ones (test).
4. `scripts/commitments.py stale --days 28` returns untouched open/unverified tasks with deterministic one-line Italian proposals and excludes recently touched or done tasks (test).
5. `scripts/relay_observe.py::digest_text` renders plain-Italian register summary lines (reopened, disagreements, untraced, weekly stale) with zero raw IDs, and degrades cleanly when no register exists (test).
6. `GET /api/coding/commitments` returns the grouped plain-Italian projection (or `available: false` when absent) and is `wired` in `docs/MODULES.md`; `CommitmentsPanel.tsx` renders all four views in `CodingWorkbench.tsx` and `e2e/commitments_panel_walk.mjs` passes from a clean browser profile at `/`.

## Required tests

- `backend/tests/test_commitments_ops.py` covering `review-intake`, `verify-guards --apply`, `trace-check`, `stale`, `relay_observe.py` digest integration (including no-raw-ID assertions), and `GET /api/coding/commitments` (both populated and missing register).
- Existing `backend/tests/test_commitments_register.py` and `backend/tests/test_relay_observe.py` (if present) remain green.
- `frontend/tests/commitments_panel.test.mjs` wired into `frontend/package.json`.
- Clean-profile Playwright walk `e2e/commitments_panel_walk.mjs`.

## Definition of done

Test gate green (`AGENTS.md`), exact-head CI green, independent cross-family review passed, clean-profile browser walk passed, `docs/MODULES.md` and `docs/specs/STATUS.md` reconciled.
