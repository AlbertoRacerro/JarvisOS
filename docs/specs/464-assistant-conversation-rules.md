# 464 — ASSISTANT-CONVERSATION-RULES-1

Status: in_review
Depends on: none

Per il maintainer: un assistente che nel lavoro di progetto prima dice cosa ha capito, chiede lo scopo e propone una raccomandazione.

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
   That revision allowance is spent; Amendment 2 supersedes it and allows exactly one further run (run 3).

## Amendment: chat authority (directive 533c, Lane A item 3)

Added 2026-12-10, checked at `cdda61a3`. Revised twice after adversarial reviews (round 1: template and Studio undo,
first KPI save, acceptance; round 2: KPI clear, routes, transaction, Studio columns). It is the second slice of this
spec. **Risk: High** (an additive migration, undo of user data, prompt authority on every chat route).

**Problem.** `backend/app/modules/ai/context_builder.py::THREAD_AUTHORITY_INSTRUCTIONS` tells the model that chat
"cannot execute solvers, edit process models, or change project state" and "cannot mutate files, databases, or run
solvers directly". The same chat is granted `jarvis_process_act`, `jarvis_bluecad_act`, `jarvis_studio_act`,
`jarvis_versions_act` (`agents/hermes/broker_mcp.py`; dispatched by `supervisor.py::_workspace_action_tool` into
`workspace_actions/service.py::submit`) and `jarvis_python`.

**Rule decided by the maintainer:**
- Chat changes project state only through the act tools.
- Every change is recorded and undoable.
- Chat never touches files or databases directly.

**Code facts (checked):**
- Every act call becomes a stored `ActionOutcome` (`workspace_actions/models.py`) with a state (`applied`, `proposed`,
  `refused`, `stale`, `dismissed`, `undone`) and `undo_available`. `service.py::undo` reverts only when
  `undo_available` is true, after claiming the row (`state='undoing'`) and restoring the claim on failure.
- Study-template and Studio actions are always `proposed` (tier `confirm`); the user applies them through
  `service.py::apply`, which claims the row (`applying`), calls the owner, then saves the outcome in a separate commit.
- Three applied paths that change owner state leave `undo_available` false:
  - study template (`_apply_study_template`): `design_components.py::record_study_template` upserts
    `design_component_study_templates` on `(component_id, regime)` and bumps the component revision, in its own
    connection. Reduced-model obsolescence is computed at read time from template digests, not stored.
  - Studio proposal (`studio/service.py::apply_proposal`, own connection): the create branch makes a model spec and a
    draft; the update branch overwrites `studio_drafts.contract_json`, `source`, `source_sha256`, `contract_sha256`,
    `assumption_notes`, `test_report_json` (nulled when the source changed), `updated_at`, and the spec title and
    question. `list_models` has no status filter.
  - first KPI-weights save (`_submit_versions`, `_apply_versions`: `undo_available = changed_rev and actual_base !=
    "none"`; `_undo_versions` rejects base `"none"`). `kpi_preferences.save`, `restore` and `history` read
    `design_kpi_preferences` rows directly.
  A no-op KPI save (same digest) is stored `applied` with `undo_available` false; that is correct.
- Prompt routes:
  - non-Hermes thread: `context_builder.py::assemble_prompt` appends `THREAD_AUTHORITY_INSTRUCTIONS`.
  - Hermes, every role, non-light turn: the instructions end with `FINAL_TOOL_RESULT_RULES` on all three builds
    (`worker_shim.py::_build_agent`, the per-turn override in `run_turn`, and the supervisor's per-turn
    `compact_system_prompt` for `local:` routes). No Hermes prompt carries write-authority text today.
  - light turns (`LIGHT_ROLE_LINE`) on a local route get no tools and no `FINAL_TOOL_RESULT_RULES`.
- Tests pinning current text: `test_jarvis_capability_envelope_344.py` ("cannot mutate files, databases, or run
  solvers directly"), `test_hermes_runtime.py` (`PRESENTATION_INSTRUCTIONS in THREAD_AUTHORITY_INSTRUCTIONS`),
  `test_intermediate_prose_421.py` (rebuilds the compact prompt).

**Scope of this slice:**
1. **One authority constant.** Define `CHAT_WRITE_AUTHORITY` once (at most 70 words) in `worker_shim.py` and use it
   (a) inside `THREAD_AUTHORITY_INSTRUCTIONS` and (b) immediately before `FINAL_TOOL_RESULT_RULES` at each of the three
   sites that append it (`worker_shim.py::_build_agent`, the `run_turn` override, the supervisor's non-light
   `compact_system_prompt`), so every non-light Hermes prompt carries it. `FINAL_TOOL_RESULT_RULES` itself is unchanged
   and its 60-word cap (`test_final_prompt_layer_427.py`, `test_generic_isolation_l4_handoff_439.py`) stays. In
   substance:
   - change project state only by calling an act tool; if you have none, you cannot change it; each call is recorded;
   - the result says applied, proposed (the user applies it, not you), refused or stale, and whether it can be
     undone; report that state and never claim a change the result did not report as applied;
   - never write files or databases by any other path; `jarvis_python` is for calculations;
   - solvers run only through the act tools that start them.

   In `THREAD_AUTHORITY_INSTRUCTIONS` remove "Chat cannot execute solvers, edit process models, or change project
   state.", "Write and execution authority stays human-governed: chat cannot mutate files, databases, or run solvers
   directly." and "The user performs those actions through the relevant JarvisOS engineering UI and explicitly
   reviews/promotes proposals."; change "Never claim to have run or changed anything;" to "Never claim to have run or
   changed anything a tool result did not report;". Keep the read-only-tools text and the `PRESENTATION_INSTRUCTIONS`
   coupling.

   Light turns are exempt: they have no tools, so the rule has nothing to govern, and criterion 1's light-turn byte
   identity stands. For non-light prompts this supersedes criterion 1's byte identity for exactly this constant. The
   local compact prompt stays within its word budget. The three pinning tests above are updated.
2. **Undo snapshots.** Additive migration: a nullable `undo_snapshot_json` column on `workspace_actions` (new
   `CURRENT_SCHEMA_MIGRATION_ID`, digest in `test_migration_discipline.py`); `_store` and `_save_outcome` write it. It
   is never returned in an API response or in the generated frontend contracts.
3. **One transaction per apply.** `record_study_template` and `apply_proposal` gain an optional `connection`
   parameter (the pattern of `kpi_preferences.save`). `apply` then reads the prior state, calls the owner, and saves
   the outcome with its snapshot in one transaction after the claim; a failure rolls all three back and restores the
   claim.
4. **Close the three gaps**, each with a stale check and no deleted history:
   - Study template: snapshot = prior contract for that regime, or `null`, plus the revision the apply produced. Undo
     calls a new `design_components.restore_study_template(project, version, component, regime, prior_contract |
     None, expected_revision)`: it rewrites the prior contract or removes that regime's row, bumps the revision and
     records a history event. Another revision gives `stale`. Because obsolescence is read-time, reduced models
     current before the apply are current again after the undo (test).
   - Studio update branch: snapshot = the prior draft columns listed above plus the spec title, question and
     `updated_at`, and the `proposal_revision` the apply produced. Undo restores them only while `proposal_revision`
     is unchanged and the model is still `draft`, else `stale`.
   - Studio create branch: undo sets the spec `status="archived"` through `update_model_spec_in_transaction`, only while
     `proposal_revision` is unchanged and the model is still `draft`, else `stale`. "Archived" means "not offered for
     new use; history and links kept":
     - lists that offer specs for new use omit archived ones by default: `studio/service.py::list_models`,
       `modeling/service.py::list_model_specs` and its route, `modeling/model_dossier_search.py`, the `model_spec`
       listing in `flowsheet/service.py`; `demonstrator.py`'s name dedupe passes `include_archived=True`;
     - `engineering/guided_flow.py`'s "a model spec exists" check ignores archived specs;
     - `runner/service.py` refuses a new run of an archived spec;
     - lookups by id keep resolving them: `get`, `model_dossier.py`, the `model_spec` id maps in
       `project_knowledge/service.py` and `development/links.py`, and the flowsheet link lookup.
   - First KPI save: undo calls a new `kpi_preferences.clear(project_id, expected_result_revision)` that appends a
     revision with an empty objective list. An empty head means "no preferences": `current()` returns `None`; `save`
     and `restore` treat an empty head as base `"none"`; `history` labels it "cleared"; `restore` refuses a cleared revision as its target. `_undo_versions` and the
     `undo_available` expressions drop the base-`"none"` exclusion.
   An undo that came back `stale` is final; a new change is a new request.
5. **Undo control.** `WorkspaceActionCards.tsx` shows the reason of a 409 from undo (`stale`, `undo_conflict`) next
   to the card instead of failing silently.

**Out of scope:** new act tools; which tools chat is granted; `jarvis_python` sandbox internals (Spec 371); role Q's
"edit workspace artifacts" wording (the coding role's own tools).

**Acceptance (slice 2):**
- A1. Offline, one test per route (non-Hermes thread; Hermes `_build_agent`, `run_turn` and `local:` compact prompt,
  non-light): the system text contains `CHAT_WRITE_AUTHORITY` verbatim and none of "cannot execute solvers", "cannot
  mutate files", "change project state." preceded by "cannot", "performs those actions through". The light prompt is
  byte-identical to `888b3559`. The compact-prompt budget test passes.
- A2. Offline, per path (template with and without a prior contract, Studio create, Studio update, first KPI save):
  apply then undo restores the owner rows byte-for-byte (template contract or absence; Studio draft columns, title,
  question, `proposal_revision`; KPI `current()` is `None`); an edit between apply and undo gives `stale` and changes
  nothing; a failure inside apply leaves no owner change and no snapshot; a KPI save after the clear succeeds. An
  enumeration test fails if any path stores an `applied` outcome that changed owner state with `undo_available` false.
- A3. Offline: the tool result returned by `supervisor.py::_workspace_action_tool` contains the outcome `state` and
  `undo_available`.
- A4. Live browser walk on a temporary data-root copy and `JARVISOS_PROOF_PORT`: chat proposes a study template, the
  user clicks Apply, then Undo, and the template view shows the prior contract; chat proposes a Studio update, Apply,
  Undo, and the draft shows the prior source; an Undo after a manual edit shows the stale reason on the card.
  Transcript and screenshots attached.

## Amendment 2: one format source (after criterion 3, runs 1–2)

Criterion 3 failed twice on PR #565 (runs at `85f4030a` and `0a3f2d81`): P1 opened with `Answer:` both times; P2 passed
on run 2; P3 hit the 60-minute turn deadline; G1–G3 were not reached. The rules text was already revised once, so a
further text-only revision is not allowed.

Base: this amendment applies to the slice-1 branch of #565 (`impl/464-conversation-rules`), where
`worker_shim.py::CONVERSATION_RULES` exists and `supervisor.py` appends it when
`self.session.profile_id in (None, "default", DEFAULT_ROLE_ID)` and the turn is not light ("default-role turn" below).
Master at `a42aee64` has neither. Sources of "`Answer:` first", checked on master `a42aee64` and on that branch:

- `worker_shim.py::COMPACT_METHODOLOGY` ends with `Finish with {ANSWER_FORMAT_TEXT}` on every non-light turn.
- Mid-turn messages embed `ANSWER_FORMAT_TEXT`: `worker_shim.py::STEP_CAP_MESSAGE` (sent by `supervisor.py`),
  `STALL_NOTICE_MESSAGE` and `EMPTY_TOOL_STALL_NOTICE_MESSAGE` (sent by the worker relay loop), and
  `supervisor.py::CONTINUATION_REQUEST`.
- `supervisor.py::missing_final_answer` treats any reply without an `Answer:` line as unfinished. On local routes with
  tools offered, a correct `Understood:` reply is sent back up to `MAX_CONTINUATIONS` times with "Your previous reply
  had no tool call and no `Answer:`" plus `CONTINUATION_REQUEST`. The step measurement in `supervisor.py` also
  classifies only `Answer:` replies as final.
- `CONVERSATION_RULES` counters all of these with one "Format override" sentence; the local model follows the
  repeated instruction and the continuation loop.

Change, on default-role turns only; other roles and light turns stay byte-identical:

1. **Format named once.** Split `COMPACT_METHODOLOGY` into one shared constant (every sentence but the last) and the
   final format sentence. Other roles keep the exact current text. Default-role turns get the shared part followed by
   "Finish with a final answer without tool calls, in the format the conversation rules set for project questions;
   otherwise {ANSWER_FORMAT_TEXT}." This sentence lives in the methodology, not in `CONVERSATION_RULES`; criterion 2's
   word cap applies to `CONVERSATION_RULES` only.
2. **Finished-reply check accepts the rules format.** The supervisor computes `self.turn_format_by_rules` once,
   next to the `CONVERSATION_RULES` condition, and resets it in `_cleanup_after_turn` with `turn_light`. `run_governed_inference`,
   `missing_final_answer` and `_record_step_measurement` gain a keyword `format_by_rules: bool = False`, passed from
   that attribute at the supervisor's call site; existing callers keep the default. When it is true, a reply counts as
   final if, after the existing `{"answer": ...}` unwrapping and `strip_empty_template`, its first non-empty line
   matches `^[\s*#>_-]*understood[\s*_]*:` and a later line matches `^[\s*#>_-]*questions[\s*_]*:` (case-insensitive,
   the `_ANSWER_LINE` style) followed by at least one line starting with a number and `.` or `)`; a bare
   `Understood:` followed by an announcement is still unfinished. The continuation text and `CONTINUATION_REQUEST` on
   these turns say "no tool call and no final answer" and "give the final answer in the format your instructions set".
   With the flag false, the check and texts are unchanged. P1 is graded on the transcript, never on the guard's
   acceptance.
3. **Mid-turn notices follow the same source.** On default-role turns the step-cap, stall and empty-stall notices
   say "give your final answer in the format your instructions set" instead of embedding `ANSWER_FORMAT_TEXT`. The
   supervisor knows the role and `turn_light` where it builds the step-cap and continuation messages. The worker does
   not know either: add one boolean, `format_by_rules`, to the existing turn frame in `supervisor.py`, set only on
   default-role non-light turns. The worker defaults it to false in its constructor; the turn handler sets it from
   the frame (`frame.get`) before starting the turn and resets it on every turn, so a stale true cannot leak. The
   relay loop selects the notice variant from it, never from `profile_id`.
4. **Remove the override sentence** from `CONVERSATION_RULES` ("Format override: …") and replace it with "On the
   first project question and whenever the configuration changes, start with `Understood:`." Criterion 2 stays and
   is re-measured by its test.
5. **P3 timeout is diagnosed, not graded away.** Run 2's P3 ended with `capture_failed` and
   `assistant_snapshot_persistence_failed:RuntimeError` after a `ReadTimeout` and a `jarvis_python` literal-scan
   `SyntaxError`. Before run 3, reproduce it on a data-root copy and name its cause. A defect outside the prompt
   (snapshot persistence, the literal scan) is fixed in its own PR before run 3; if it cannot be fixed, run 3 still
   runs and P3 is reported as failed with the cause, never as blocked or skipped. A timeout never counts as a P3 pass.
6. **Run 3.** One more live run of criterion 3 at the new head, all checks including G1–G3; the head SHA and all
   transcripts, including those of failed checks, are attached. A failure is reported as failed, the PR stays draft,
   and neither a rerun nor any further change happens without another spec amendment.

Tests added:
- Golden strings taken from the #565 branch base for the system prompt and for the step-cap, stall, empty-stall and
  continuation messages on `gregor`, `q`, `alfred` and light turns, and on `isaac` with Sheldon mode on and off;
  existing tests that assert equality with the shared constants (`test_no_fixed_tool_caps_433.py`,
  `test_no_progress_empty_tool_451.py`, `test_hermes_local_turn_fixes_374.py`) are updated to the split, not
  loosened.
- On a default-role turn the system prompt contains the full `ANSWER_FORMAT_TEXT` string exactly once, inside the
  generic-question clause (so neither `CHAT_WRITE_AUTHORITY` nor `FINAL_TOOL_RESULT_RULES` carries it), and no
  "Format override"; the criterion-2 test records the measured `CONVERSATION_RULES` word count.
- `format_by_rules` is in the turn frame only on default-role non-light turns, and the worker relay loop's stall and
  empty-stall notices on such turns do not contain `ANSWER_FORMAT_TEXT`.
- `format_by_rules` is false or absent in the turn frame and in the supervisor attribute for `gregor`, `q`, `alfred`
  and every light turn (parametrised); on those turns the step-cap message the supervisor appends and the
  continuation prompt built by `run_governed_inference` equal the current strings, exercised through the call, not
  only as constants.
- Worker reset: two consecutive turns on one worker, the first frame with `format_by_rules` true, the second
  without the key; the second turn's stall notice is the current text.
- `missing_final_answer` with the flag on: an `Understood:` reply with a numbered `Questions:` list is final, plain,
  markdown-bold (`**Questions:**`) and JSON-wrapped; `Understood:` followed only by an announcement, or with
  `Questions:` but no numbered item, is not. With the flag off, an `Understood:` reply is still unfinished.
- The goldens include `CONTINUATION_REQUEST` and the full continuation prompt string, for the flag off and on.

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

Amendment 2 adversarial reviews (sonnet, jobs j-20261214T060512Z-e65dd1, j-20261214T060726Z-7aafdf,
j-20261214T061140Z-ad0434), NO-GO each round, all findings accepted: base branch named, finished-reply check and
continuation seam added, worker frame flag with per-turn reset, final-reply pattern pinned, call-level identity tests,
revision allowance superseded.
