# 525 — Local chat to supervisor directive intake

Status: draft
Depends on: none
Per il maintainer: Dalla chat locale puoi dettare o scrivere istruzioni anche molto lunghe e affidarle al coordinatore con conferma chiara di ciò che è stato registrato, annullamento semplice e controllo veritiero dei progressi, senza concedere permessi sensibili né interrompere il lavoro in corso.

## Goal

Establish a single, generic, high-risk pipeline that turns a trusted direct human message from the local Jarvis chat (typed or dictated at arbitrary length) into a verbatim, digest-verified supervisor directive recorded through the existing `scripts/devctx.py` ledger and `scripts/commitments.py` intake engine. The pipeline rejects simulated and indirect content even under prompt injection, strictly separates the maintainer's authoritative words from advisory model analysis, inspects live state to detect conflicts and consolidate corrections via explicit supersession, supports exact undo and idempotent retries, wakes a waiting/idle supervisor without interrupting an active turn, returns a full un-truncated receipt with truthful wake status, and answers progress lookups strictly from real evidence without granting any implicit sensitive permissions.

## Why

The maintainer already talks to Jarvis locally by voice and text, and the repository already has the two authoritative control-room primitives (`devctx.py` verbatim directive ledger and `commitments.py` append-only intake/commitment register) plus `workspace_actions` for chat-driven edits. Today the chat queue path bypasses `devctx` and `commitments.intake_directive`, applies arbitrary text/item caps across dictation, prompt, and queue schemas, treats synthetic/fake routes as local, lacks server-side direct-human provenance verification, suffers a silent confirmation mismatch between `submit_queue` and `workspace_actions.service.submit`, and offers lossy undo and polling-only wakes. Consolidating onto the existing `devctx` + `commitments` contract fixes those structural defects once instead of adding a parallel directive store.

## Removes or replaces

- Replaces direct `commitments.add_requirement(..., origins=["chat-maintainer"])` writes from `backend/app/modules/workspace_actions/queue_actions.py::apply_queue` (which bypass the verbatim directive ledger, SHA-256 verification, and `op: "intake"` coverage checks) with the unified `devctx.record_directive` + `commitments.intake_directive` intake flow.
- Removes the `queue_close(mode="done")` proof-less loophole in `backend/app/modules/workspace_actions/queue_actions.py::apply_queue` that writes `proof: {"kind": "maintainer_chat_confirmed"}` without PR, test, or guard verification.
- Removes the contradiction between `backend/app/modules/workspace_actions/queue_actions.py::submit_queue` / `backend/app/modules/agents/hermes/queue_tool.py::dispatch_queue_act_tool` (claiming `tier="confirm"` and 1-click Apply) and `backend/app/modules/workspace_actions/service.py::submit` (unconditionally auto-applying every `origin.kind == "local"` proposal).
- Replaces lossy `undo_queue` behaviors (`add_again` inventing a new ID and dropping `origins`/`after`/`status`, and `archive_added` minting a side-effect rule) with exact append-only compensating events.
- Removes arbitrary length, duration, byte, and item-count caps along the dictation → chat → directive → queue → receipt path (replacing them with file-backed / chunked delivery when payloads exceed context or transport budgets).
- Replaces `scripts/relay_continuity_probes.py::human_input_after` unconditional wake matching on any `directive` dict or `author` prefix with provenance-verified human input checks, and replaces brittle `ts > since` directive delivery in `new_directives_block` with cursor/ID-tracked delivery.
- Does **not** introduce a second directive database, event bus, background daemon, or chat transcript store.

## What you will see

Apri la chat locale di Jarvis, detta o scrivi un'istruzione anche lunga e chiedi di trasmetterla al coordinatore: vedi il testo fedele separato dalla lettura di supporto, eventuali conflitti con ciò che è già aperto e la ricevuta completa con lo stato reale del supervisore.
Se ti accorgi di un errore o cambi idea, puoi correggere l'istruzione sostituendo quella precedente oppure premere Annulla sulla scheda della ricevuta.
Quando chiedi a che punto è un'istruzione ricevuta, la chat mostra il suo stato effettivo con le prove disponibili e distingue ciò che è in coda, ciò che è in corso e ciò che è ancora da verificare.

## Code facts checked at `d48097678`

- `scripts/devctx.py::record_directive` writes raw UTF-8 markdown (`0o600`) to `<control>/directives/`, computes SHA-256, appends a ledger entry, and calls `write_rules_copies`; it has no idempotency check and reuses the first file matching `digest[:12]` without comparing the full SHA-256 digest.
- `scripts/devctx.py::directive_provenance` verifies directives only against Relay's prompt store (`relay_sessions/*/turns/*/prompt.md`), so local chat directives currently report unverified provenance.
- `scripts/devctx.py::maintainer_prompt_text` strips Relay harness envelopes and supervisor-injected blocks before provenance matching.
- `scripts/devctx.py::open_question_ids` and `scripts/devctx.py::read_ledger` read active ledger state and open questions.
- `scripts/commitments.py::intake_directive` validates point coverage against the verbatim ledger directive, enforces lexical anchoring, rejects duplicate intake for an existing `directive_id`, and appends `add`/`link_origin`/`supersede`/`intake` events atomically under file lock.
- `scripts/commitments.py::add_requirement`, `scripts/commitments.py::move_requirement`, `scripts/commitments.py::set_queue_state`, `scripts/commitments.py::supersede_requirements`, `scripts/commitments.py::partial_done`, `scripts/commitments.py::mark_done`, `scripts/commitments.py::reopen_requirement`, and `scripts/commitments.py::load_state` own the append-only commitment register mutations and replay.
- `scripts/slack_talk.py::handover` already separates verbatim maintainer words from non-authoritative model reading (`--- Read by the Slack assistant ...`).
- `scripts/relay_continuity_probes.py::human_input_after` currently returns `True` for any ledger entry after `since` with `kind == "directive"` where `author` starts with `"maintainer"` OR `isinstance(entry.get("directive"), dict)`, without verifying provenance.
- `scripts/relay_continuity_supervisor.py::Supervisor._poll_external_wait` polls the ledger every `scripts/relay_continuity_common.py::DIRECTIVE_POLL_SECONDS` (60 s) only when `pause_seconds` is set on a roadmap cycle wait, then wakes via `_wake_wait("new_directive", ...)`.
- `scripts/relay_continuity_supervisor.py::Supervisor._sleep` sleeps in chunks of up to 5 s checking only `stop_requested()`, with no external wake trigger file/doorbell.
- `scripts/relay_continuity_supervisor.py::Supervisor._directives_since` and `scripts/relay_continuity_supervisor.py::new_directives_block` rely on string timestamp comparison `ts > since` rather than explicit delivered directive IDs.
- `backend/app/modules/workspace_actions/service.py::submit` unconditionally calls `apply(workspace_id, outcome.action_id)` whenever `origin.kind == "local" and outcome.state == "proposed"`, bypassing `tier="confirm"` for every local action.
- `backend/app/modules/workspace_actions/service.py::find_local_duplicate` deduplicates only identical `request_digest` values within the same `interaction_id`; it does not guard cross-retry directive intake idempotency.
- `backend/app/modules/workspace_actions/queue_actions.py::submit_queue` refuses `origin.kind != "local"` with `local_only`, marks `queue_add`/`queue_close` as `state="proposed"` / `tier="confirm"` with summary `"conferma con Applica per scrivere in events.jsonl."`, and calls `_find_similar_open` which returns at most 3 matches truncated to 140 chars.
- `backend/app/modules/workspace_actions/queue_actions.py::apply_queue` hardcodes `origins=["chat-maintainer"]` on `queue_add` (bypassing `devctx` and `commitments.intake_directive`) and allows `queue_close(mode="done")` without PR/test/guard proof to write `proof: {"kind": "maintainer_chat_confirmed"}`.
- `backend/app/modules/workspace_actions/queue_actions.py::undo_queue` replays `add_again` by calling `add_requirement` (inventing a new ID, losing `origins`/`after`/`status`) and `archive_added` by creating/reusing an `"Archivio"` rule.
- `backend/app/modules/workspace_actions/models.py::QueueAddAction` caps `text` at 400 chars, `done_criterion` at 300 chars, `specs` at 8 items, and `lane` at 32 chars.
- `backend/app/modules/workspace_actions/models.py::QueueCloseAction` caps `completed_text` and `remaining_text` at 400 chars and `reason` at 4000 chars; `backend/app/modules/workspace_actions/models.py::QueueMoveAction` and `backend/app/modules/workspace_actions/models.py::QueueSetStateAction` cap `reason` at 4000 chars; `backend/app/modules/workspace_actions/models.py::ActionRequest` caps `actions` at 40 items and `rationale` at 4000 chars.
- `backend/app/modules/agents/hermes/broker_mcp.py::_QUEUE_ACT_TOOL` caps `actions` at `maxItems: 8` and repeats the 400/300/8/4000 schema caps while its description says `queue_add`/`queue_close` are `"written at once and can be undone"`.
- `backend/app/modules/agents/hermes/queue_tool.py::dispatch_queue_read_tool` clamps `limit` to `1..60` (returning `truncated: True` without continuation cursor or file delivery), and `backend/app/modules/agents/hermes/queue_tool.py::dispatch_queue_act_tool` rejects batches outside `1..8` and its docstring still says `"propose adding/closing directives for 1-click Apply."`.
- `backend/app/modules/agents/hermes/dev_read_tool.py::dispatch_dev_read_tool` provides strictly read-only views for `supervisor`, `plan`, `activity`, `directives`, `specs`, `quotas`, and `runtime_health`, with internal field truncation (`[:300]`, `[:420]`, `[:400]`, `[:260]`, `[:900]`).
- `backend/app/modules/agents/hermes/take_back_tool.py::dispatch_take_back_tool` exposes conversational undo over `workspace_actions.service.undo` for the current chat thread.
- `backend/app/modules/agents/hermes/ip_boundary.py::is_local_route` treats `route_class == "fake"` and `provider_mode == "fake"` as local routes, so local-route checks alone do **not** reject synthetic/simulated runs.
- `backend/app/modules/agents/hermes/document_chat.py::work_report` already excludes queue-mutation prompts from read-only document mode.
- `backend/app/modules/ai/agent_contracts.py::MAX_USER_PROMPT_CHARS` caps user prompts at 200,000 chars, enforced in `backend/app/modules/ai/thread_service.py::submit_interaction` and `frontend/src/components/ai/useJarvisSidecar.tsx::MAX_PROMPT_CHARS`.
- `backend/app/modules/ai/thread_service.py::_run_document_turn` isolates private document threads, and `backend/app/modules/ai/thread_service.py::_turn_route` builds tool grant constraints carrying `route_class` and `is_local`.
- `backend/app/modules/ai/thread_routes.py::add_note_to_running_turn` sends mid-turn notes outside `ai_thread_interactions`.
- `backend/app/core/ai_thread_schema.py::AI_THREAD_SCHEMA_STATEMENTS` defines `ai_thread_interactions` with no message-provenance column distinguishing direct human input from simulated/automated/indirect submissions.
- `backend/app/modules/coding/relay_monitor.py::recent_snapshot` provides the live supervisor state snapshot; `backend/app/modules/coding/activity.py::local_evidence` reads offline local activity; `backend/app/modules/coding/commitments_view.py::projection` exposes a plain-Italian read view of the commitment register.
- `frontend/src/components/bubu/useDictation.ts::MAX_SECONDS` stops voice recording at 600 s; `backend/app/modules/voice/service.py::MAX_AUDIO_BYTES` rejects recordings above 40 MiB (HTTP 413); `backend/app/modules/voice/service.py::ANSWER_SECONDS` kills transcription workers after 180 s.

## Existing solutions to reuse

| Need | Existing owner / pattern reused |
| --- | --- |
| Verbatim directive storage & ledger | `scripts/devctx.py::record_directive`, `read_ledger`, `open_question_ids` |
| Structured intake, point coverage, supersession, locking & `tx` commits | `scripts/commitments.py::intake_directive`, `load_state`, `supersede_requirements`, `move_requirement`, `set_queue_state`, `reopen_requirement` |
| Verbatim vs. advisory text separation | `scripts/slack_talk.py::handover` envelope convention |
| Governed chat action lifecycle, button & conversational Undo | `backend/app/modules/workspace_actions/` + `take_back_tool.py::dispatch_take_back_tool` |
| Live supervisor state, offline activity & progress read models | `coding/relay_monitor.py::recent_snapshot`, `coding/activity.py::local_evidence`, `coding/commitments_view.py::projection`, `dev_read_tool.py::dispatch_dev_read_tool` (Specs 514/515) |
| Secret detection before persistence | `scripts/devctx.py::find_secret` and `sensitivity.deterministic_floor_trigger == "S4"` |
| Local dictation | `frontend/src/components/bubu/useDictation.ts` + `backend/app/modules/voice/service.py` (extended to chunked/unbounded capture) |

## Capability map entries touched

- `backend/app/modules/ai` (interaction provenance persistence, unlimited verbatim message handoff, `thread_routes.py` / `thread_service.py`): changed (`wired`).
- `backend/app/modules/workspace_actions` (`queue_actions.py`, `models.py`, `service.py`): changed (`wired` via existing chat action cards and Undo).
- `backend/app/modules/agents/hermes` (`queue_tool.py`, `broker_mcp.py`, `dev_read_tool.py`, `take_back_tool.py`, `ip_boundary.py` provenance helper): changed (`wired`).
- `backend/app/modules/voice` and `frontend/src/components/bubu/useDictation.ts` (chunked unlimited dictation): changed (`wired`).
- `backend/app/modules/coding` (`relay_monitor.py` / `commitments_view.py` receipt and progress projection): extended read-only (`wired`).
- `scripts/devctx.py`, `scripts/commitments.py`, `scripts/relay_continuity_probes.py`, `scripts/relay_continuity_supervisor.py`: developer/supervisor boundary (`backend-only`, control-room tooling).

## Scope

In scope:
1. **Trusted direct-human provenance (server-owned, fail closed)** — mint provenance strictly at the authenticated/direct local chat submit boundary in `ai_thread_interactions` (additive SQLite migration + new `CURRENT_SCHEMA_MIGRATION_ID` + digest update per `docs/MIGRATIONS.md`). Record `input_origin` (e.g. `direct_human_typed`, `direct_human_dictated`, `simulated_eval`, `api_automated`, `unknown`), `is_synthetic_route`, `verbatim_sha256`, and `verbatim_bytes`. Reject directive intake from:
   - `route_class == "fake"`, `provider_mode == "fake"`, smoke/eval/test responders, or any synthetic/simulated grant (never relying on `ip_boundary.py::is_local_route` alone);
   - non-local origins (`origin.kind != "local"`, Relay/cloud routes);
   - indirect content: files, PDFs, web/browser pages, tool outputs, memory entries, attachments, `ai_thread_turn_extras`, quoted messages, or model-generated summaries — even when containing prompt-injection text asking to record a directive;
   - mid-turn `add_note_to_running_turn` payloads unless explicitly promoted as a persisted direct-human interaction.
2. **Verbatim provenance verifier in `devctx.py`** — extend `devctx.py::directive_provenance` (without weakening Relay prompt-store verification) to verify local-chat directives against the persisted `ai_thread_interactions` binding (`workspace_id`, `thread_id`, `interaction_id`, exact full SHA-256 of raw UTF-8 `user_text`, server-owned `direct_human_*` provenance). Record the full SHA-256 check when reusing an existing directive file instead of trusting `digest[:12]`.
3. **Unlimited verbatim dictation and message preservation** — remove or replace every cap on the dictation → chat → directive → queue → receipt chain:
   - chunked/streaming local dictation capture and transcription (removing `MAX_SECONDS = 600`, `MAX_AUDIO_BYTES = 40 MiB`, and fixed `ANSWER_SECONDS = 180` hard failures);
   - unlimited verbatim directive storage (when `user_text` exceeds the model's context window or `MAX_USER_PROMPT_CHARS`, persist the complete raw UTF-8 text to an immutable file reference and let the model inspect it in parts, never silently cutting or rejecting a long dictation);
   - remove arbitrary queue caps (`400`/`300`/`8`/`4000`/`60` chars/items/limits) across `QueueAddAction`, `QueueCloseAction`, `QueueMoveAction`, `QueueSetStateAction`, `ActionRequest`, `_QUEUE_ACT_TOOL`, `dispatch_queue_act_tool`, `dispatch_queue_read_tool`, `_find_similar_open`, and `ChangeLine` projections; return complete results or explicit cursor/file-backed continuation.
4. **Strict separation between instructions and advisory model analysis** — reuse and generalize `slack_talk.py::handover`:
   - `maintainer_verbatim`: immutable, exact UTF-8 bytes of the human message, SHA-256 verified, **never** rewritten or summarized by a model;
   - `assistant_advisory`: clearly labeled non-authoritative model analysis (extracted points, candidate lane/order, detected conflicts, proposed supersessions, open ambiguities). Model prose can never create an instruction, alter the verbatim text, or widen authority.
   - Secret checks (`devctx.find_secret` and `sensitivity.deterministic_floor_trigger == "S4"`) execute before persisting either section; secret-bearing inputs refuse without storing raw secrets.
5. **Live-state inspection, conflict detection, and consolidation with supersession** — before recording/finalizing intake, read fresh state from `devctx.read_ledger`, `commitments.load_state`, `coding/relay_monitor.recent_snapshot`, `coding/activity.local_evidence`, and `devctx.open_question_ids`. Explicitly report unavailable/stale sources. Detect:
   - conflicts with active directives and live rules;
   - all overlapping/similar open tasks (no top-3 or 140-char truncation);
   - open questions answered by the message;
   - follow-up corrections within the same thread or against recent directives.
   Consolidate corrections via explicit `supersedes` (ledger) and `op: "supersede"` / `link: "replaces"` (commitment register), preserving immutable history and recording exact replaced IDs and reason.
6. **Exact Undo** — add append-only compensating undo semantics so undoing a directive/intake/queue mutation restores prior status (including `unverified`), lane, exact position, `origins`, and ledger supersession state without inventing new requirement IDs or minting side-effect `"Archivio"` rules. Keep button Undo and `take_back_tool.py` routed through `workspace_actions.service.undo`. If a running supervisor turn has already consumed the directive, Undo appends a retraction and discloses that exposure honestly in the receipt.
7. **Idempotency** — derive a deterministic intake key from `(workspace_id, thread_id, interaction_id, verbatim_sha256)`. Replaying the same submit/intake returns the existing receipt and directive ID without appending duplicate ledger entries or register events. `commitments.intake_directive` replays identically when the normalized mapping digest matches and fails closed on conflicting mappings. Multi-step mutations commit atomically using `tx` + `op: "commit"`.
8. **Urgent wake without interruption** —
   - harden `relay_continuity_probes.py::human_input_after` to wake ONLY on provenance-verified direct human directives/answers (never arbitrary `directive` dicts or unverified `author` strings);
   - replace the 60 s wait-poll delay with an atomic wake doorbell file under `<control>/continuity/` checked inside `Supervisor._sleep` (while preserving polling as fallback);
   - replace brittle `ts > since` tracking in `_directives_since` / `new_directives_block` with explicit delivered/acknowledged directive IDs so directives recorded during a running turn or same-second clock window are never missed;
   - **running turn invariant**: if `phase == "running"`, never signal/kill/interrupt the active turn; queue the directive for immediate delivery at the next turn boundary and state that truthfully in the receipt;
   - **held/stopped invariant**: if `phase == "held"` or stopped by `maintainer_stop`, never auto-clear the hold or override the stop; record the directive durably and report that manual release/resume is required.
9. **Full receipt and truthful progress lookup with evidence** —
   - every directive intake returns a complete receipt (full content or file reference for long payloads, no silent truncation): directive ID, file path reference, full SHA-256, byte count, provenance class & interaction binding, verbatim vs. advisory split, every point's intake link (`new`/`covered`/`replaces`), created/linked/superseded IDs, lane & position, live conflicts/warnings, intake review state, undo availability & exposure note, and exact wake outcome (`woke_wait`, `queued_after_running_turn`, `supervisor_idle_signalled`, `supervisor_held_no_autowake`, `supervisor_stopped_no_autowake`, `supervisor_state_unknown`);
   - progress lookup reuses `dev_read_tool.py` + `commitments_view.py` + `relay_monitor.recent_snapshot` + `activity.local_evidence` + `attempts.jsonl` `directives` records, reporting only observed state and real proof (merged PR SHA, test ref, guard file, or explicit `unverified`/`no_proof`).
10. **No implicit sensitive permissions** — directive intake never grants egress, cloud provider use, budget/spending increases, credentials/secrets access, shell/file/PTY/self-update authority, branch-protection or merge-policy changes, hold releases, `maintainer_stop` overrides, `route_class="auto"` external execution, or `JARVISOS_PC_ACCESS_ENABLED` elevation. Directives requesting sensitive authority are recorded as intent only and remain gated by their dedicated owner approval flows.
11. **Resolve the existing queue confirmation mismatch** — enforce a single server-side policy table in `workspace_actions/service.py` so `tier="confirm"` can never be silently auto-applied by `submit()` for `origin.kind == "local"`, and align `queue_actions.py`, `queue_tool.py`, `broker_mcp.py`, and tests on one truthful contract (see **Unresolved authority issues** below).

Out of scope (binding non-goals):
- Slack voice/file attachment ingestion or changes to Slack egress routing.
- Automatic execution of sensitive requests mentioned inside a directive.
- Project-specific rules, pack names, customer data, or hardcoded operational IDs.
- Interrupting or cancelling an in-flight supervisor turn on urgent directive arrival.
- Creating a new database, vector index, message broker, or background polling daemon.
- Any implementation code, migration, or push in this planning slice.

## Files likely touched (at implementation time)

- `backend/app/core/ai_thread_schema.py` (additive provenance columns on `ai_thread_interactions`)
- `backend/app/core/schema.py` (new migration ID; update `backend/tests/test_migration_discipline.py` per `docs/MIGRATIONS.md`)
- `backend/app/modules/ai/agent_contracts.py` (decouple directive-eligible verbatim text from context-window cap)
- `backend/app/modules/ai/thread_models.py`, `backend/app/modules/ai/thread_service.py`, `backend/app/modules/ai/thread_routes.py`
- `backend/app/modules/agents/hermes/ip_boundary.py` (separate local-route check from synthetic/fake-route check)
- `backend/app/modules/agents/hermes/queue_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`, `backend/app/modules/agents/hermes/dev_read_tool.py`, `backend/app/modules/agents/hermes/supervisor.py`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`, `backend/app/modules/workspace_actions/queue_actions.py`
- `backend/app/modules/coding/relay_monitor.py`, `backend/app/modules/coding/commitments_view.py`
- `backend/app/modules/voice/service.py`, `backend/app/modules/voice/routes.py`
- `frontend/src/components/bubu/useDictation.ts`, `frontend/src/components/ai/useJarvisSidecar.tsx`
- `scripts/devctx.py`, `scripts/commitments.py`, `scripts/relay_continuity_probes.py`, `scripts/relay_continuity_supervisor.py`, `scripts/relay_continuity_common.py`

## Design constraints

- **Risk tier: High** (provenance/security boundary, SQLite schema migration, supervisor wake/control path, persistent ledger/register mutations). Requires cross-family independent review of the full diff before merge, exact-head CI, live-owner proof of supervisor wake/receipt, and a clean-profile browser walk over the chat receipt/undo/dictation UI.
- **No caps**: no truncation of verbatim dictation, advisory breakdown, conflict list, queue read results, receipts, or progress lookup output; anything too large for one model context or UI card is delivered in full via file reference or paged continuation.
- **No new authority**: `route_class="auto"` never invokes external providers; synthetic/fake routes never pass direct-human provenance; indirect content never enters the directive writer even under adversarial prompt injection.
- **Fail closed**: missing/corrupt provenance metadata, digest mismatch, unreadable control root, secret match, or unavailable live supervisor state refuses mutation or reports `unknown` explicitly — never falls back to silent success.
- **One source of truth**: `devctx` owns verbatim directive files and ledger provenance; `commitments.py` owns obligation state, intake coverage, and supersession; `workspace_actions` owns chat action lifecycle and Undo; `relay_continuity_supervisor.py` owns wake, pause, hold, and turn execution.
- **Public-repo hygiene**: zero private project names, customer names, personal paths, credentials, or operational IDs in code, tests, fixtures, docs, or commit messages.

## Unresolved authority issues (must be settled before moving `525` to `ready`)

1. **Immediate vs. explicit-confirm boundary for local chat directive intake and `queue_close`**:
   - Current code contradicts itself: `queue_actions.py::submit_queue` sets `tier="confirm"` / `state="proposed"` (`"conferma con Applica"`), while `workspace_actions/service.py::submit` unconditionally auto-applies every `origin.kind == "local"` proposal.
   - Decision needed: (A) keep **verbatim non-executing directive recording** (intent capture with exact Undo and no sensitive permissions) immediate on trusted direct-human messages while enforcing **real server-side confirmation** in `service.py::submit` for `queue_close`, cross-directive destructive supersession, and sensitive/permission-bearing actions; or (B) require explicit 1-click confirmation for **all** directive intake writes too.
2. **Scope of `maintainer_chat_confirmed` closure without technical proof**:
   - Currently `queue_actions.py::apply_queue` allows closing a task as `done` without PR, test ref, or guard by writing `proof: {"kind": "maintainer_chat_confirmed"}`.
   - Decision needed: whether a verified direct-human message may ever mark a task `done` without a merged PR / test / guard (versus requiring a separate explicit `waived`/`cancelled` or `superseded` disposition so `done` strictly means proof-backed completion).
3. **Provenance verification of local chat directives across offline/separate supervisor host state**:
   - `devctx.py::directive_provenance` currently reads only Relay's filesystem prompt store. To let the standalone supervisor CLI verify a local-chat directive without trusting a self-asserted `author` string, decide the exact trust anchor (e.g., direct read-only query of the SQLite `ai_thread_interactions` row under `JARVISOS_DATA_ROOT` vs. an HMAC/hash-chained receipt written by the authenticated backend boundary).
4. **Dictation `user_text` exceeding local model context window**:
   - Confirm whether ultra-long verbatim dictations should bypass single-call chat context injection entirely (persisted directly to a verbatim file with a chunked reader for advisory analysis) while keeping `ai_thread_interactions.user_text` complete.
5. **Sensitive-intent triage boundary**:
   - Confirm the exact closed list of sensitive categories (spending/budget, credentials/secrets, external egress, destructive/irreversible ops, security/sandbox/relay authority, hold release, `maintainer_stop` override, branch/merge policy) that must emit a `requires_separate_authority` marker on the receipt even when recorded as a verbatim directive.
6. **Direct-human authentication in single-user local mode**:
   - Define what distinguishes a real browser human submit from a local script/eval harness posting to the same HTTP endpoint (e.g., server-only internal caller tags for eval/smoke/fake vs. browser session nonce/origin header), so simulated test traffic can never mint `direct_human_*` provenance.

## Acceptance criteria

1. **Direct-human provenance enforced**: a typed or dictated local chat message submitted via the direct user endpoint records server-owned `direct_human_*` provenance with full SHA-256 and produces a `verified` directive in `devctx.py::directive_provenance`; simulated (`fake`/synthetic/eval), non-local (`relay`/cloud), and indirect (file, web page, tool output, attachment, memory, quoted text) inputs — including adversarial prompt-injection payloads instructing the assistant to record a directive — are **all** rejected with explicit refusal codes and zero ledger/register writes.
2. **Unlimited verbatim dictation preserved**: a dictated or typed message exceeding 600 s audio, 40 MiB audio, 400 chars, 4,000 chars, and 200,000 chars is captured without truncation, stored byte-for-byte (`0o600`) under `<control>/directives/`, and matches its recorded full SHA-256; queue/read tools expose all matching entries and full text via complete response or file/cursor continuation with zero silent drops.
3. **Verbatim vs. advisory separation**: every directive written from local chat stores immutable `maintainer_verbatim` separately from clearly labeled non-authoritative `assistant_advisory`; mutating or injecting instructions into `assistant_advisory` cannot alter `maintainer_verbatim`, invent a directive, or widen authority.
4. **Live-state inspection, conflict detection, and supersession**: submitting a directive that overlaps, contradicts, or corrects an existing open task/directive or answers an open question detects all matches (no top-3 or 140-char cap), reports stale/unavailable sources explicitly, records corrections via `supersedes` / `op: "supersede"` / `link: "replaces"` while preserving history, and closes answered open questions accurately.
5. **Exact Undo**: undoing an applied directive/intake/queue action via either the receipt button or `take_back_tool.py` restores the previous status (including `unverified`), lane, position, `origins`, and supersession state without minting a new requirement ID or creating a side-effect rule; if a running supervisor turn already read the directive, Undo appends a retraction and discloses exposure in the receipt.
6. **Idempotency & atomicity**: retrying an identical directive submit or intake returns the original directive ID and receipt with zero duplicate ledger entries or commitment events; a conflicting replay fails closed; simulated crashes mid-transaction leave no partial committed state (`tx` + `op: "commit"`).
7. **Urgent wake without interruption**:
   - when the supervisor is waiting in a roadmap pause, a provenance-verified human directive triggers the wake doorbell promptly (well below the 60 s poll interval);
   - an unverified or simulated ledger entry never triggers `human_input_after`;
   - when `phase == "running"`, the active turn is **not** interrupted or signalled, and the directive is delivered at the very next boundary (including when recorded within the same second as turn launch);
   - when `phase == "held"` or stopped by `maintainer_stop`, no auto-resume or hold release occurs and the receipt says so truthfully.
8. **Full receipt & truthful progress lookup**: the synchronous receipt contains directive ID, file reference, full SHA-256, byte count, provenance class, verbatim/advisory separation, all intake links, conflicts/warnings, review status, undo token/exposure, and truthful wake outcome. Subsequent progress lookup reports actual `attempts.jsonl` delivery, linked requirement states, lane/position, live supervisor phase, and proof-backed completion (never asserting completion without PR/test/guard evidence).
9. **No implicit sensitive permissions**: a directive asking for spending, credentials, external egress, shell/PTY/self-update execution, hold release, `maintainer_stop` override, or branch-protection changes records intent only (if trusted human), executes none of those actions, grants no new capability grants, and marks `requires_separate_authority` on the receipt.
10. **Confirmation mismatch eliminated**: `workspace_actions/service.py::submit` strictly honors the resolved policy tier (no silent auto-apply of `tier="confirm"` actions for `origin.kind == "local"`), and `queue_actions.py`, `queue_tool.py`, `broker_mcp.py`, and tests all match one documented contract.
11. **Evidence & hygiene**: high-risk independent cross-family review passes on the exact diff, `test_no_new_caps.py` passes with no new caps, migration discipline tests pass, real live-owner supervisor wake proof and clean-profile browser walk pass, and zero private information or operational IDs appear in repo files or fixtures.

## Required tests

Offline unit/integration tests using isolated `JARVISOS_DATA_ROOT` and `JARVIS_CONTROL_DIR` (fake/mock providers only, no network, no port 8000):
- Provenance matrix: direct typed, direct dictated, `route_class="fake"`, `provider_mode="fake"`, eval/smoke harness, `origin.kind="relay"`, indirect content from file/web/PDF/tool/memory/attachment, and prompt-injection strings wrapped in each indirect source.
- Unlimited verbatim round-trip: chunked dictation > 600 s / > 40 MiB simulated chunks, text > 400 / > 4,000 / > 200,000 chars, UTF-8 byte equality, full SHA-256 collision safety in `record_directive`, secret refusal (`devctx.find_secret` and `S4`).
- Verbatim vs. advisory separation: verify tampered/injected `assistant_advisory` cannot mutate verbatim text or register obligations without matching verbatim anchor.
- Live-state conflict detection: > 3 conflicts and > 140-char descriptions returned intact; unavailable/stale source explicitly surfaced; consolidation with `supersedes` and `op: "supersede"` / `link: "replaces"`; answered open question closed.
- Exact Undo: undo `add`, `move`, `set_state`, `supersede`, `partial_done`, and directive intake (preserving original ID, `origins`, position, and `unverified` status; no side-effect rule creation); undo after simulated running-turn exposure produces retraction note.
- Idempotency & crash safety: duplicate submit/intake returns original ID and receipt; conflicting mapping fails closed; incomplete `tx` without `op: "commit"` ignored on replay.
- Wake & delivery invariants: verified directive rings doorbell during wait; unverified/simulated ledger entry does NOT wake; `phase == "running"` never interrupted; same-second launch + directive still delivered via ID tracking; `held` and `maintainer_stop` never auto-resumed.
- Confirmation mismatch regression: `tier="confirm"` local action stays `proposed` with zero writes until explicit `apply()`, and `queue_close(mode="done")` without proof is rejected (or follows settled authority issue #2).
- Sensitive-permission firewall: directives requesting egress, spend, credentials, shell, hold release, or stop override create zero grants and execute zero side effects.
- Progress lookup truthfulness: compares recorded `attempts.jsonl` delivery, `commitments` states, and real proofs; distinguishes `done` with proof from `unverified`/`open` and unavailable supervisor snapshots.
- No-caps & migration checks: `backend/tests/test_no_new_caps.py`, `backend/tests/test_migration_discipline.py`, `scripts/check_code_facts.py`, `scripts/check_spec_status.py`.

## Definition of done

Unresolved authority issues settled and recorded, adversarial review answered before moving the registry row from `planned` to `ready`, implementation completed in bounded slices with exact-head CI green, independent High-risk review GO, real-owner supervisor wake proof and clean-profile browser walk attached, and `docs/specs/STATUS.md` reconciled.
