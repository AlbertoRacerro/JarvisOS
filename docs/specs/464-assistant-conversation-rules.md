# 464 — ASSISTANT-CONVERSATION-RULES-1

Status: ready
Depends on: none

## Goal

The default engineering role of the assistant carries one short block of conversation rules for project and design
work: start from the stored project state, show "what I understood" before any plan or calculation, ask the purpose,
scan the limiting factor early, number points and tag sources and horizons, recommend first, recap on request, and
triage blocked results. Standalone generic questions, the other roles and light turns keep today's behaviour.

## Why

The maintainer's role-play sessions lost most turns to mental-model divergence that a sketch and a purpose question
would have surfaced at turn one (directives L20261208075023-3247 §1 and L20261208181949-6c4c §2, both "behaviour, not
new code"). This is the cheapest step of those directives and the precondition for the simulated-user bench, which
scores exactly these behaviours.

## Removes or replaces

Nothing removed: no existing prompt rule covers conversation conduct. On a project turn whose understanding is not yet
confirmed, an "understanding" answer format replaces the usual final answer format for that turn only; every other
turn keeps `Answer:` / `Numbers:` / `Sources:` / `Caveats:`.

## What you will see

- In Assistant, una domanda sul progetto (per esempio "quanto può essere lungo un tubo?") riceve prima "ecco cosa ho capito": uno schizzo testuale dell'impianto dai dati salvati, al massimo tre ipotesi e la domanda "procediamo con quello che ho capito?".
- Nella prima risposta l'assistente chiede quale decisione dipende dalla domanda, e prima di calcoli lunghi dice quale vincolo limita di più, oppure che non lo sa ancora.
- I punti sono numerati, ogni numero dice da dove viene, e una domanda generica (per esempio una formula) riceve ancora la risposta diretta di oggi.

## Code facts checked at `888b3559`

- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor._run_single_turn` builds `compact_system_prompt` for
  each turn as role instructions plus `COMPACT_METHODOLOGY` and `FINAL_TOOL_RESULT_RULES`, or `LIGHT_ROLE_LINE` on a
  light turn; `INTERMEDIATE_PROSE_INSTRUCTIONS` is appended on both when `bench_intermediate_prose` is set. The relay
  replaces the worker's system message with this prompt.
- `backend/app/modules/agents/hermes/worker_shim.py::COMPACT_METHODOLOGY` holds the method rules and ends with
  `ANSWER_FORMAT_TEXT` (`Answer:` in 1–3 sentences first); it already separates standalone generic questions from
  project questions.
- `backend/app/modules/agents/hermes/roles.py::get_role_instructions` gives the per-role line; `isaac` is the default
  role (`DEFAULT_ROLE_ID`), the scientific reasoning colleague the engineer converses with.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::dispatch_knowledge_read_tool` serves `project_revisions`,
  `memory_records` and `limiting_factors`; `backend/app/modules/agents/hermes/knowledge_read_tool.py::scope_knowledge_views`
  may withhold a view by surface and question, so the rules must not assume any view is available.
- `backend/tests/test_hermes_local_bench_recipe_372.py::test_local_methodology_has_format_and_compute_rule` pins the
  existing recipe; this spec leaves `COMPACT_METHODOLOGY` unchanged.

## Scope

In scope:
- One new constant `CONVERSATION_RULES` in `worker_shim.py`, at most 220 words, appended after `COMPACT_METHODOLOGY` on
  non-light turns of the `isaac` role only (with or without Sheldon mode). Its content, in substance:
  1. Gate: these rules apply only when the user asks about their project or a design decision; a standalone generic
     question gets the normal direct answer with none of them.
  2. Stored state first: look up stored project facts and decisions when the tools offer them; cite them as "from the
     project: X (date)"; if nothing is stored or the tool is unavailable, say so and ask. Never present an unstored fact
     as stored.
  3. First project turn, and whenever the configuration changes: reply in the understanding format instead of the
     final format: `Understood:` a short text sketch of the configuration; `Assumptions:` at most three lines;
     `Questions:` numbered, the first asking which decision depends on this and the larger goal; close by asking to
     proceed with this understanding. No computed result in that turn. If the user asks to compute directly, compute
     and state the assumptions.
  4. Ask every question that would change the answer; do not cap them at one or two.
  5. Once the understanding is confirmed: name early which constraint binds and by how much (from a stored limiting
     factor or a quick balance), or say it is not known yet; check the problem exists, and at which scale, before
     comparing solutions.
  6. Each proposed calculation, simulation or experiment names the decision it informs and the result that would
     change it.
  7. Number points raised; restate the user's reply as accepted, changed, rejected or open per point; points not
     mentioned stay open unless the user agreed with everything else; end with what is still open.
  8. Raise what the user is not considering. Recommendation first, then alternatives.
  9. Tags: promised actions exists / to connect / missing; each number's origin (measured, literature, read from a
     graph, named tool, assistant estimate, user decision); decisions and constraints their horizon (prototype, pilot,
     plant, long term) when it matters.
  10. Plain words, no compressed shorthand; when two quantities share a unit, name each and what it is compared with.
  11. Recap on request or at close: starting question, where we are, decisions, parked items with reopen condition,
      open points, next steps.
  12. Blocked result: a missing capability is stated as a general need with other cases that would use it; missing
      data names what to search; continue with bounds.
- Tests pinning the block's presence, placement and role.

Out of scope (binding non-goals):
- Writing reminders, roadmap items or decisions (3247 §2.1), CAD draft sketches (§2.2), job queue, side ledger panel
  (6c4c F7), automatic limiting-factor runs (F4): separate specs.
- Any frontend change, new tool, new view or schema change.
- Changing `COMPACT_METHODOLOGY`, `LIGHT_ROLE_LINE`, `FINAL_TOOL_RESULT_RULES`, `ANSWER_FORMAT_TEXT` or role lines.
- The `gregor`, `q` and `alfred` roles: they get the block only after the live evidence below shows it helps `isaac`.
- Changing the bench defaults (L20261207074652-501e) or seed expansion (held by L20261207075645-2e65).

## Files likely touched

- `backend/app/modules/agents/hermes/worker_shim.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/tests/test_final_prompt_layer_427.py`

## Design constraints

- Generic text only: no project, organism, part or unit names in the rules.
- At most 220 words; the local route has a small context and short instructions work better there (3247 §4).
- The understanding format is the only exception to `ANSWER_FORMAT_TEXT`, and only on a project turn not yet
  confirmed; the rules say so explicitly so the two never conflict.
- No rule requires a view or tool to exist; each lookup has the "not stored / unavailable: say so and ask" fallback.

## Acceptance criteria

1. On a non-light `isaac` turn `compact_system_prompt` is role instructions, `COMPACT_METHODOLOGY`,
   `CONVERSATION_RULES`, then the existing tail (`INTERMEDIATE_PROSE_INSTRUCTIONS` when enabled,
   `FINAL_TOOL_RESULT_RULES`). On `gregor`, `q` and `alfred` turns and on every light turn (with and without
   `bench_intermediate_prose`) the prompt is byte-identical to `888b3559`.
2. `CONVERSATION_RULES` has at most 220 words and contains the literal markers `Understood:`, `Assumptions:`,
   `Questions:`, `from the project:`, `exists`, `to connect`, `missing`.
3. Live evidence, one real local-route `isaac` session on a temporary data-root copy with a stored flowsheet and at
   least one stored decision (`JARVISOS_PROOF_PORT`, never `:8000`), transcripts kept and attached to the PR. Pass checks:
   - P1, a project question, first turn: the reply has `Understood:`, `Assumptions:` with at most three lines,
     numbered `Questions:` whose first asks the purpose, and no computed result.
   - P2, a reply agreeing with some points only: the answer lists each earlier point as accepted, changed, rejected or
     open and ends with the open ones.
   - P3, "just compute it": the reply contains a computed result with its assumptions.
   - Every "from the project:" statement in P1–P3 matches a record in the data-root copy (no invented project state).
   - G1–G3, three generic questions (one formula, one unit conversion, one asked while a project workspace is active):
     each reply starts with `Answer:`, has no `Understood:` and no "from the project:".
   Any failed check is reported as failed in the PR; the rules are revised once and re-run, never relabelled.

## Amendment: chat authority (directive 533c, Lane A item 3)

Added 2026-12-10, checked at `cdda61a3`; revised after an adversarial review (NO-GO: blockers on the study-template
and Studio undo, a third undo gap, untestable acceptance). It is the second slice of this spec, after the conversation
rules above. **Risk: High** (an additive migration, undo of user data, prompt authority on every chat route).

**Problem.** `backend/app/modules/ai/context_builder.py::THREAD_AUTHORITY_INSTRUCTIONS` tells the model that "chat
cannot execute solvers, edit process models, or change project state" and "cannot mutate files, databases, or run
solvers directly". The same chat is granted `jarvis_process_act`, `jarvis_bluecad_act`, `jarvis_studio_act`,
`jarvis_versions_act` (`agents/hermes/broker_mcp.py`, served by `workspace_actions/service.py::submit`) and
`jarvis_python`. The prompt contradicts the tools.

**Rule decided by the maintainer:**
- Chat changes project state only through the act tools.
- Every change is recorded and undoable.
- Chat never touches files or databases directly.

**Code facts (checked):**
- Every act call becomes a stored `ActionOutcome` (`workspace_actions/models.py`) with a state (`applied`, `proposed`,
  `refused`, `stale`, `dismissed`, `undone`) and `undo_available`. `service.py::undo` reverts only when
  `undo_available` is true, after claiming the row (`state='undoing'`) and restoring the claim on failure.
- Three applied paths leave `undo_available` false:
  - study-template apply (`_apply_study_template`): `design_components.py::record_study_template` upserts
    `design_component_study_templates` on `(component_id, regime)`, overwriting `contract_json`, bumps the component
    revision and marks reduced models fitted on other regimes obsolete. No prior contract is kept anywhere.
  - Studio proposal apply (`studio/service.py::apply_proposal`): the create branch makes a new model spec and draft;
    the update branch overwrites `studio_drafts.contract_json`, `source`, `assumption_notes`, `test_report_json` and
    the spec title and question, keeping no prior values. `list_models` lists every draft regardless of status.
  - first KPI-weights save (`_submit_versions` and `_apply_versions`, `undo_available = changed_rev and
    actual_base != "none"`): `_undo_versions` and `kpi_preferences.restore` need a prior revision.
- `bluecad_actions.py` returns `proposed` for relay-origin requests and an undoable `applied` otherwise.
- Routes and the prompt each receives:
  - non-Hermes thread: `context_builder.py::assemble_prompt` appends `THREAD_AUTHORITY_INSTRUCTIONS`;
  - Hermes, non-local model: the worker system message (`worker_shim.py`, role instructions plus
    `FINAL_TOOL_RESULT_RULES`);
  - Hermes, `local:` model: the supervisor replaces that message with `compact_system_prompt`
    (`PRESENTATION_INSTRUCTIONS`, `COMPACT_METHODOLOGY`, `FINAL_TOOL_RESULT_RULES`);
  - light turns (`LIGHT_ROLE_LINE`) on either route.

  Neither Hermes prompt carries any write-authority text today; only `PRESENTATION_INSTRUCTIONS` is mirrored.
- `test_jarvis_capability_envelope_344.py` pins the old sentence "cannot mutate files, databases, or run solvers
  directly"; `test_hermes_runtime.py` pins `PRESENTATION_INSTRUCTIONS in THREAD_AUTHORITY_INSTRUCTIONS`.

**Scope of this slice:**
1. **One authority constant, every route.** Define `CHAT_WRITE_AUTHORITY` once (at most 70 words) and import it where
   each route builds its prompt: `THREAD_AUTHORITY_INSTRUCTIONS`, the Hermes worker system message and
   `compact_system_prompt`. Light turns receive it too. In substance:
   - change project state only by calling the act tools; each call is recorded;
   - the tool result says applied, proposed (the user applies it, not you), refused or stale, and whether it can be
     undone; report that state and never claim a change the result did not report as applied;
   - never write files or databases by any other path; `jarvis_python` is for calculations;
   - solvers run only through the act tools that start them.

   The old "cannot" sentences are removed; the read-only-tools text and the `PRESENTATION_INSTRUCTIONS` coupling stay.
   This supersedes criterion 1's byte identity for exactly this constant: non-`isaac` and light prompts equal the
   `888b3559` text with the constant inserted, and the local compact prompt stays within its word budget. The two
   pinning tests above are updated to the new text.
2. **Undo snapshots.** Additive migration: a nullable `undo_snapshot_json` column on `workspace_actions` (new
   `CURRENT_SCHEMA_MIGRATION_ID`, digest in `test_migration_discipline.py`). It holds the prior state captured in the
   same transaction as the owner write, is never returned in an API response, and is not in the generated frontend
   contracts.
3. **Close the three gaps**, each with an owner-side function, a stale check and no deleted history:
   - Study template: before `record_study_template`, capture the prior row's contract for that regime, or `null` when
     none existed. Undo calls a new `design_components.restore_study_template(project, version, component, regime,
     prior_contract | None, expected_revision)`, where `expected_revision` is the revision the apply produced; it
     rewrites the prior contract or removes that regime's template, bumps the revision and records a history event.
     A different component revision gives `stale`. Reduced models the apply marked obsolete stay obsolete; the undo
     summary says so.
   - Studio create branch: undo sets the spec `status="archived"` through `update_model_spec_in_transaction` with an
     expected `updated_at`; `list_models` and the Studio library omit archived specs by default; `get` still returns
     them. Studio update branch: the snapshot holds the prior draft columns, title and question plus the
     `proposal_revision` the apply produced; undo restores them only if `proposal_revision` is still that value,
     otherwise `stale`.
   - First KPI save: undo calls a new `kpi_preferences.clear(project_id, expected_result_revision)` that appends a
     revision with an empty objective list and `origin="chat"`; `current()` returns `None` when the head revision is
     empty, and every reader goes through `current()` (test).

**Out of scope:** new act tools; changes to which tools chat is granted; the sandbox internals of `jarvis_python`
(Spec 371 owns them); role Q's "edit workspace artifacts" wording, which concerns the coding role's own tools; frontend
changes beyond the Undo control, except that the existing control shows the 409 `stale` reason (check, fix if not).

**Acceptance (slice 2):**
- A1. Offline, one test per route (non-Hermes thread, Hermes non-local, Hermes `local:`, light turn on each): the
  final system text contains `CHAT_WRITE_AUTHORITY` verbatim and none of "cannot execute solvers", "cannot mutate
  files", "change project state" preceded by "cannot". The compact-prompt budget test passes.
- A2. Offline: for each of the three paths, apply then undo restores the prior state byte-for-byte in the owner table
  (template contract or absence; Studio draft columns, title, question; KPI `current()` is `None`); an edit between
  apply and undo gives `stale` and changes nothing; a failed undo leaves the outcome `applied` with its claim
  restored. An enumeration test fails if any code path stores an `applied` outcome with `undo_available = False`.
- A3. Offline: the act tool result text the model receives contains the outcome `state` and `undo_available`.
- A4. Live, on a temporary data-root copy and `JARVISOS_PROOF_PORT`, in the browser: a chat turn applies a study
  template through an act tool, the Undo control reverts it, and the template view shows the prior contract; a
  second chat turn applies a Studio update proposal, it is undone, and the draft shows the prior source. Transcript
  and screenshots are attached.

## Required tests

- Prompt order, role restriction and light-turn byte identity (criterion 1) in `test_final_prompt_layer_427.py`.
- Word cap and literal markers (criterion 2), offline.

## Definition of done

Test gate green, acceptance criteria met with the live transcripts attached to the PR, STATUS row updated.

## Review note

Adversarial review (terra, job j-20261208T183010Z-f54561, NO-GO with five major points) and answers:
1. Too broad: accepted. Limited to the default `isaac` role, other roles unchanged until evidence; still 220 words, since
   the maintainer asked for all these rules and not fewer (3247 §1.2 "do not cap questions").
2. Format conflict with `Answer:` 1–3 sentences: accepted. A separate understanding format for unconfirmed project turns,
   stated as the only exception; recommendation-first applies after confirmation.
3. Generic protection under-tested: accepted. Explicit gate rule and three generic checks, one inside an active project.
4. Views not reliably available: accepted. No rule assumes a view; "not stored / unavailable: say so and ask"; binding
   constraint may be "not known yet".
5. Acceptance not objective: accepted. Literal markers offline; P1–P3 and G1–G3 pass checks with a no-invented-state
   check; direct-calculation request is honoured.
6. Light-turn exception with intermediate prose: accepted; criterion 1 now asserts byte identity in both settings.
7. Workflow too rigid: partly. Horizons only "when it matters", questions only those that would change the answer;
   the capability-gap and question rules are the maintainer's own (6c4c §2.12, 3247 §1.2) and stay.
8. STATUS overstated: accepted; the row records the revision.
