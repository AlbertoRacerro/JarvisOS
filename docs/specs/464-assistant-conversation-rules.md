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

Added 2026-12-10, checked at `3966ff92`. It is the second slice of this spec, after the conversation rules above.

**Problem.** `backend/app/modules/ai/context_builder.py::THREAD_AUTHORITY_INSTRUCTIONS` tells the model that "chat
cannot execute solvers, edit process models, or change project state" and "cannot mutate files, databases, or run
solvers directly". The same chat is granted `jarvis_process_act`, `jarvis_bluecad_act`, `jarvis_studio_act`,
`jarvis_versions_act` (`agents/hermes/broker_mcp.py`, served by `workspace_actions/service.py::submit`) and
`jarvis_python`. So the prompt contradicts the tools.

**Rule decided by the maintainer:**
- Chat changes project state only through the act tools.
- Every change is recorded and undoable.
- Chat never touches files or databases directly.

**Code facts (checked):**
- Every act tool call becomes a stored `ActionOutcome` (`workspace_actions/models.py`) with a state (`applied`,
  `proposed`, `refused`, `stale`, `dismissed`, `undone`) and `undo_available`.
- `workspace_actions/service.py::undo` reverts an applied outcome only when `undo_available` is true.
- Two applied paths set `undo_available = False`:
  - the study-template apply (`_apply_study_template`, summary "no undo for study templates");
  - the Studio proposal apply (`studio.apply_proposal` in `service.py`).
- `bluecad_actions.py` returns a `proposed` outcome for relay-origin requests (tier `confirm`) and an undoable
  `applied` one otherwise.
- `jarvis_python` is described as a calculation tool.

**Not checked:** whether the Hermes route carries `THREAD_AUTHORITY_INSTRUCTIONS` at all. The supervisor replaces the
worker's system message with `compact_system_prompt`, and the only `worker_shim.py` mirror of that text is
`PRESENTATION_INSTRUCTIONS` (the formula sentence). The implementer traces both chat routes first and states the result
in the PR.

**Scope of this slice:**
1. Rewrite the write-authority sentences of `THREAD_AUTHORITY_INSTRUCTIONS` and keep the read-only-tools part. In
   substance, the new text says:
   - you may change project state only by calling the act tools;
   - each call is recorded, and its result says whether it was applied, proposed for the user to apply, refused or
     stale, and whether it can be undone;
   - report exactly that state, and never claim a change the tool did not report as applied;
   - never write files or databases by any other path, including `jarvis_python`, which is for calculations;
   - solvers run only through the act tools that start them.

   If the Hermes route does not receive this text, the same sentences go into the prompt that route does receive, as one
   shared constant, so the two routes cannot drift.
2. Close the two undo gaps so that every applied change is undoable:
   - A study-template apply records the component revision it replaced. Undo restores that revision through the Design
     component's existing expected-revision write, and refuses as `stale` when the component has changed since.
   - A Studio proposal apply is undone by the Studio owner's existing retire or archive path for the created model spec.
     If no such path exists, the implementer adds the smallest owner-side retire that hides the spec from new use and
     keeps its history.

   Neither undo deletes history.

**Out of scope:** new act tools; changes to which tools chat is granted; frontend changes beyond the existing Undo
control, which already shows when `undo_available` is true.

**Acceptance (slice 2):**
- A1. Offline: the authority text names the act tools as the only write path and contains no sentence saying chat
  cannot change project state. On every chat route the model receives it (test per route).
- A2. Offline: after applying a study template, undo restores the earlier component revision; it refuses as `stale`
  after a later edit. After applying a Studio proposal, undo retires the created spec. No applied path in
  `workspace_actions` sets `undo_available = False`, except an outcome already undone (test enumerating the paths).
- A3. Live, on a temporary data-root copy and `JARVISOS_PROOF_PORT`: one chat turn that applies a change through an act
  tool and then undoes it from the visible Undo control. The transcript and the screenshots are attached.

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
