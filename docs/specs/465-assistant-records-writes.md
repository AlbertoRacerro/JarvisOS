# 465 — ASSISTANT-RECORDS-WRITES-1

Status: planned
Depends on: none

## Maintainer direction (2026-12-09)

The maintainer accepted this spec with one change: there is no confirmation card. The assistant writes the
roadmap item, reminder or decision directly, then shows exactly what it wrote, with Undo. The revision must replace the
confirm tier, the Apply-before-write criteria and the non-goal "any immediate (non-confirm) tier" with an immediate,
undoable write, and must state how a directly written decision stays a proposal in the project-knowledge approval
sense (AGENTS.md rule 7) while its ledger state is visible at once. Back to `planned` until that revision is reviewed.

## Goal

From any Jarvis conversation in a workspace, the assistant can propose roadmap items, dated reminders and project
decisions, and a change of state of a stored decision. Each proposal is a card listing every field that will be
written; nothing is written until the operator presses Apply on that card, and Undo removes it while the record is
untouched. A decision carries a ledger state separate from its approval: in use, discarded with a reason, parked
with a reopen condition, or superseded by another decision. The assistant can read back open roadmap items, upcoming
reminders and decisions with their ledger state, with explicit bounds.

## Why

Directive L20261208075023-3247 §2.1 ("connect what exists" first): the Development module and the Project Knowledge
decision owner exist, but the assistant can only read decisions and cannot write either. Spec 464 rules 1 and 11
(start from stored state; recap with parked items and reopen conditions) need these records. This is the write half
of family F7 (directive L20261208181949-6c4c §3); open points, hypotheses and the side panel are later slices.

## Removes or replaces

Nothing removed. Spec 122 (JARVIS-DEVELOPMENT-ACTIONS-1, trigger-deferred until "the operator asks Jarvis to act on
Roadmap") has its trigger met by directive 3247 §2.1; this slice replaces 122's create part with a narrower contract
(create and Undo only; no scheduling, dependency or reconciliation proposals). The 122 STATUS row is rewritten to
point here for that part.

## Ownership decisions (answer to adversarial review call 1)

- **Decisions are owned by Project Knowledge**, the authoritative project-basis owner
  (`project_knowledge/apply.py` → `modeling/project_knowledge_owner.py`). Submit of a decision card creates an
  unapproved Project Knowledge draft with the decision operations (a draft is itself a proposal and changes no
  basis record) and stores its draft id, revision token and impact-preview digest in the outcome. Apply calls an
  in-transaction variant of `approve_draft` (same module, extracted so the public function keeps its behaviour)
  on the same connection that saves the applied outcome, with the action id as approval key; a changed draft token
  or preview digest makes the outcome `stale` and writes nothing, and any failure rolls back both the approval and
  the outcome. Dismiss leaves the draft unapproved and records it as dismissed in the outcome. The Memory proposal
  path (`memory/service.py`) is not used: its statuses mean "AI proposal accepted or rejected", not the ledger state
  of a decision.
- **Ledger state is a separate field, not `status`.** Four nullable columns on `decisions`: `ledger_state`
  (`working`, `discarded`, `parked`, `superseded`), `ledger_reason`, `reopen_condition`,
  `superseded_by_decision_id`. `status` and `basis_lifecycle_state` keep their meaning for both owners; decisions
  written by this path get `status = 'accepted'` so Memory Review does not list them as pending proposals. A
  notes-only representation was rejected because reason and reopen condition must be read back and filtered, and the
  recap (464 rule 11) lists parked items by condition. A generic ledger table for all F7 entries was rejected for this
  slice: decisions already have an owner with impact preview and approval; open points and hypotheses get their own
  owner when their slice is specified.
- **Roadmap items and reminders are owned by Development.** A small `development` action path in
  `workspace_actions` calls new in-transaction variants of `create_roadmap_item`, `create_calendar_allocation` and the
  two deletes (same module, sharing one connection, events in the same transaction), and saves the outcome in that
  transaction, as `_apply_versions` does.
- **One owner per request.** A request is either `development` or `decisions`; mixed requests are refused at submit.
  Atomicity is therefore inside one owner's transaction.

## What you will see

- Nel pannello Jarvis, se scrivi per esempio "ricordami venerdì di ordinare i tubi" o "segna questa decisione", l'assistente mostra una scheda con esattamente cosa scriverà (titolo, data, stato e motivo) e i pulsanti Apply e Dismiss; prima di Apply non viene scritto niente.
- Dopo Apply il promemoria compare in Development → Roadmap → Calendar alla data giusta, la voce nuova nella Roadmap, e la decisione in Memory → Project Basis con il suo stato: in uso, scartata con il motivo, in attesa con la condizione per riaprirla, oppure sostituita.
- Undo sulla scheda toglie quello che è stato scritto se nel frattempo non l'hai modificato, e in una nuova conversazione l'assistente cita le decisioni e i promemoria salvati invece di richiederli.

## Code facts checked at `fd8bf4c3`

- `backend/app/modules/workspace_actions/models.py::ActionRequest` is the one typed request for assistant writes; its
  `surface` is `process`, `bluecad`, `studio` or `versions`, and `actions_match_surface` enforces one action family per
  surface. `ActionOutcome` carries `state` (`proposed`, `applied`, `undone`, …), `tier`, `changes` and
  `undo_available`.
- `backend/app/modules/workspace_actions/service.py::submit` dispatches per surface; `_submit_versions`,
  `_apply_versions` and `_undo_versions` are the smallest complete example of a surface with its own owner write,
  sensitivity redaction (`_versions_has_sensitive_content`) and undo.
- `backend/app/modules/ai/thread_service.py::_install_surface_grants` issues the `jarvis.<surface>_read`/`_act` grants
  only when the owner-derived brief has one of the four surfaces, which are route-bound (Design routes only); every
  Hermes interaction already gets a calculation grant regardless of route.
- `backend/app/modules/agents/hermes/broker_mcp.py::_VERSIONS_ACT_TOOL` is the pattern for a narrow act tool schema;
  `backend/app/modules/agents/hermes/tool_disclosure.py::TOOL_AREAS` groups tools for progressive disclosure.
- `backend/app/modules/development/service.py::create_roadmap_item`, `create_calendar_allocation`,
  `delete_roadmap_item` and `delete_calendar_allocation` are the owner writes; deletes take `expected_revision`.
  `backend/app/modules/development/models.py::CalendarEventType` already includes `reminder`.
- `backend/app/modules/memory/service.py::_create_proposal_in_transaction` creates a decision with status `proposed`,
  origin `ai_proposed` and a required `source_ai_job_id`; `_select_record_sql` maps any status outside `proposed`,
  `accepted`, `rejected`, `superseded` to `proposed`. `backend/app/modules/memory/models.py::MemoryStatus` is that
  same four-value set.
- `backend/app/core/schema.py` table `decisions` has `status` without a CHECK constraint and no column for a state
  reason, a reopen condition or the superseding decision.
- `backend/app/modules/project_knowledge/models.py::ProjectKnowledgeOperation` allows decision `create` with `status`
  and decision `update` without it; `backend/app/modules/project_knowledge/service.py::approve_draft` approves a draft
  in one `BEGIN IMMEDIATE` transaction, refusing a changed draft token (`draft_stale`) or preview digest
  (`preview_stale`), and is idempotent by approval key.
- `backend/app/modules/modeling/project_knowledge_owner.py::create_decision_in_transaction` writes `decisions` with
  `status` (free text, `backend/app/modules/modeling/models.py::DecisionCreate` default `draft`) and
  `basis_lifecycle_state` (`active`/`retired`).
- `backend/app/modules/development/service.py::create_roadmap_item` and `create_calendar_allocation` each open and
  commit their own connection.
- `frontend/src/components/fusion/FinalOperatorReadSurface.tsx` renders Memory → Project Basis (`App.tsx` route
  `memory-project-basis`); its Decisions rows show title and `status` only.
- `frontend/src/components/ai/WorkspaceActionCards.tsx` renders any outcome's `changes` with Apply, Dismiss and Undo;
  it is mounted through `frontend/src/components/ai/useJarvisSidecar.tsx`.
- `frontend/src/stages/ReviewStage.tsx` lists memory records with the filters `proposed`, `accepted`, `rejected`,
  `superseded`, `all`.

## Scope

In scope:
- Two workspace-wide (not route-bound) surfaces in `ActionRequest`: `development` and `decisions`. Every Hermes
  interaction in a workspace gets `jarvis.records_read` and `jarvis.records_act` grants alongside the calculation
  grant; a Design route keeps its own surface grants as well. Tools `jarvis_records_read` and `jarvis_records_act`
  join the `project_memory` disclosure area.
- `jarvis_records_read` returns three lists, each with `total` and `truncated`: roadmap items not Done or Cancelled
  (ordered by must_finish_before then created_at, at most 50); reminders from now to 30 days ahead (ordered by start,
  at most 50); decisions with ledger state, reason, reopen condition and superseding id (ordered by updated_at
  descending, at most 100). The tool text says a missing item may lie beyond the bound when `truncated` is true.
- `jarvis_records_act`, up to 8 actions of one owner, always confirm tier:
  - `add_roadmap_item`: title, item_type, optional priority, description, cannot_start_before, must_finish_before,
    done_when, and optional `user_words` + `said_on` (the operator's own request and its date, written into notes as
    the record of a chat request, directive 3247 §1.6);
  - `add_reminder`: title, date, optional local time, IANA timezone, description, optional roadmap_item_id (existing,
    or the index of an `add_roadmap_item` in the same request). Without a time it is all-day (local midnight to next
    local midnight); with a time it lasts 15 minutes. A non-existent or ambiguous local time (clock change) and a
    reminder in the past are refused;
  - `record_decision`: title, decision_text, rationale, ledger state, ledger_reason (required for discarded and
    superseded), reopen_condition (required for parked), superseded_by (required for superseded: an existing decision
    id, or the index of a `record_decision` in the same request);
  - `set_decision_state`: decision id, expected updated_at, new ledger state with the same rules.
- The card lists every field that will be persisted, untruncated, with resolved references, the resolved local
  start/end of reminders, and before/after ledger state for `set_decision_state`; Apply is bound to the stored
  request digest and records the interaction's `ai_jobs` id as source.
- Additive migration for the four `decisions` columns; Project Knowledge decision create/update fields gain them.
- Undo: deletes the roadmap items and reminders created by the action (reminders first) when each is still at
  revision 1 and nothing else references the roadmap item; for decisions, creates and approves a reverting Project
  Knowledge draft (retire created decisions, restore previous ledger fields) when their `updated_at` is unchanged.
  Otherwise Undo is refused with a plain reason and nothing changes.
- Frontend: card wording for both surfaces; the Project Basis Decisions rows show ledger state, reason, reopen
  condition and superseding decision; regenerated contracts.

Out of scope (binding non-goals):
- Editing roadmap items or reminders other than through Undo; scheduling, dependencies, links.
- Requirements, parameters, assumptions; changes to the Memory proposal lifecycle.
- Open points, hypotheses, per-point tables and the side panel (F7 later slices); notifications when a reminder is due.
- Any immediate (non-confirm) tier, and any write without an Apply click.

## Files likely touched

- `backend/app/modules/workspace_actions/models.py`, `service.py` (or a new `records_actions.py` beside
  `bluecad_actions.py`)
- `backend/app/modules/agents/hermes/broker_mcp.py`, `tool_disclosure.py`, `supervisor.py` (tool name → capability)
- `backend/app/modules/ai/thread_service.py`
- `backend/app/modules/development/service.py` and `backend/app/modules/project_knowledge/service.py` (in-transaction variants), `backend/app/modules/project_knowledge/models.py`,
  `backend/app/modules/modeling/project_knowledge_owner.py`, `modeling/models.py`; `backend/app/core/schema.py`;
  `backend/tests/test_migration_discipline.py`
- `frontend/src/components/ai/workspaceActionPresentation.ts`, `frontend/src/components/fusion/FinalOperatorReadSurface.tsx`,
  `frontend/src/api/generated`, `frontend/tests/`
- `docs/specs/STATUS.md` (rows 465 and 122)

## Design constraints

- Writes go only through the owners' existing functions (or thin in-transaction variants of them in the same module);
  no direct SQL to `roadmap_items` or `calendar_allocations` from `workspace_actions`.
- Apply re-validates against current state: a referenced decision or roadmap item must still exist and a
  `set_decision_state` must still match its `expected_updated_at`; otherwise the outcome is `stale` and nothing is
  written.
- Secret-like text in any field refuses the request with the same redaction rule as the versions surface; no field
  value is logged in events.
- Dates are validated: a reminder in the past is refused; `said_on` is not in the future.
- The tool prompt text tells the model that `proposed` means not written (same wording as the existing surfaces).
- Existing surface grants and behaviour are unchanged; a turn on a Design route gets both its surface tools and the
  records tools.

## Acceptance criteria

1. A `development` request with an `add_roadmap_item` and an `add_reminder` referencing it is stored as `proposed`;
   neither row exists until Apply, after which both exist and the outcome lists every persisted field.
2. A `decisions` request with two `record_decision` (one superseding the other) and one `set_decision_state` on a
   pre-existing decision writes nothing before Apply; after Apply a new Project Knowledge working revision holds all
   three changes, and the two new decisions have `status = 'accepted'`.
3. A failure injected after the first owner write of an Apply (both surfaces; for decisions, after the approval and
   before the outcome save) leaves no row, event, working revision or applied outcome.
4. A `set_decision_state` whose decision changed after the card was made, or a decision Apply whose draft token or
   preview digest changed, ends `stale` with nothing written.
5. Missing reason or reopen condition, a mixed-owner request, a past reminder, an ambiguous or non-existent local time
   and secret-like text are each refused at submit with a plain reason.
6. Undo removes untouched created records and restores a changed decision's ledger fields; after an edit of the
   record, or with another reference to the roadmap item, Undo is refused and nothing changes.
7. Every Hermes interaction in a workspace on a non-Design route has the records grants; a Design route has its
   surface grants and the records grants.
8. `jarvis_records_read` honours the bounds and order above and reports `total` and `truncated`.
9. The migration is additive with a new `CURRENT_SCHEMA_MIGRATION_ID`; an existing data root opens and its decisions
   read unchanged, with null ledger fields.
10. An AI browser walk from a clean profile with a scripted fake provider: the card shows the exact fields of a
    reminder and of a parked decision; after Apply the reminder appears in Development → Roadmap → Calendar and the
    decision in Memory → Project Basis with its ledger state and reopen condition; a new conversation's
    `jarvis_records_read` returns both; evidence directory attached.

## Required tests

- Backend: submit/apply/dismiss/undo per action kind and surface, injected failure after the first write, stale
  paths, every refusal of criterion 5, grants on Design and non-Design routes, read bounds, migration digest update.
- Frontend `.mjs`: card wording for both surfaces; Project Basis decision ledger fields.
- The browser walk of criterion 10.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, the walk evidence attached, rows 465 and 122 updated in
`docs/specs/STATUS.md`. Risk is high (migration and a new assistant write path): full diff review by a second session.
