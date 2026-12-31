# 524 — Simulated conversations viewer and human feedback

Depends on: none
Per il maintainer: Nello storico delle conversazioni si possono aprire in sola lettura le conversazioni simulate, distinguendo chiaramente chi scrive, leggendo tempi, token e strumenti usati per ogni risposta e lasciando un giudizio sul singolo turno o sull'intera conversazione, senza toccare memoria, decisioni o chat reali.

## Goal

Provide isolated, read-only storage, local retrieval APIs, and a chat-history viewer for simulated conversations. Users can open imported simulated transcripts from the normal conversation history list with unambiguous author attribution, per-answer metrics and tool usage, and persistent human feedback attached either to an exact turn or to the whole conversation. Simulated transcripts and feedback never cross-contaminate live chat threads, memory, retrieval indexes, decisions, or tool context, and repeated imports never silently orphan or retarget existing human feedback.

## Why

Automated and supervisor-driven simulation runs need to be reviewed in the same place where the user reads normal conversations, with reliable timing, token, tool, and verdict evidence. Isolating them in dedicated tables and suppressing live chat mutation controls lets quality review happen inside JarvisOS without polluting project truth or silently altering feedback attached to earlier transcripts.

## Removes or replaces

Nothing is removed or replaced. Existing ordinary chat threads (`ai_threads`, `ai_thread_interactions`), living memory search, canonical retrieval owners, decisions, and agent tools remain intact and do not absorb simulated conversations.

## What you will see

Nella tendina dello storico delle conversazioni vedi le conversazioni simulate contrassegnate come simulazione e filtrabili con la stessa ricerca.
Aprendo una simulazione vedi un avviso di sola lettura, gli autori distinti tra interlocutore simulato e assistente, i tempi, i token e gli strumenti usati su ogni risposta, e nessun modulo per inviare messaggi reali.
Sotto ogni risposta valutabile e in fondo alla trascrizione puoi salvare un giudizio testuale che resta recuperabile anche dopo una riapertura o una nuova importazione della stessa simulazione.

## Code facts checked at `2082a34d`

- `backend/app/core/schema.py::CURRENT_SCHEMA_MIGRATION_ID` tracks the latest additive SQLite migration (`0052_design_component_generic_cfd_postprocess_undo` at `2082a34d`), alongside `backend/app/core/schema.py::SCHEMA_MIGRATION_RECORDS`, `backend/app/core/schema.py::SCHEMA_STATEMENTS`, and `backend/app/core/schema.py::SCHEMA_INDEX_STATEMENTS`.
- `backend/app/core/database.py::open_sqlite_connection` enables `PRAGMA foreign_keys = ON` and `WAL` mode (for writable connections); `backend/app/core/database.py::initialize_database` executes `SCHEMA_STATEMENTS` and `SCHEMA_INDEX_STATEMENTS`.
- `backend/tests/test_migration_discipline.py::BASE_CREATE_ONLY_SHA256` pins the create-only schema digest and must be updated deliberately when adding new `CREATE TABLE IF NOT EXISTS` statements.
- `backend/app/modules/ai/routes.py::router` mounts AI sub-routers under `/ai` (including `thread_router` and `jarvis_context_router`).
- `backend/app/modules/ai/thread_service.py::list_threads` reads exclusively from `ai_threads`; ordinary threads and interactions are stored in `ai_threads` and `ai_thread_interactions`.
- `backend/app/modules/ai/retrieval_owners.py::canonical_owner_documents` and `backend/app/modules/ai/retrieval_owners.py::_owner_fingerprints` enumerate canonical retrieval owners and watermark tables (`ai_threads`, `ai_thread_interactions`, `decisions`, etc.).
- `backend/app/modules/memory/living_memory.py::search_past_chats` queries `ai_thread_interactions` joined to `ai_threads` with `persistence_state = 'captured'` only; it is invoked by `jarvis_memory_read` in `backend/app/modules/agents/hermes/memory_tool.py`.
- `frontend/src/components/ai/useJarvisSidecar.tsx::useJarvisSidecar` renders the conversation history `<details className="jarvis-sidecar__history">`, the transcript list, `ResearchJobsControls`, `pinnedContent`, and the live composer form; it also exposes live submission through `registerBubuHandlers` and reuses `modelDisplayName` and `compactTokens`.

## Capability map entries touched

- `backend/app/modules/ai`: adds simulated conversation storage, service, and routes under `/ai/simulated-conversations`.
- `GET /ai/simulated-conversations`: `wired` (called by the sidecar history list).
- `GET /ai/simulated-conversations/{conversation_id}`: `wired` (called when opening a simulated transcript in the sidecar).
- `GET /ai/simulated-conversations/{conversation_id}/feedback`: local retrieval endpoint; mark `backend-only` in `backend/app/modules/ai/module.toml` with a clear reason if not called directly by the frontend, or wire it explicitly.
- `POST /ai/simulated-conversations/{conversation_id}/feedback`: `wired` (called when saving human feedback from the sidecar).
- `POST /ai/simulated-conversations`: external/local importer endpoint; declare `backend-only` with a clear reason in `backend/app/modules/ai/module.toml` (not exposed as a browser mutation control).
- Regenerate `docs/MODULES.md` (`python scripts/gen_modules.py`) and check whether `frontend/src/api/generated` (`python scripts/generate_frontend_contracts.py`) must be regenerated for the new API surface.

## Scope

In scope:
- Dedicated SQLite tables (additive migration) for simulated conversations, turns, and human feedback, separate from ordinary chat and project-truth tables.
- Local API endpoints to import/update simulated transcripts, list and inspect transcripts (with workspace scoping), and append/list human feedback bound to an exact turn or to the whole conversation.
- Access from the normal sidecar conversation history list with clear visual labeling (`Simulazione` badge) and search filtering across ordinary and simulated entries.
- Read-only transcript view with an explicit isolation banner, unambiguous author labels for simulated caller vs assistant (including model attribution when present), per-answer timing/token/throughput metrics, and readable tool usage.
- Human feedback UI for individual evaluable turns and for the whole conversation, persisted locally and reloaded with the transcript.
- Safe repeated-import semantics that never silently orphan or retarget existing turn-level feedback.
- Explicit workspace scoping and leak prevention across all list, detail, import, and feedback paths.

Out of scope (binding non-goals):
- Executing or continuing a simulated conversation from the browser UI.
- Indexing simulated conversations or their feedback into `ai_threads`, `ai_thread_interactions`, `decisions`, `context_records_fts`, `living_memory`, `retrieval_owners`, `events`, or `ai_jobs`.
- Exposing simulated conversations or their feedback to Hermes/agent tools or cloud escalation paths.
- Automatic grading, rubric scoring, or LLM-generated feedback (Spec 062 remains separate and blocked).
- Deleting or editing previously submitted human feedback records (append-only review trail unless a later spec defines revisioning).
- Adding pagination caps, turn limits, or content truncation that hides transcript or feedback data.

## Files likely touched

- `backend/app/core/simulated_conversation_schema.py`
- `backend/app/core/schema.py`
- `backend/app/modules/ai/simulated_conversations.py`
- `backend/app/modules/ai/simulated_conversation_routes.py`
- `backend/app/modules/ai/routes.py`
- `backend/app/modules/ai/module.toml`
- `backend/tests/test_migration_discipline.py`
- `backend/tests/test_simulated_conversations.py`
- `frontend/src/api/simulatedConversations.ts`
- `frontend/src/components/ai/useJarvisSidecar.tsx`
- `frontend/src/styles/ai-threads.css`
- `frontend/package.json`
- `frontend/tests/524-simulated-conversations.mjs`
- `e2e/` (new clean-profile browser walk covering the three `What you will see` lines)
- `docs/MODULES.md` (generated, never hand-edited)

## Design constraints

- **Strict isolation**: Simulated conversations live solely in dedicated tables (`simulated_conversations`, `simulated_conversation_turns`, `simulated_conversation_feedback`). They must never write to `ai_threads`, `ai_thread_interactions`, `decisions`, `events`, `ai_jobs`, `context_records_fts`, or living memory files, and must never appear in `canonical_owner_documents`, `search_past_chats`, or agent tools.
- **Unambiguous authorship**: Every turn must persist and display an explicit speaker role (`supervisor_sim` vs `assistant`). A simulated caller must never render as a real user message, and an assistant turn must remain clearly identifiable as part of a simulated transcript (including `model_id` when supplied, and a simulated indicator even if `model_id` is absent).
- **Exact feedback binding and repeated-import integrity**: Turn-level feedback must bind to a verifiable turn identity (not merely an unguarded integer `turn_index` that can dangle or point to a different turn after delete-and-reinsert). Repeated import with the same `external_id` must never silently orphan or retarget existing feedback when turns are removed, inserted, reordered, renumbered, or have their speaker or content changed.
- Treat each imported transcript as an immutable snapshot. Serialize import and feedback writes. Identical retries return the stored snapshot without replacing rows. Reject any changed snapshot or scope under the same external ID with 409, even before the first review, so a stale browser cannot annotate different content. Test concurrent writers and stale views.
- **Workspace isolation**: Workspace-scoped simulated conversations must remain scoped to their owning workspace across list, detail, import, and feedback operations. Re-importing with the same `external_id` must not silently move a conversation and its feedback to a different workspace. If global (`workspace_id IS NULL`) transcripts remain supported, they must be explicitly labeled as global in list and banner views so they are never mistaken for project-specific data, and `workspace_id` values must be validated against existing workspaces or follow an explicitly documented contract.
- **Read-only UI boundary**: Selecting a simulated conversation must suppress every live mutation path in the sidecar: composer form, `ResearchJobsControls`, live `pinnedContent` mutations, and external/shortcut `submit` handlers (such as `registerBubuHandlers`).
- **No caps**: Never cap or truncate transcript content, tool lists, feedback lists, or history entries to make them fit; follow `AGENTS.md` ("First rule: no caps").
- **Migration safety**: Adding migration `0053_simulated_conversations` requires updating `CURRENT_SCHEMA_MIGRATION_ID`, `SCHEMA_MIGRATION_RECORDS`, and `BASE_CREATE_ONLY_SHA256` with a reviewed comment, and keeping all statements additive (`CREATE TABLE IF NOT EXISTS`).
- **No private data or operational IDs**: Fixtures, tests, docs, and examples must use generic synthetic content only.
- **Local-only / offline testing**: All automated tests run offline with isolated `JARVISOS_DATA_ROOT`.

## Acceptance criteria

1. **Additive schema migration**: On both a fresh database and an upgraded pre-0053 database, `initialize_database()` creates the three simulated-conversation tables and indexes, records migration `0053_simulated_conversations` in `SCHEMA_MIGRATION_RECORDS` as current, and passes `test_migration_discipline.py` with the reviewed `BASE_CREATE_ONLY_SHA256`.
2. **Complete cross-contamination isolation**: Importing simulated conversations containing unique marker tokens and saving feedback leaves `ai_threads`, `ai_thread_interactions`, `decisions`, `events`, `ai_jobs`, and `context_records_fts` unchanged; `search_past_chats` returns no matches across workspaces; `canonical_owner_documents` (exercised with at least one real record seeded) emits no document with those markers or a simulated authority owner; and no Hermes/agent tool exposes simulated rows.
3. **Accessible in normal history**: Simulated conversations appear in the sidecar's normal conversation history list with a visible `Simulazione` badge, remain accessible even when the workspace has zero real `ai_threads`, are ordered truthfully alongside or clearly separated from ordinary threads without misleading recency, and are matched by the history search filter (title, subject, model, branch) without hiding failures silently.
4. **Unambiguous authors and context banner**: Opening a simulated conversation displays a clear read-only isolation banner (including subject, branch, model, simulator model, status, and global-vs-workspace scope when applicable). Each turn clearly distinguishes `supervisor_sim` (`Supervisor (simulazione)`) from `assistant` (showing the assistant model when available and still marking it simulated when `model_id` is absent).
5. **Per-answer metrics and tool usage**: Assistant turns display available `elapsed_ms`, `input_tokens`, `output_tokens`, and `tokens_per_second`, plus human-readable `tools_used` (including structured tool objects without rendering `[object Object]`). Negative or non-finite metric values (`NaN`, `Infinity`) are rejected with `422`. `raw_usage` is preserved verbatim in the API response (and either inspectable in UI or documented as API-only).
6. **Human feedback on exact turn or whole conversation**: Feedback accepts a non-empty `note`, optional `verdict`, and `turn_index` (or `null` for overall conversation feedback). Invalid targets (unknown conversation -> `404`, blank note / negative index / non-existent turn -> `422`) are rejected. Every saved feedback item is retrievable via both detail and feedback endpoints and visible in the UI — either by restricting turn-level feedback to rendered evaluable turns or by rendering existing feedback on every turn that can store it (including `supervisor_sim`).
7. **Repeated-import feedback safety (no silent orphan or retarget)**:
   - Re-importing an identical transcript with the same `external_id` is idempotent: it keeps the same conversation `id` and preserves every existing feedback record attached to the exact same turn content and speaker.
   - Re-importing with the same `external_id` when any turn referenced by existing feedback is deleted, reindexed, reordered, or changed in `speaker` or `content` fails with `409 Conflict` — it never silently leaves feedback dangling without UI visibility and never silently retargets feedback to a different turn.
   - Re-importing with the same `external_id` and a different `workspace_id` fails explicitly rather than silently moving the conversation and its feedback across workspaces.
   - Importing without `external_id` either requires `external_id` or documents explicitly that each call creates a distinct record.
8. **Workspace scoping on read and write**: Listing with `workspace_id` returns only records belonging to that workspace (plus explicitly labeled global records if retained). Detail and feedback endpoints enforce workspace scope consistency (rejecting mismatched `workspace_id` when provided, and documenting single-user local behavior otherwise), and invalid/unknown `workspace_id` values on import are rejected or governed by a foreign key.
9. **Read-only UI isolation**: While a simulated conversation is selected, the ordinary composer, `ResearchJobsControls`, live sensitivity notices, and any external/shortcut live-submit trigger (`registerBubuHandlers` or equivalent) cannot submit a live turn against or contaminate the viewer state; switching away to a real thread or another workspace resets simulated drafts, errors, and in-flight feedback state cleanly so no stale error or feedback update leaks into the next view.
10. **Docs, contracts, and checks**: `backend/app/modules/ai/module.toml` accurately classifies any `backend-only` route (notably `POST /ai/simulated-conversations`), `docs/MODULES.md` is freshly generated, `test_no_new_caps.py` passes, and `frontend/src/api/generated` status is explicitly reconciled (regenerated or documented as exempt).
11. **Browser walk evidence**: A clean-profile Playwright walk under `e2e/` opens a simulated conversation from `/` using visible controls, verifies the three `What you will see` lines (history badge & search, read-only banner + unambiguous authors + metrics/tools + absent composer, feedback saved and persisted after reload), and attaches evidence before maintainer review.

## Required tests

- Backend offline tests (`backend/tests/test_simulated_conversations.py` with isolated `JARVISOS_DATA_ROOT`):
  - Upgrade path and fresh-DB migration check for `0053_simulated_conversations`.
  - Full isolation: `ai_threads`, `ai_thread_interactions`, `decisions`, `events`, `ai_jobs`, `context_records_fts` counts unchanged; `search_past_chats` returns empty; `canonical_owner_documents` (with seeded ordinary records across owners including `ai_threads` and `modeling`) contains zero simulated markers or simulated owner refs.
  - Idempotent re-import with identical `external_id` and unchanged turns preserves conversation `id`, turn identity, and feedback bindings.
  - Conflicting re-imports with existing feedback: (a) shorter turn list removing a feedback-targeted turn, (b) reordering/inserting a turn at the front shifting `turn_index`, (c) modifying `speaker` or `content` at a feedback-targeted `turn_index`, and (d) changing `workspace_id` — each must be refused with a conflict, never silently orphaned or retargeted.
  - Validation tests: blank title, blank note, negative/missing `turn_index`, duplicate `turn_index`, negative/`NaN`/`Infinity` metrics, invalid `speaker`, invalid/non-existent `workspace_id` (if FK/validation enforced), and feedback targeting a `supervisor_sim` turn (verifying consistent API + UI contract).
  - Workspace filtering and cross-workspace read/feedback scoping tests, including explicit behavior for `workspace_id IS NULL`.
  - Error path tests (`404` on unknown conversation id, `409` on conflicting re-import if chosen, `422` on invalid input).
- Frontend static test (`frontend/tests/524-simulated-conversations.mjs`):
  - Verifies API paths, history badge/search, empty-threads visibility, read-only banner, author labels, metrics and object-safe tool rendering, status/global labeling, feedback box coverage, and suppression of composer, `ResearchJobsControls`, and live submit paths while a simulated conversation is selected.
- Clean-profile browser walk (`e2e/`):
  - Seeds one isolated simulated conversation (with `tools_used` including strings and objects, metrics, and both speakers) and opens it from `/` through the normal history dropdown; verifies search, badge, read-only banner, author labels, metrics, tools, absence of composer, and saving + reloading both turn-level and overall feedback.

## Risk

**High**: introduces additive SQLite migration `0053_simulated_conversations` (updating `CURRENT_SCHEMA_MIGRATION_ID` and `BASE_CREATE_ONLY_SHA256`), defines a cross-workspace and retrieval isolation boundary, and changes the primary sidecar chat UI (requiring a clean-profile `e2e/` browser walk and an independent full-diff review before merge).

## Definition of done

- All acceptance criteria met with no open P0/P1 findings (especially repeated-import feedback integrity, workspace scoping, and browser walk evidence).
- Backend lint (`ruff`) and focused tests pass, `test_migration_discipline.py` and `test_no_new_caps.py` pass, frontend `.mjs` tests + `tsc` + `vite build` pass, and clean-profile `e2e/` browser walk passes with attached evidence.
- `docs/MODULES.md` and `backend/app/modules/ai/module.toml` are current; `frontend/src/api/generated` status is reconciled.
- Independent High-risk review completed on the exact head; `docs/specs/STATUS.md` updated truthfully when moving from `planned` to `ready` -> `in_review` -> `merged`.
