# 465 — ASSISTANT-RECORDS-WRITES-1

Status: planned
Depends on: none

## Goal

From any Jarvis conversation in a workspace, the assistant can propose writing roadmap items, dated reminders and
project decisions, and can change the state of a stored decision. Each proposal is shown as a card with exactly what
will be written; nothing is written until the operator presses Apply, and Undo removes it while the record is
untouched. Decisions carry one of four states: in use, discarded with a reason, parked with a reopen condition, or
superseded by another decision. The assistant can also read the open roadmap items, upcoming reminders and stored
decisions with their states.

## Why

Directive L20261208075023-3247 §2.1 ("connect what exists" first): the Development module and the decision records
exist, but the assistant can only read decisions and cannot write either. The conversation rules of spec 464 (rule 1
"start from the stored project state", rule 11 recap with parked items and reopen conditions) need stored decisions to
start from. This slice is the write half of family F7 (directive L20261208181949-6c4c §3); open points, hypotheses and
the side panel are later slices.

## Removes or replaces

Nothing removed. Spec 122 (JARVIS-DEVELOPMENT-ACTIONS-1, trigger-deferred until "the operator asks Jarvis to act on
Roadmap") has its trigger met by directive 3247 §2.1; this slice replaces 122's roadmap part with a narrower contract
(create and state change only, no scheduling or reconciliation proposals). The 122 STATUS row is rewritten to point
here for that part.

## What you will see

- Nel pannello Jarvis, se scrivi per esempio "ricordami venerdì di ordinare i tubi" o "segna questa decisione", l'assistente mostra una scheda con esattamente cosa scriverà (titolo, data, stato e motivo) e i pulsanti Apply e Dismiss; prima di Apply non viene scritto niente.
- Dopo Apply il promemoria compare in Development → Roadmap → Calendar alla data giusta, la voce nuova nella Roadmap, e la decisione in Memory → Review con il suo stato: in uso, scartata con il motivo, in attesa con la condizione per riaprirla, oppure sostituita.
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
- `frontend/src/components/ai/WorkspaceActionCards.tsx` renders any outcome's `changes` with Apply, Dismiss and Undo;
  it is mounted through `frontend/src/components/ai/useJarvisSidecar.tsx`.
- `frontend/src/stages/ReviewStage.tsx` lists memory records with the filters `proposed`, `accepted`, `rejected`,
  `superseded`, `all`.

## Scope

In scope:
- A fifth action surface `records`, workspace-wide (not route-bound): every Hermes interaction in a workspace gets
  `jarvis.records_read` and `jarvis.records_act` grants alongside the calculation grant. Tools `jarvis_records_read`
  and `jarvis_records_act` join the `project_memory` disclosure area.
- `jarvis_records_read` returns, bounded: open roadmap items (not Done or Cancelled), reminders from today on (at most
  30 days ahead), and decisions with state, reason, reopen condition and superseding id. It returns a `base_revision`
  digest over what it returned.
- `jarvis_records_act`, up to 8 actions applied atomically, always confirm tier:
  - `add_roadmap_item`: title, item_type, optional priority, description, cannot_start_before, must_finish_before,
    done_when, and optional `user_words` + `said_on` (the operator's own request and its date, written into notes as
    the record of a chat request, directive 3247 §1.6);
  - `add_reminder`: title, date, optional local time, timezone, description, optional roadmap_item_id; written as a
    calendar allocation of type `reminder` (all-day when no time is given);
  - `record_decision`: title, decision_text, rationale, state (`working`, `discarded`, `parked`, `superseded`),
    reason (required for discarded and superseded), reopen_condition (required for parked), superseded_by (required
    for superseded: an existing decision id or the index of a `record_decision` in the same request);
  - `set_decision_state`: decision id, expected updated_at, new state with the same reason/condition rules.
- Decision states map onto stored status: working → `accepted`, discarded → `rejected`, superseded → `superseded`,
  parked → new value `parked`. Apply writes the decision with origin `ai_proposed`, its `source_ai_job_id` from the
  interaction, and `promoted_at` set, because the operator's Apply on the exact text is the promotion (AGENTS rule 7).
- Additive migration: nullable `state_reason`, `reopen_condition` and `superseded_by_decision_id` on `decisions`;
  `parked` added to `MemoryStatus` and to `_select_record_sql`.
- Undo: deletes created roadmap items and reminders at revision 1, deletes created decisions whose `updated_at` is
  unchanged, and restores the previous state fields of a changed decision when its `updated_at` is unchanged;
  otherwise Undo is refused with a plain reason.
- Frontend: card wording for the `records` surface; Review filter `parked` and the decision row showing reason,
  reopen condition and superseding decision; regenerated contracts.

Out of scope (binding non-goals):
- Editing or deleting existing roadmap items or reminders other than through Undo; scheduling, dependencies, links.
- Requirements, parameters, assumptions and the project-knowledge revision/reconcile path.
- Open points, hypotheses, per-point tables and the side panel (F7 later slices); notifications when a reminder is due.
- Any immediate (non-confirm) tier, and any write without an Apply click.

## Files likely touched

- `backend/app/modules/workspace_actions/models.py`, `service.py` (or a new `records_actions.py` beside
  `bluecad_actions.py`)
- `backend/app/modules/agents/hermes/broker_mcp.py`, `tool_disclosure.py`, `supervisor.py` (tool name → capability)
- `backend/app/modules/ai/thread_service.py`
- `backend/app/modules/memory/models.py`, `service.py`; `backend/app/core/schema.py`;
  `backend/tests/test_migration_discipline.py`
- `frontend/src/components/ai/workspaceActionPresentation.ts`, `frontend/src/stages/ReviewStage.tsx`,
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

1. A `records` request with one action of each of the four kinds is stored as `proposed`; no roadmap, calendar or
   decision row exists until `apply`, after which all exist and the outcome is `applied` with one change line each.
2. A failing action (for example `superseded_by` naming a missing decision) makes `apply` write nothing.
3. `record_decision` without `reason` for discarded/superseded or without `reopen_condition` for parked is refused at
   submit with a plain reason.
4. A parked decision reads back from `/memory/proposals` with status `parked`, its reopen condition and reason; the
   Review stage filter `parked` lists it.
5. Undo removes untouched created records and restores a changed decision's previous state; after an edit of the
   record Undo is refused and nothing changes.
6. Every Hermes interaction in a workspace, on any route, has `jarvis_records_read`/`jarvis_records_act` grants; a
   Design route still has its surface grants.
7. The migration is additive with a new `CURRENT_SCHEMA_MIGRATION_ID`; an existing data root opens and its decisions
   read unchanged.
8. An AI browser walk from a clean profile: a fake-provider conversation proposes a reminder and a parked decision,
   the card shows the exact text, Apply, then the reminder appears in Development → Roadmap → Calendar and the
   decision in Memory → Review under `parked`; evidence directory attached.

## Required tests

- Backend: submit/apply/dismiss/undo for each action kind, atomic failure, stale on changed `updated_at`, secret-like
  refusal, past-date refusal, grant installation on a non-Design route, migration discipline digest update.
- Frontend `.mjs`: card wording for `records`, Review `parked` filter and decision state fields.
- The browser walk of criterion 8 with a scripted fake provider.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, the walk evidence attached, rows 465 and 122 updated in
`docs/specs/STATUS.md`. Risk is high (migration and a new assistant write path): full diff review by a second session.
