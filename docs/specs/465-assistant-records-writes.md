# 465 — ASSISTANT-RECORDS-WRITES-1

Status: ready
Depends on: none

## Goal

From any Jarvis conversation in a workspace, the assistant can write roadmap items, dated reminders and project
decisions, and change the ledger state of a stored decision. Under the maintainer's 2026-12-09/2026-12-10 rule
(`L20261210100849-533c` Lane A item 10), there is **no confirmation card**: each valid write executes immediately
(`tier = "immediate"`) in one atomic transaction, is marked **"scritto dall'assistente"** in both the chat card and
the target screen, and is undoable in one click while the record is untouched. That marking + one-click undo is the
deterministic promotion rule (AGENTS.md rule 7). A decision carries a ledger state separate from its approval:
`working`, `discarded` (with reason), `parked` (with reopen condition), or `superseded` (by another decision). The
assistant can read back open roadmap items, upcoming reminders and decisions with their ledger state, with explicit
bounds.

## Why

Directive `L20261208075023-3247` §2.1 ("connect what exists" first) and `L20261210100849-533c` Lane A item 10: the
Development module and the Project Knowledge decision owner exist, but the assistant can only read decisions and
cannot write either. Spec 464 rules 1 and 11 (start from stored state; recap with parked items and reopen conditions)
need these records. This is the write half of family F7 (`L20261208181949-6c4c` §3); open points, hypotheses and the
side panel are later slices.

## Removes or replaces

Nothing removed. Spec 122 (`JARVIS-DEVELOPMENT-ACTIONS-1`, trigger-deferred until "the operator asks Jarvis to act on
Roadmap") has its trigger met by directive `3247` §2.1; this slice replaces 122's create part with a narrower contract
(immediate create and one-click Undo; no scheduling, dependency or reconciliation proposals). The 122 STATUS row is
updated to point here for that part.

## Ownership decisions

- **Decisions are owned by the Project Knowledge decision owner (`modeling/project_knowledge_owner.py`)**, the
  authoritative owner of the `decisions` table (`create_decision_in_transaction`, `update_decision_in_transaction`,
  `retire_decision_in_transaction`). On submit of a `decisions` request, the backend executes those canonical owner
  functions sequentially in one `BEGIN IMMEDIATE` transaction on the same connection that saves the `applied`
  `workspace_actions` outcome and `undo_snapshot_json`. It does **not** create an un-reconciled
  `project_knowledge_revisions` `working` row (which `approve_draft` creates without mutating `decisions`, and which
  would later duplicate creates or fail `reconcile()` with `stale`). Any failure rolls back both the decision mutations
  and the outcome. The Memory proposal path (`memory/service.py`) is not used: its statuses mean "AI proposal accepted
  or rejected", not the ledger state of a decision.
- **Deterministic promotion rule (AGENTS.md rule 7) without a confirmation card.** Every assistant-written decision is
  stored with `origin = "assistant"` and `source_ai_job_id` (populated from `ActionOrigin.ai_job_id`, plus
  `status = "accepted"` so Memory Review does not duplicate it as a pending memory proposal); every assistant-written
  roadmap item and calendar reminder is stored with `created_by = "assistant"`. Both the chat action card
  (`WorkspaceActionCards.tsx`) and the target screens (Development → Roadmap / Calendar, Memory → Project Basis)
  display the **"scritto dall'assistente"** badge on these records, and the action card offers one-click **Undo**
  backed by `undo_snapshot_json`.
- **Ledger state is a separate field, not `status`.** Four nullable additive columns on `decisions`: `ledger_state`
  (`working`, `discarded`, `parked`, `superseded`), `ledger_reason`, `reopen_condition`, `superseded_by_decision_id`.
  `status` and `basis_lifecycle_state` keep their meaning for both owners.
- **Roadmap items and reminders are owned by Development.** A `development` surface in `workspace_actions` calls
  in-transaction variants of `create_roadmap_item`, `create_calendar_allocation` and the two deletes (same module,
  sharing one connection, events in the same transaction), and saves the `applied` outcome + `undo_snapshot_json` in
  that same transaction.
- **One owner per request.** A request is either `development` or `decisions`; mixed requests are refused at submit.
  Atomicity is therefore inside one owner's transaction.

## What you will see

- Nel pannello Jarvis, se scrivi per esempio "ricordami venerdì di ordinare i tubi" o "segna questa decisione come
  parcheggiata finché non arriva la prova", l'assistente scrive subito la voce (nessuna scheda di conferma/Apply) e
  mostra una scheda **"scritto dall'assistente"** con tutti i campi salvati (titolo, data, stato, motivo / condizione
  di riapertura) e il pulsante **Undo** in un clic.
- Subito dopo la risposta il promemoria compare in **Development → Roadmap → Calendar** alla data giusta, la nuova
  voce nella **Roadmap**, e la decisione in **Memory → Project Basis** con il badge **"scritto dall'assistente"** e il
  suo stato (`working`, `discarded` con motivo, `parked` con condizione di riapertura, o `superseded`).
- **Undo** sulla scheda rimuove subito le voci create o ripristina lo stato precedente della decisione se nel frattempo
  non sono state modificate; in una nuova conversazione l'assistente legge e cita le decisioni e i promemoria salvati
  tramite `jarvis_records_read`.

## Code facts checked at `bcf71f22`

- `backend/app/modules/workspace_actions/models.py::ActionRequest` is the typed request for assistant writes; its
  `surface` (`Surface`) is `process`, `bluecad`, `studio`, `versions`, or `environment`, and `actions_match_surface`
  enforces one action family per surface. `ActionOrigin` carries `kind`, `thread_id`, `interaction_id`, `relay_run_id`,
  and `model` (and gains optional `ai_job_id` here). `ActionOutcome` carries `state` (`proposed`, `applied`, `undone`,
  …), `tier` (`immediate`, `confirm`, `none`), `changes` and `undo_available`.
- `backend/app/modules/workspace_actions/service.py::submit` dispatches per surface and persists `undo_snapshot_json`
  on `workspace_actions` (`_store` / `_save_outcome`, added in Spec 464 slice 2).
- `backend/app/modules/ai/thread_service.py::_install_surface_grants`, `backend/app/modules/ai/thread_service.py::_turn_tools`,
  and `backend/app/modules/ai/thread_service.py::_TOOL_ACTIVITY` own Hermes surface grants, per-turn 7-tool admission
  (`backend/tests/test_hermes_local_budget_368.py`), and activity labels.
- `backend/app/modules/agents/hermes/broker_mcp.py::_VERSIONS_ACT_TOOL` is the narrow act tool schema pattern;
  `backend/app/modules/agents/hermes/tool_disclosure.py::TOOL_AREAS` groups tools for progressive disclosure.
- `backend/app/core/development_schema.py` defines `roadmap_items` and `calendar_allocations`, both already having
  `created_by TEXT NOT NULL` and `revision INTEGER NOT NULL DEFAULT 1`.
- `backend/app/modules/development/service.py::create_roadmap_item`,
  `backend/app/modules/development/service.py::create_calendar_allocation`,
  `backend/app/modules/development/service.py::delete_roadmap_item`, and
  `backend/app/modules/development/service.py::delete_calendar_allocation` are the owner writes; deletes take
  `expected_revision` (and `delete_roadmap_item` must also check `roadmap_object_links` in `development_schema.py`
  alongside `roadmap_dependencies` and `calendar_allocations` so Undo never hits a raw `IntegrityError`).
  `backend/app/modules/development/models.py::CalendarEventType` already includes `reminder`.
- `backend/app/core/schema.py` table `decisions` already has `origin TEXT NOT NULL DEFAULT 'user'`,
  `source_ai_job_id TEXT`, and `status TEXT NOT NULL DEFAULT 'draft'`, with no columns for `ledger_state`,
  `ledger_reason`, `reopen_condition`, or `superseded_by_decision_id`.
- `backend/app/modules/modeling/project_knowledge_owner.py::create_decision_in_transaction`,
  `backend/app/modules/modeling/project_knowledge_owner.py::update_decision_in_transaction`, and
  `backend/app/modules/modeling/project_knowledge_owner.py::retire_decision_in_transaction` write `decisions` in one
  transaction with `status` and `basis_lifecycle_state` (`active`/`retired`).
  `backend/app/modules/modeling/service.py::list_decisions` currently returns all `decisions` rows without filtering
  `basis_lifecycle_state = 'active'`; it is updated here (`include_retired: bool = False`) so retired/undone decisions
  are excluded from Memory → Project Basis, `jarvis_records_read`, and AI context.
- `frontend/src/components/fusion/FinalOperatorReadSurface.tsx` renders Memory → Project Basis; its Decisions rows show
  title and `status` only.
- `frontend/src/components/ai/WorkspaceActionCards.tsx` renders any outcome's `changes` and renders the one-click
  `Undo` button whenever `action.state === "applied" && action.undo_available`.
- `frontend/src/api/workspaceActions.ts` manually types `surface`, `frontend/src/api/development.ts` types
  `RoadmapItem` and `CalendarAllocation` (adding optional `created_by`), and
  `frontend/src/components/ai/workspaceActionPresentation.ts` (`isToolCallShaped`) matches `jarvis_*_(act|read)` tool
  names and `actionOps`.

## Scope

In scope:
- Two workspace-wide (not route-bound) surfaces in `ActionRequest`: `development` and `decisions`.
- **Hermes registration & 7-tool budget**:
  - Add `jarvis_records_read` and `jarvis_records_act` in `backend/app/modules/agents/hermes/broker_mcp.py`, keeping
    schemas compatible with `compact_tool_schemas` (no `maxLength` or `additionalProperties` after compaction), and
    update `backend/tests/test_hermes_runtime.py::test_mcp_protocol_discloses_only_broker_tool`.
  - Register `"jarvis.records_read"` (`READ`) and `"jarvis.records_act"` (`PROPOSE`) in `supervisor.py`,
    `worker_shim.py`, `provenance.py`, and `tool_disclosure.py::TOOL_AREAS["project_memory"]`.
  - In `backend/app/modules/ai/thread_service.py`:
    - Issue `jarvis.records_read` and `jarvis.records_act` grants in `_install_surface_grants` across all surfaces
      (including `"none"`, alongside `jarvis.calc_run`).
    - Add `"jarvis_records_read"` and `"jarvis_records_act"` to `_TOOL_ACTIVITY`.
    - In `_turn_tools`: check records keywords (`{"roadmap", "reminder", "reminders", "promemoria", "ricordami",
      "calendar", "calendario", "decision", "decisions", "decisione", "decisioni", "parked", "discarded",
      "superseded"}`) **before** `retrieval` and at the front of `specialized` so `["records_read", "records_act"]`
      are reliably admitted within `len(names) <= 7` across all surfaces (`test_hermes_local_budget_368.py`).
- `jarvis_records_read` returns three lists, each with `total` and `truncated`: roadmap items not Done or Cancelled
  (ordered by `must_finish_before` then `created_at`, at most 50); reminders from now to 30 days ahead (ordered by
  `start_instant`, at most 50); active decisions (`basis_lifecycle_state = 'active'`) with `origin`, `ledger_state`,
  `ledger_reason`, `reopen_condition` and `superseded_by_decision_id` (ordered by `updated_at` descending, at most
  100). The tool text says a missing item may lie beyond the bound when `truncated` is true.
- `jarvis_records_act`, up to 8 actions of one owner, **always `tier = "immediate"`** (saved immediately in one atomic
  transaction, `state = "applied"`, `undo_available = True`, `undo_snapshot_json` stored):
  - `add_roadmap_item`: `title`, `item_type`, optional `priority`, `description`, `cannot_start_before`,
    `must_finish_before`, `done_when`, and optional `user_words` + `said_on` (the operator's own request and its date,
    written into `notes` as the record of a chat request, directive `3247` §1.6); sets `created_by = "assistant"`.
  - `add_reminder`: `title`, `date`, optional local `time`, IANA `timezone`, `description`, optional `roadmap_item_id`
    (existing, or the index of an `add_roadmap_item` in the same request). Without a time it is all-day (local midnight
    to next local midnight); with a time it lasts 15 minutes. A non-existent or ambiguous local time (DST clock change)
    and a reminder in the past are refused; sets `created_by = "assistant"`.
  - `record_decision`: `title`, `decision_text`, `rationale`, `ledger_state`, `ledger_reason` (required for `discarded`
    and `superseded`), `reopen_condition` (required for `parked`), `superseded_by` (required for `superseded`: an
    existing active decision id, or the 0-based index of an earlier `record_decision` in the same request, resolved to
    its created `id` inside the transaction; out-of-range, self, or forward indices are refused before any write); sets
    `origin = "assistant"`, `source_ai_job_id` (from `ActionOrigin.ai_job_id`), and `status = "accepted"`.
  - `set_decision_state`: `decision_id`, `expected_updated_at`, new `ledger_state` with the same rules; if the stored
    `updated_at` differs, refuses with `stale` and writes nothing.
- The immediate action card lists every persisted field untruncated, with resolved references, resolved local start/end
  of reminders, before/after ledger state for `set_decision_state`, the **"scritto dall'assistente"** badge, and the
  one-click **Undo** button.
- Additive SQLite migration (new `CURRENT_SCHEMA_MIGRATION_ID` + digest update in
  `backend/tests/test_migration_discipline.py`) adding the four nullable `decisions` columns (`ledger_state`,
  `ledger_reason`, `reopen_condition`, `superseded_by_decision_id`); Project Knowledge decision create/update models
  and owner gain them (plus `origin` / `source_ai_job_id` passthrough).
- One-click **Undo**: deletes the roadmap items and reminders created by the action (reminders first) when each is
  still at `revision == 1` and nothing else references the roadmap item (checking `roadmap_dependencies`,
  `calendar_allocations`, and `roadmap_object_links`); for decisions, runs `retire_decision_in_transaction` (for
  created decisions) and `update_decision_in_transaction` (to restore previous ledger fields) in one `BEGIN IMMEDIATE`
  transaction when each decision's `updated_at` is unchanged, leaving retired decisions excluded from
  `list_decisions` / Memory → Project Basis and `jarvis_records_read`. Otherwise Undo is refused with a plain reason
  and nothing changes.
- Frontend:
  - `frontend/src/api/workspaceActions.ts` (`surface` union gains `"development" | "decisions"`),
    `frontend/src/api/development.ts` (`RoadmapItem` and `CalendarAllocation` declare `created_by?: string`).
  - `WorkspaceActionCards.tsx` / `workspaceActionPresentation.ts`: `"scritto dall'assistente"` badge, clear field
    summary for `development` and `decisions` immediate outcomes, `isToolCallShaped` updated for `records` and the new
    ops, and one-click **Undo**.
  - `FinalOperatorReadSurface.tsx` (Memory → Project Basis): show `ledger_state`, `ledger_reason`, `reopen_condition`,
    `superseded_by_decision_id`, and `"scritto dall'assistente"` badge when `origin === "assistant"`.
  - Development Roadmap / Calendar items show `"scritto dall'assistente"` when `created_by === "assistant"`.
  - Regenerated frontend contracts (`scripts/generate_frontend_contracts.py`) and module map (`scripts/gen_modules.py`).

Out of scope (binding non-goals):
- Confirmation cards or Apply-before-write gates for `development` or `decisions` records.
- Editing roadmap items or reminders other than through Undo; scheduling, dependencies, links.
- Requirements, parameters, assumptions; changes to the Memory proposal lifecycle.
- Open points, hypotheses, per-point tables and the side panel (F7 later slices); notifications when a reminder is due.

## Files likely touched

- `backend/app/modules/workspace_actions/models.py`, `service.py` (or a new `records_actions.py` beside
  `bluecad_actions.py`)
- `backend/app/modules/agents/hermes/broker_mcp.py`, `tool_disclosure.py`, `supervisor.py`, `worker_shim.py`,
  `provenance.py`
- `backend/app/modules/ai/thread_service.py`
- `backend/app/modules/development/service.py` (in-transaction variants + `roadmap_object_links` check in
  `delete_roadmap_item`), `backend/app/modules/modeling/project_knowledge_owner.py`,
  `backend/app/modules/modeling/service.py` (`list_decisions` active filter), `backend/app/modules/modeling/models.py`,
  `backend/app/modules/project_knowledge/models.py`; `backend/app/core/schema.py`;
  `backend/tests/test_migration_discipline.py`
- `frontend/src/api/workspaceActions.ts`, `frontend/src/api/development.ts`,
  `frontend/src/components/ai/WorkspaceActionCards.tsx`, `workspaceActionPresentation.ts`,
  `frontend/src/components/fusion/FinalOperatorReadSurface.tsx`, Development roadmap/calendar item views,
  `frontend/src/api/generated`, `frontend/tests/`
- `docs/specs/STATUS.md` (rows 465 and 122)

## Design constraints

- Writes go only through the owners' existing functions (or thin in-transaction variants of them in the same module);
  no direct SQL to `roadmap_items`, `calendar_allocations`, or `decisions` from `workspace_actions`.
- `set_decision_state` re-validates `expected_updated_at` inside the `BEGIN IMMEDIATE` transaction; a mismatch returns
  `stale` and writes nothing.
- Secret-like text in any field refuses the request with the same redaction rule as the `versions` surface; no field
  value is logged in events.
- Dates are validated: a reminder in the past is refused; `said_on` is not in the future.
- Existing surface grants and behaviour are unchanged; a turn on a Design route keeps its surface grants and also gets
  the records grants.

## Acceptance criteria

1. A `development` request with an `add_roadmap_item` and an `add_reminder` referencing it executes immediately
   (`tier = "immediate"`, `state = "applied"`, `undo_available = True`), persisting both rows with
   `created_by = "assistant"` and listing every persisted field in the outcome.
2. A `decisions` request with two `record_decision` (the second superseding the first by intra-request index) and one
   `set_decision_state` on a pre-existing decision executes immediately in one `BEGIN IMMEDIATE` transaction through
   `modeling/project_knowledge_owner.py`, persisting all three changes to `decisions` with `origin = "assistant"`,
   `source_ai_job_id`, and `status = "accepted"` (immediately visible in `list_decisions` / Memory → Project Basis and
   `jarvis_records_read`, with no conflicting un-reconciled `working` revision).
3. A failure injected after the first owner write (both surfaces; for decisions, after the decision owner writes and
   before the outcome save) rolls back cleanly, leaving no row, event, or applied outcome.
4. A `set_decision_state` whose decision's `updated_at` differs from `expected_updated_at` ends `stale` with nothing
   written.
5. Missing `ledger_reason` or `reopen_condition`, a mixed-owner request, a past reminder, an ambiguous or non-existent
   local time and secret-like text are each refused at submit with a plain reason and nothing written.
6. One-click **Undo** removes untouched created records and restores a changed decision's ledger fields; after an edit
   of the record, or with another reference to the roadmap item, Undo is refused with a plain reason and nothing
   changes.
7. Every Hermes interaction in a workspace on a non-Design route has `jarvis.records_read`/`jarvis.records_act` grants;
   a Design route keeps its surface grants and also has the records grants; `_turn_tools` admits `records_read` and
   `records_act` on records/reminder/decision questions while keeping `len(names) <= 7` across all surfaces
   (`test_hermes_local_budget_368.py`).
8. `jarvis_records_read` honours the bounds and order above and reports `total` and `truncated`.
9. The migration is additive with a new `CURRENT_SCHEMA_MIGRATION_ID`; an existing data root opens and its decisions
   read unchanged, with null ledger fields.
10. Clean-profile AI browser walk (`e2e/records_writes_walk.mjs`) from `/` with a deterministic offline scripted write:
    the immediate action card shows `"scritto dall'assistente"`, exact fields of a reminder and a parked decision, and
    **Undo** (no Apply button); the reminder appears in Development → Roadmap → Calendar and the decision in Memory →
    Project Basis with its ledger state, reopen condition, and `"scritto dall'assistente"` badge; clicking **Undo**
    removes the untouched record; a new conversation's `jarvis_records_read` reflects the stored state; zero page
    errors, zero HTTP 5xx; evidence directory attached.

## Required tests

- `backend/tests/test_records_writes_465.py`: immediate submit + undo per action kind and surface, injected failure
  rollback after first write, stale `set_decision_state` and stale undo paths, every refusal of criterion 5, grants on
  Design and non-Design routes, `_turn_tools` precedence and 7-tool cap, `jarvis_records_read` bounds, migration digest
  update (`test_migration_discipline.py`), `test_hermes_runtime.py` updated.
- `frontend/tests/465-records-writes.mjs`: immediate card `"scritto dall'assistente"` + Undo wording for both surfaces;
  Project Basis decision ledger fields and assistant badge; Development assistant badge.
- `e2e/records_writes_walk.mjs`: the clean-profile browser walk of criterion 10.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, the walk evidence attached, rows 465 and 122 updated in
`docs/specs/STATUS.md`. Risk is **High** (SQLite migration and new immediate assistant write path): full diff review by
a second qualified session required before merge.
