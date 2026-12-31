# 525 — Local chat to supervisor directive intake

Status: ready
Depends on: none
Per il maintainer: Dalla chat locale puoi affidare al coordinatore istruzioni anche molto lunghe con testo fedele, ricevuta completa, annullamento sicuro e verifica dei progressi su prove reali, senza concedere permessi operativi né interrompere il lavoro in corso.

## Goal

Define a single, bounded, high-risk intake pipeline that records a verified direct human message from the local Jarvis chat as an immutable, digest-verified supervisor directive in the existing `scripts/devctx.py` ledger and `scripts/commitments.py` register. It captures reversible non-executing intent only, preserves full text with continuation when needed, separates authoritative human text from advisory model output, supports conflict-safe undo and crash-recoverable idempotency, wakes an idle/waiting supervisor without interrupting an active turn, returns a full non-authorizing receipt, and reports progress only from observed evidence.

## Why

The repository already owns the verbatim directive ledger (`scripts/devctx.py`), the append-only commitment register (`scripts/commitments.py`), and chat action tracking (`backend/app/modules/workspace_actions/`). Today the chat queue path bypasses `devctx` and `commitments.intake_directive`, applies truncation caps across prompt/dictation/queue schemas, allows proof-less `done` closures, auto-applies `tier="confirm"` actions on local origins, falls back to the live control directory when `JARVIS_CONTROL_DIR` is unset, and has no trusted app/session boundary separating real human composer submissions from arbitrary local HTTP POSTs.

## Removes or replaces

- Replaces direct `chat-maintainer` writes in `backend/app/modules/workspace_actions/queue_actions.py::apply_queue` (which bypass `devctx.record_directive` and `commitments.intake_directive`) with the unified intake path.
- Removes proof-less `maintainer_chat_confirmed` `done` closures in both `backend/app/modules/workspace_actions/queue_actions.py::apply_queue` (`queue_close(mode="done")`) and `scripts/commitments.py::partial_done` (`maintainer_reason is not None and pr is None`).
- Fixes the `tier="confirm"` bypass where `backend/app/modules/workspace_actions/service.py::submit` auto-applies every `origin.kind == "local"` proposal, while preserving unrelated existing action policy.
- Replaces lossy `backend/app/modules/workspace_actions/queue_actions.py::undo_queue` behaviors (`add_again` inventing a new ID and dropping metadata; `archive_added` creating a side-effect rule) with conflict-safe compensating restoration.
- Removes truncation/length/item caps along the directive intake, queue read/write, conflict, and receipt path (using file-backed or paged continuation when payloads exceed context or transport budgets).
- Replaces unverified wake checks in `scripts/relay_continuity_probes.py::human_input_after` and timestamp-only `ts > since` tracking in `scripts/relay_continuity_supervisor.py::new_directives_block`.
- Does **not** introduce a second directive database, event bus, daemon, or unrelated rewrite of non-queue `workspace_actions` surfaces.

## What you will see

Apri la chat locale di Jarvis, scrivi o detta un'istruzione anche molto lunga e inviala al coordinatore: la ricevuta mostra il testo integrale separato dalla lettura di supporto, eventuali conflitti e lo stato reale del supervisore.
Se vuoi correggere o annullare, puoi sostituire l'istruzione precedente oppure usare Annulla sulla ricevuta senza sovrascrivere modifiche successive.
Quando chiedi a che punto è un'istruzione, vedi solo lo stato osservato e le prove effettive, mai chiusure date per fatte senza verifica.

## Binding decisions (resolving the six open questions)

| # | Question | Binding decision | Current gap / impact |
| --- | --- | --- | --- |
| 1 | Immediate vs. confirm boundary | Immediate recording applies **only** to reversible, non-executing intent capture (trusted direct-human directive intake). Preserve existing unrelated `workspace_actions` policy; enforce real server-side confirmation wherever an action declares `tier="confirm"` (e.g., `queue_close`, destructive/cross-directive supersession). | `backend/app/modules/workspace_actions/service.py::submit` currently auto-applies all `origin.kind == "local"` proposals. |
| 2 | Proof-less `done` closures | Require actual evidence for `done` (`scripts/commitments.py::_validate_done_proof`). A chat message or directive receipt never marks a task `done` without proof; without proof, only intent recording, explicit non-`done` disposition, or leaving the task `open`/`unverified` is allowed. | Both `backend/app/modules/workspace_actions/queue_actions.py::apply_queue` and `scripts/commitments.py::partial_done` currently emit `maintainer_chat_confirmed`. |
| 3 | Cross-host / CLI provenance verification | Verify against the **original protected record**, never a self-asserted `author`, `source`, or ledger copy. For local-chat directives (`source == "local-chat"`), `scripts/devctx.py::directive_provenance` opens `JARVISOS_DATA_ROOT/jarvisos.db` read-only (`?mode=ro`) and verifies that `ai_thread_interactions` contains the referenced `interaction_id` with `origin_kind == "direct_human_composer"`, matching `verbatim_sha256`, and byte-identical `prompt` against the directive's `maintainer_verbatim` section. If the DB or row is absent, unreadable, or mismatched, report the concrete gap and **fail closed** (unverified, no wake). | Resolved by Slice 1 + Slice 2 (mirrors Relay's prompt-store verification). |
| 4 | Ultra-long text exceeding model context | **Preserve full text with continuation when needed.** Never drop, reject, or silently truncate verbatim input, conflict lists, queue reads, receipts, or progress lookups; deliver complete payloads via immutable file reference or paged/chunked continuation. | Prompt, dictation, and queue schemas currently impose hard caps (`MAX_USER_PROMPT_CHARS`, `MAX_PROMPT_CHARS`, `MAX_SECONDS`, `MAX_AUDIO_BYTES`, `ANSWER_SECONDS`, `400`/`300`/`8`/`4000`/`60`). |
| 5 | Sensitive-intent authorization boundary | **Never authorize operations through this receipt.** Regardless of wording or category, directive intake grants zero execution, egress, cloud, budget, credential, shell/file/PTY/self-update, branch/merge, hold-release, `maintainer_stop`-override, or external `route_class="auto"` authority. | Sensitive requests may be recorded as intent only (when provenance is verified) and stay gated by each owner's separate approval flow. |
| 6 | Direct-human authentication in local mode | Direct composer intent and an immutable server-owned message identity must be captured **before any model sees context**. The model can never supply `source`, `issuer`, `consent`, or replacement authority. FastAPI (`create_app`) mints an ephemeral per-process 32-byte secret; `GET /api/ai/composer-session` (rejecting cross-site `Sec-Fetch-Site`) issues an `HttpOnly; SameSite=Strict` session cookie plus paired HMAC `X-Jarvis-Composer-Token`. `submit_ai_thread_interaction` sets `origin_kind = "direct_human_composer"` only when the cookie+token HMAC matches, `route_class != "fake"`, `provider_mode != "fake"`, `JARVISOS_LIVE_DIRECTIVES_ENABLED == "1"` (set only by `scripts/jarvisos_launcher.py`), and the turn is not document-only, simulated, or `add_note_to_running_turn`. Local route, nonce alone, or arbitrary HTTP POST is rejected. | Resolved by Slice 2 + Slice 3. |

## Code facts checked at `d48097678`

- `backend/app/main.py::create_app` registers `CORSMiddleware` and `ProcessTimingMiddleware` only; the FastAPI app has no HTTP authentication, session cookie, CSRF token, or user-principal middleware.
- `backend/app/modules/runner/origin.py::require_runner_origin` documents itself as a browser/CSRF guard (not authentication), allows missing `Origin` headers for non-browser local clients, and is not attached to `backend/app/modules/ai/thread_routes.py::submit_ai_thread_interaction`.
- `backend/app/modules/ai/thread_routes.py::submit_ai_thread_interaction` accepts unauthenticated HTTP POSTs with caller-supplied `request_id`, `prompt`, and `route_class`; `backend/app/modules/ai/thread_routes.py::add_note_to_running_turn` bypasses `ai_thread_interactions`.
- `backend/app/core/ai_thread_schema.py::AI_THREAD_SCHEMA_STATEMENTS` defines `ai_thread_interactions` with no immutable composer-intent or server-owned provenance columns; `backend/app/core/schema.py::CURRENT_SCHEMA_MIGRATION_ID` tracks additive schema migrations.
- `backend/app/modules/ai/thread_service.py::submit_interaction` enforces `backend/app/modules/ai/agent_contracts.py::MAX_USER_PROMPT_CHARS` (200,000 chars); `frontend/src/components/ai/useJarvisSidecar.tsx::MAX_PROMPT_CHARS` mirrors 200,000 chars.
- `backend/app/modules/ai/thread_service.py::_run_document_turn` isolates private document threads, and `backend/app/modules/ai/thread_service.py::_turn_route` sets `route_class` / `is_local` grant constraints.
- `backend/app/modules/agents/hermes/ip_boundary.py::is_local_route` treats `route_class == "fake"` as local, so local-route checks alone do not reject synthetic or simulated runs.
- `backend/app/modules/agents/hermes/document_chat.py::work_report` separates read-only document mode from queue-mutation prompts.
- `backend/app/modules/workspace_actions/service.py::submit` auto-applies every `origin.kind == "local"` outcome with `state == "proposed"`, bypassing `tier="confirm"`.
- `backend/app/modules/workspace_actions/service.py::find_local_duplicate` deduplicates only matching `request_digest` within one `interaction_id`; it does not coordinate cross-store directive idempotency.
- `backend/app/modules/workspace_actions/queue_actions.py::submit_queue` sets `tier="confirm"` / `state="proposed"` for `queue_add`/`queue_close` and calls `backend/app/modules/workspace_actions/queue_actions.py::_find_similar_open` (top 3 matches, 140-char truncation).
- `backend/app/modules/workspace_actions/queue_actions.py::apply_queue` hardcodes `origins=["chat-maintainer"]` (bypassing `devctx` and `commitments.intake_directive`) and allows `queue_close(mode="done")` without proof to write `maintainer_chat_confirmed`.
- `backend/app/modules/workspace_actions/queue_actions.py::undo_queue` replays `add_again` via `add_requirement` (new ID, dropped metadata) and `archive_added` via `backend/app/modules/workspace_actions/queue_actions.py::_archive_rule` (side-effect rule), without checking for later edits.
- `backend/app/modules/workspace_actions/models.py::QueueAddAction`, `backend/app/modules/workspace_actions/models.py::QueueCloseAction`, `backend/app/modules/workspace_actions/models.py::QueueMoveAction`, `backend/app/modules/workspace_actions/models.py::QueueSetStateAction`, and `backend/app/modules/workspace_actions/models.py::ActionRequest` carry hardcoded length/count caps (`400`, `300`, `8`, `4000`, `40`).
- `backend/app/modules/agents/hermes/broker_mcp.py::_QUEUE_ACT_TOOL` repeats schema caps (`maxItems: 8`, `400`, `300`, `4000`) and states `queue_add`/`queue_close` are `"written at once and can be undone"`, while `backend/app/modules/agents/hermes/queue_tool.py::dispatch_queue_act_tool` rejects batches outside `1..8` and its docstring claims `"1-click Apply"`, and `backend/app/modules/agents/hermes/queue_tool.py::dispatch_queue_read_tool` clamps `limit` to `1..60` without continuation.
- `backend/app/modules/agents/hermes/dev_read_tool.py::dispatch_dev_read_tool` provides read-only supervisor/activity/directive views with internal field slices (`[:300]`, `[:160]`, `[:900]`, `[:400]`, `[:260]`).
- `backend/app/modules/agents/hermes/take_back_tool.py::dispatch_take_back_tool` exposes conversational undo via `backend/app/modules/workspace_actions/service.py::undo`.
- `backend/app/modules/workspace_actions/queue_actions.py::_control_dir`, `backend/app/modules/agents/hermes/queue_tool.py::_control_dir`, `backend/app/modules/coding/commitments_view.py::projection`, and `backend/app/modules/local_ai/runtime/model_registry.py::_local_workers_control_dir` fall back to `Path.home() / "jarvis-control/work"` when `JARVIS_CONTROL_DIR` is unset; `backend/app/modules/coding/relay_monitor.py::hostops_spool` checks that same default path when reading live state.
- `backend/app/modules/coding/relay_monitor.py::recent_snapshot`, `backend/app/modules/coding/activity.py::local_evidence`, and `backend/app/modules/coding/commitments_view.py::projection` supply live supervisor, offline activity, and commitment read projections.
- `backend/app/modules/ai/sensitivity.py::deterministic_floor_trigger` detects `S4` secret-bearing content; `scripts/devctx.py::find_secret` checks secrets before ledger writes.
- `scripts/devctx.py::record_directive` writes raw UTF-8 markdown (`0o600`), computes SHA-256, appends via `scripts/devctx.py::append_entry` (file-locked ledger append only, no cross-store tx), has no idempotency key, and reuses the first file matching `digest[:12]` without full SHA-256 verification.
- `scripts/devctx.py::directive_provenance` verifies directives only against Relay's prompt store using `scripts/devctx.py::maintainer_prompt_text`.
- `scripts/devctx.py::open_question_ids` and `scripts/devctx.py::read_ledger` read active ledger state and open questions.
- `scripts/commitments.py::intake_directive` validates point coverage against `scripts/commitments.py::_load_ledger_directive`, enforces lexical anchoring, rejects duplicate `directive_id` intake, and appends committed multi-event batches checked by `scripts/commitments.py::_filter_committed_tx` (scoped to `events.jsonl` only).
- `scripts/commitments.py::partial_done` allows writing `proof: {"kind": "maintainer_chat_confirmed"}` when `maintainer_reason is not None and pr is None`, bypassing `scripts/commitments.py::_validate_done_proof` used by `scripts/commitments.py::mark_done`.
- `scripts/commitments.py::replay` handles `done`, `reopen`, `unverify`, `supersede`, `move`, `queue_state`, `link_origin`, and `intake`, with no un-supersede/restore op; `scripts/commitments.py::reopen_requirement` rejects `superseded` tasks.
- `scripts/commitments.py::load_state` and `scripts/commitments.py::supersede_requirements` own register replay and explicit supersession.
- `scripts/slack_talk.py::handover` separates verbatim maintainer text from non-authoritative model commentary.
- `scripts/relay_continuity_probes.py::human_input_after` wakes on any post-`since` `directive` entry where `author` starts with `"maintainer"` or `isinstance(entry.get("directive"), dict)`, with no provenance verification.
- `scripts/relay_continuity_supervisor.py::Supervisor._poll_external_wait` polls the ledger every `scripts/relay_continuity_common.py::DIRECTIVE_POLL_SECONDS` (60 s) during a roadmap pause only; `scripts/relay_continuity_supervisor.py::Supervisor._sleep` sleeps in up to 5 s chunks checking only `stop_requested()`.
- `scripts/relay_continuity_supervisor.py::Supervisor._directives_since` and `scripts/relay_continuity_supervisor.py::new_directives_block` rely on `ts > since` string comparisons rather than delivered directive IDs.
- `frontend/src/components/bubu/useDictation.ts::MAX_SECONDS` (600 s), `backend/app/modules/voice/service.py::MAX_AUDIO_BYTES` (40 MiB), and `backend/app/modules/voice/service.py::ANSWER_SECONDS` (180 s) cap local voice dictation.

## Capability map entries touched

- `backend/app/modules/ai`: immutable composer-intent/provenance persistence and full-text continuation handoff (`wired`).
- `backend/app/modules/workspace_actions`: `queue_actions.py`, `models.py`, and `tier="confirm"` enforcement in `service.py` without altering unrelated surfaces (`wired`).
- `backend/app/modules/agents/hermes`: `queue_tool.py`, `broker_mcp.py`, `dev_read_tool.py`, `ip_boundary.py` synthetic-route separation (`wired`).
- `backend/app/modules/voice` and `frontend/src/components/bubu/useDictation.ts`: lift dictation caps via chunked/continuation delivery (`wired`).
- `backend/app/modules/coding`: read-only receipt/progress projection reuse (`wired`).
- `scripts/devctx.py`, `scripts/commitments.py`, `scripts/relay_continuity_probes.py`, `scripts/relay_continuity_supervisor.py`: control-room provenance, restore, crash recovery, and wake (`backend-only`).

## Scope

### In scope — Binding outcomes (required invariants)

1. **Provenance & trust boundary (fail closed):** direct composer intent and an immutable server-owned message identity are captured *before* any model sees context. The model can never supply `source`, `issuer`, `consent`, or replacement authority. Synthetic/fake routes, non-local/Relay origins, indirect content (files, PDFs, web pages, tool outputs, memory, attachments, quoted text, `add_note_to_running_turn`), local-route checks alone, static nonces alone, and arbitrary HTTP POSTs are rejected. Verification checks the original protected record; if the trust anchor is absent or unverifiable, report the concrete gap and fail closed with zero directive writes and zero wakes.
2. **Isolated simulation/eval roots:** simulations, evals, smokes, and synthetic runs execute exclusively on isolated data/control roots with no write access to the live directive writer or default control directory.
3. **Immediate reversible non-executing intent only:** trusted intake records intent immediately with exact undo and authorizes zero operations. Existing unrelated `workspace_actions` policy stays intact; actions declaring `tier="confirm"` (including `queue_close` and destructive/cross-directive supersession) require real server-side confirmation.
4. **Full text & continuation:** no truncation, silent drop, or hard length/item cap across dictation, prompt persistence, directive storage, conflict detection, queue read/write, receipts, or progress lookup. Content exceeding context or transport budgets is delivered in full via file reference or paged/chunked continuation. Full SHA-256 equality (not `digest[:12]`) governs directive file reuse.
5. **Verbatim vs. advisory separation & secret refusal:** immutable human text is stored separately from clearly labeled non-authoritative model analysis (reusing the `scripts/slack_talk.py::handover` pattern). Model prose cannot alter verbatim text or create obligations. Secret detection (`scripts/devctx.py::find_secret`, `S4`) refuses persistence before either section is written.
6. **Live-state conflict check & supersession:** read fresh ledger, commitment, supervisor, activity, and open-question state; surface unavailable/stale sources explicitly; return all overlapping open items (no top-3/140-char cap); record corrections via explicit `supersedes` / `op: "supersede"` / `link: "replaces"` while preserving history.
7. **Safe restoration without clobbering later edits:** undoing a directive/intake/queue action restores prior status (including `unverified`), lane, position, `origins`, and supersession state without minting new IDs or side-effect rules. If later edits touched the same record, restoration must detect the conflict and avoid clobbering them (fail closed or append targeted non-destructive compensation). If a running supervisor turn already read the directive, undo appends a retraction and discloses exposure in the receipt.
8. **Idempotency & crash recovery across stores:** identical retries return the original directive ID and receipt without duplicate writes; conflicting replays fail closed. Crashes between SQLite, `<control>/directives/` + `ledger.jsonl`, `events.jsonl`, and any wake signal recover cleanly without partial committed state, dangling references, or loss of earlier valid points.
9. **Urgent wake without interruption:** `human_input_after` wakes only on provenance-verified human directives/answers. Waiting roadmap pauses wake promptly without waiting for the 60 s poll interval. Delivery tracks explicit directive IDs (not `ts > since`) so same-second launches never drop directives. Running turns (`phase == "running"`), holds (`phase == "held"`), and `maintainer_stop` are never interrupted, signalled, or auto-resumed; the receipt states the actual wake outcome truthfully.
10. **Full receipt & evidence-backed progress lookup:** receipts carry directive ID, file ref, full SHA-256, bytes, provenance class, verbatim/advisory split, intake links, conflicts/warnings, undo status/exposure, non-authorizing marker, and truthful wake outcome. Progress lookups report observed state and real proof only; `done` always requires proof per `scripts/commitments.py::_validate_done_proof`.

### In scope — Suggested mechanisms (non-binding design options)

- Additive columns on `ai_thread_interactions` (with a new `CURRENT_SCHEMA_MIGRATION_ID` and migration digest update per `docs/MIGRATIONS.md`) to store immutable composer-intent metadata, `verbatim_sha256`, and `verbatim_bytes`.
- Read-only verification against the protected original record store **or** a server-signed/MAC'd immutable receipt bound to a key outside eval/model reach (final choice depends on resolving blockers 1–2).
- File-backed immutable verbatim artifact plus paged reader when `user_text` exceeds context limits; chunked upload/transcription for local dictation.
- An atomic wake doorbell file under `<control>/continuity/` checked inside `Supervisor._sleep`, keeping ledger polling as fallback.
- A deterministic cross-store state machine / idempotency key `(workspace_id, thread_id, interaction_id, verbatim_sha256)` with a durable reconciliation pass on startup/retry.
- Additive `commitments.py` restore/retraction event ops and a `devctx.py` retraction ledger entry (preserving append-only history).
- Reconciling `queue_tool.py`, `broker_mcp.py`, `queue_actions.py`, and `service.py` docs/schemas on one confirmed contract.

### Out of scope (binding non-goals)

- Rewriting unrelated `workspace_actions` surfaces or their existing local auto-apply behavior.
- Slack ingestion/egress changes or redesigning the voice stack beyond lifting directive-path caps / enabling continuation.
- Introducing a new database, vector index, message broker, or background polling daemon.
- Granting any operational permission via directive intake receipts.
- Interrupting or cancelling an in-flight supervisor turn.
- Project-specific rules, pack names, private data, or hardcoded operational IDs.
- Implementation code, migrations, or git push in this planning revision.

## Resolved design & implementation slices

All seven technical gaps are settled into three bounded implementation slices:

1. **Slice 1 — Control-room provenance, restore & wake (`scripts/devctx.py`, `scripts/commitments.py`, `scripts/relay_continuity_*.py`)**:
   - `scripts/devctx.py::record_directive`: full SHA-256 verification on filename collision (never reuse a different file matching `digest[:12]`), optional `idempotency_key`, and additive `retract_directive` entry kind preserving append-only history.
   - `scripts/devctx.py::directive_provenance`: for `source == "local-chat"`, open `JARVISOS_DATA_ROOT/jarvisos.db` read-only and verify `ai_thread_interactions(id, origin_kind="direct_human_composer", verbatim_sha256, prompt)` byte-for-byte against `maintainer_verbatim`; fail closed on any gap.
   - `scripts/commitments.py`: remove proof-less `maintainer_chat_confirmed` closure in `partial_done`; add `op: "restore_snapshot"` in `replay` with optimistic post-action revision check so undo restores prior status (including `unverified`), lane, position, `origins`, and `superseded_by` without clobbering later edits.
   - `scripts/relay_continuity_probes.py` & `scripts/relay_continuity_supervisor.py`: `human_input_after` wakes only on provenance-verified human entries; atomic `<control>/continuity/wake-doorbell.json` checked inside `Supervisor._sleep` (never interrupting `running`, `held`, or `maintainer_stop`); explicit delivered directive-ID tracking replacing `ts > since`.
2. **Slice 2 — Backend trust boundary, unified directive intake & policy cleanup (`backend/app/...`)**:
   - Ephemeral per-process `composer_token_secret` in `backend/app/main.py::create_app`, `GET /api/ai/composer-session` (`HttpOnly; SameSite=Strict` cookie + paired HMAC `X-Jarvis-Composer-Token`), additive migration on `ai_thread_interactions` (`origin_kind`, `verbatim_sha256`, `verbatim_bytes`) with updated `CURRENT_SCHEMA_MIGRATION_ID` and `test_migration_discipline.py`.
   - Unified directive intake in `workspace_actions/queue_actions.py` using deterministic `idempotency_key = (workspace_id, thread_id, interaction_id, verbatim_sha256)` across SQLite `pending_directive` → `devctx.record_directive` → `commitments.intake_directive` → atomic wake doorbell → `applied`, reading `maintainer_verbatim` exclusively from `ai_thread_interactions` (never model arguments) and separating `assistant_advisory`.
   - Fail-closed `_control_dir()` on write paths when `JARVIS_CONTROL_DIR` is unset or `JARVISOS_LIVE_DIRECTIVES_ENABLED != "1"`; fix `service.py::submit` so `tier="confirm"` queue actions stay `proposed` while immediate reversible recording applies only to `directive_record`; remove proof-less `done` in `apply_queue`; lift hardcoded length/item caps in `models.py`, `queue_tool.py`, `broker_mcp.py`, `dev_read_tool.py`, `agent_contracts.py`; separate `route_class == "fake"` in `ip_boundary.py`.
3. **Slice 3 — Frontend composer token, receipt/undo UI & dictation continuation (`frontend/...`, `backend/app/modules/voice/service.py`)**:
   - Fetch and attach `X-Jarvis-Composer-Token` on real human composer submissions in `useJarvisSidecar.tsx`; render full non-authorizing receipt (verbatim vs. advisory split, conflicts, wake state, Undo button) and real observed progress; remove `MAX_PROMPT_CHARS`, `MAX_SECONDS`, `MAX_AUDIO_BYTES`, and `ANSWER_SECONDS` via chunked dictation upload/transcription; clean-profile Chromium walk.

## Files likely touched (at implementation time)

- `backend/app/main.py`, `backend/app/core/ai_thread_schema.py`, `backend/app/core/schema.py` (plus `backend/tests/test_migration_discipline.py`)
- `backend/app/modules/ai/agent_contracts.py`, `backend/app/modules/ai/thread_models.py`, `backend/app/modules/ai/thread_service.py`, `backend/app/modules/ai/thread_routes.py`
- `backend/app/modules/agents/hermes/ip_boundary.py`, `backend/app/modules/agents/hermes/queue_tool.py`, `backend/app/modules/agents/hermes/broker_mcp.py`, `backend/app/modules/agents/hermes/dev_read_tool.py`
- `backend/app/modules/workspace_actions/models.py`, `backend/app/modules/workspace_actions/service.py`, `backend/app/modules/workspace_actions/queue_actions.py`
- `backend/app/modules/coding/relay_monitor.py`, `backend/app/modules/coding/commitments_view.py`
- `backend/app/modules/voice/service.py`, `frontend/src/components/bubu/useDictation.ts`, `frontend/src/components/ai/useJarvisSidecar.tsx`
- `scripts/devctx.py`, `scripts/commitments.py`, `scripts/relay_continuity_probes.py`, `scripts/relay_continuity_supervisor.py`, `scripts/relay_continuity_common.py`

## Design constraints

- **Risk tier: High** (trust/provenance boundary, SQLite migration, supervisor wake/control path, persistent ledger/register mutations). Requires independent cross-family diff review, exact-head CI, live-owner wake proof, and a clean-profile browser walk over receipt/undo/dictation UI before maintainer review.
- **No caps & fail closed:** no silent truncation; missing trust anchors, corrupt metadata, digest mismatches, secret matches, or unreadable live state refuse or report `unknown` explicitly.
- **One source of truth:** `devctx.py` owns verbatim directives/ledger; `commitments.py` owns obligation state/coverage/supersession; `workspace_actions` owns action lifecycle/undo; `relay_continuity_supervisor.py` owns wake/pause/hold/turns.
- **Public-repo hygiene:** no private project names, customer names, personal paths, credentials, or operational IDs in code, tests, fixtures, docs, or commits.

## Acceptance criteria

1. **Trusted provenance & fail-closed anchor:** verified direct composer submissions bind immutable server-owned identity before any model sees context and pass `scripts/devctx.py::directive_provenance`; missing trust anchor, synthetic/fake routes, non-local/Relay origins, indirect content (including prompt injection), model-supplied `source`/`issuer`/`consent`/replacement claims, local-route-only checks, nonce-only checks, and arbitrary local HTTP POSTs fail closed with zero ledger/register writes and zero wakes.
2. **Isolated simulations/evals:** evals, smokes, and synthetic runs cannot reach or write the live control directory or directive writer, even when `JARVIS_CONTROL_DIR` is omitted.
3. **Policy & non-authorizing receipt:** immediate recording applies only to reversible non-executing intent; `tier="confirm"` actions stay `proposed` until explicit confirmation while unrelated `workspace_actions` surfaces keep existing behavior; directives grant zero operational permissions and mark receipts non-authorizing.
4. **Proof-backed `done` only:** both `queue_close(mode="done")` and `scripts/commitments.py::partial_done` refuse proof-less `maintainer_chat_confirmed` completions; `done` requires real evidence per `scripts/commitments.py::_validate_done_proof`.
5. **Full text & continuation:** payloads exceeding `600 s` / `40 MiB` audio, `400`, `4,000`, and `200,000` chars are preserved byte-for-byte with full SHA-256 verification (no `digest[:12]` collision reuse); queue/conflict/receipt/progress outputs expose all items via complete response or continuation.
6. **Verbatim vs. advisory & secrets:** `assistant_advisory` cannot alter immutable `maintainer_verbatim` or invent obligations; secret-bearing inputs refuse without storing raw secrets.
7. **Live-state check & supersession:** all overlapping open items and stale/unavailable sources are reported without truncation; corrections supersede explicitly while preserving history.
8. **Conflict-safe restoration:** undo via receipt button or `take_back_tool.py` restores original ID/status (including `unverified`)/lane/position/`origins` without side-effect rules; later edits to the same record are never clobbered; running-turn exposure appends a retraction and discloses exposure.
9. **Idempotency & cross-store crash recovery:** duplicate submits return the original ID/receipt with zero duplicate writes; conflicting replays fail closed; simulated crashes between SQLite, directives/ledger, `events.jsonl`, and wake doorbell recover cleanly and preserve earlier valid points.
10. **Non-interrupting wake & truthful lookup:** verified directives wake waiting pauses promptly and deliver across same-second turn launches via directive ID tracking; unverified entries never wake; `phase == "running"`, `phase == "held"`, and `maintainer_stop` are never interrupted or auto-resumed; receipts and progress lookups report observed state and real proof only.
11. **Checks & hygiene:** `backend/tests/test_no_new_caps.py`, `backend/tests/test_migration_discipline.py`, `scripts/check_code_facts.py`, `scripts/check_spec_status.py`, High-risk independent review, live-owner wake proof, and clean-profile browser walk pass with zero private material.

## Required tests

Offline unit/integration tests on isolated `JARVISOS_DATA_ROOT` and `JARVIS_CONTROL_DIR` (fake/mock providers only, no network, no port 8000):

- **Provenance & isolation:** direct composer vs. arbitrary HTTP POST, missing trust anchor, `route_class="fake"`, `provider_mode="fake"`, Relay origin, indirect content (file/PDF/web/tool/memory/attachment/note) with prompt injection, model-supplied `source`/`issuer`/`consent`, and unset `JARVIS_CONTROL_DIR` failing closed instead of touching `Path.home()`.
- **Policy & proof-less `done` regression:** `tier="confirm"` stays `proposed` on local origin; unrelated surface policy unchanged; receipt grants zero capabilities; `queue_close(mode="done")` and `partial_done` without valid proof both fail.
- **Full text, collisions & secrets:** > 600 s / > 40 MiB chunked dictation, > 400 / > 4,000 / > 200,000 char text, byte equality, full SHA-256 collision check in `record_directive`, continuation cursors/files, `find_secret` and `S4` refusal.
- **Separation, live state & supersession:** tampered advisory cannot alter verbatim; > 3 conflicts and > 140-char descriptions preserved; stale/unavailable sources surfaced; explicit supersession and open-question closure.
- **Safe undo & crash recovery:** undo restores prior state without side-effect rules; post-action edit conflict is never clobbered; undo after simulated running-turn exposure appends retraction; injected crashes between SQLite, ledger, `events.jsonl`, and wake doorbell recover cleanly preserving earlier valid points; duplicate/conflicting replay idempotency.
- **Wake & truthful lookup:** verified directive wakes pause; unverified entry does not; `running` not interrupted; same-second launch delivered via ID tracking; `held`/`maintainer_stop` never auto-resumed; progress lookup distinguishes proof-backed `done` from `open`/`unverified`/`unknown`.
- **Gates:** `test_no_new_caps.py`, `test_migration_discipline.py`, `check_code_facts.py`, `check_spec_status.py`.

## Definition of done

All three slices implemented with exact-head CI green, independent High-risk review GO, real-owner supervisor wake proof and clean-profile browser walk attached, and `docs/specs/STATUS.md` reconciled.
