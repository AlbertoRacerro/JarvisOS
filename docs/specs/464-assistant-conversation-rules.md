# 464 — ASSISTANT-CONVERSATION-RULES-1

Status: ready
Depends on: none

## Goal

The engineering assistant's system prompt carries one short block of conversation rules for project and design
work: start from the stored project state, show "what I understood" before any plan or calculation, ask the purpose,
scan the limiting factor early, number points and tag sources and horizons, recommend first, recap on request, and
triage blocked results. Standalone generic questions and light turns keep today's behaviour.

## Why

The maintainer's role-play sessions lost most turns to mental-model divergence that a sketch and a purpose question
would have surfaced at turn one (directives L20261208075023-3247 §1 and L20261208181949-6c4c §2, both "behaviour, not
new code"). This is the cheapest step of those directives and the precondition for the simulated-user bench, which
scores exactly these behaviours.

## Removes or replaces

Nothing removed: no existing prompt rule covers conversation conduct. The block replaces no current rule; the final
answer format (`Answer:` first) stays and holds the understanding and questions on a project turn that is not yet
confirmed.

## What you will see

- In Assistant, a domanda sul progetto (per esempio "quanto può essere lungo un tubo?") riceve prima "ecco cosa ho capito": uno schizzo testuale dell'impianto dai dati salvati, tre ipotesi e la domanda "procediamo con quello che ho capito?".
- Nella prima risposta l'assistente chiede quale decisione dipende dalla domanda, e prima di calcoli lunghi dice quale vincolo limita di più.
- I punti sono numerati, ogni numero dice da dove viene, e una domanda generica (per esempio una formula) riceve ancora la risposta diretta di oggi.

## Code facts checked at `888b3559`

- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor._run_single_turn` builds `compact_system_prompt` for each
  turn as role instructions plus `COMPACT_METHODOLOGY` (plus `FINAL_TOOL_RESULT_RULES`), or `LIGHT_ROLE_LINE` alone on a
  light turn; the relay replaces the worker's system message with it.
- `backend/app/modules/agents/hermes/worker_shim.py::COMPACT_METHODOLOGY` holds the method rules and the final answer
  format `ANSWER_FORMAT_TEXT`; it already separates standalone generic questions from project questions.
- `backend/app/modules/agents/hermes/roles.py::get_role_instructions` gives the per-role line; all four roles share the
  compact methodology.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::dispatch_knowledge_read_tool` already serves the views the
  rules point to: `project_revisions` and `memory_records` (stored decisions and facts), `limiting_factors`
  (binding constraint), `balance_closure`.

## Scope

In scope:
- One new constant `CONVERSATION_RULES` in `worker_shim.py`, at most 220 words, appended after `COMPACT_METHODOLOGY` on
  every non-light turn, for every role. Its content, in order:
  1. Applies to project or design work; standalone generic questions keep the direct answer.
  2. Read stored project facts and decisions first (`project_revisions`, `memory_records`); cite them as "from the
     project: X (date)" and ask only when X may be out of date.
  3. Before a plan or calculation: "what I understood" as a short text sketch of the configuration plus at most three
     assumption lines, ending with a request to proceed; inside `Answer:` while unconfirmed.
  4. First turn: ask which decision depends on the question and the larger goal; ask as many questions as doubt
     requires.
  5. Early limiting-factor scan (`limiting_factors` view or a quick balance): which constraint binds and by how much;
     check the problem exists, and at which scale, before comparing solutions.
  6. Every proposed calculation, simulation or experiment names the decision it informs and the result that would
     change it.
  7. Number the points raised; turn the user's reply into a per-point list (accepted, changed, rejected, open); points
     not mentioned stay open unless the user said they agree with everything else; end with what is still open.
  8. Raise what the user is not considering.
  9. Tags: each promised action exists / to connect / missing; each number's origin (measured, literature, read from a
     graph, named tool, assistant estimate, user decision); each idea or constraint its horizon (prototype, pilot,
     plant, long term).
  10. Plain words, no compressed shorthand; when two quantities share a unit, name each and what it is compared with.
  11. Recommendation first, then alternatives.
  12. Recap on request or at close: starting question, where we are, decisions, parked items with reopen condition,
      open points, next steps.
  13. When blocked: a capability gap is stated as a general request naming the capability family and other cases that
      would use it; a data gap names what to search; meanwhile continue with bounds.
- Tests pinning the block's presence and placement.

Out of scope (binding non-goals):
- Writing reminders, roadmap items or decisions (3247 §2.1), CAD draft sketches (§2.2), job queue, side ledger panel
  (6c4c F7), automatic limiting-factor runs (F4): separate specs.
- Any frontend change, new tool, new view or schema change.
- Changing `LIGHT_ROLE_LINE`, `FINAL_TOOL_RESULT_RULES`, `ANSWER_FORMAT_TEXT` or role lines.
- Changing the bench defaults (L20261207074652-501e) or seed expansion (held by L20261207075645-2e65).

## Files likely touched

- `backend/app/modules/agents/hermes/worker_shim.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/tests/test_final_prompt_layer_427.py` (or a new `backend/tests/test_conversation_rules_464.py`)

## Design constraints

- Generic text only: no project, organism, part or unit names in the rules.
- At most 220 words; the local route has a small context and short instructions work better there (3247 §4).
- Light turns are unchanged; the rules are not added to the worker's own fallback instructions, which the relay
  replaces.
- No rule names a tool or view that does not exist at the implementation head.

## Acceptance criteria

1. On a non-light turn `compact_system_prompt` is role instructions, `COMPACT_METHODOLOGY`, `CONVERSATION_RULES`,
   `FINAL_TOOL_RESULT_RULES` in that order (with the intermediate-prose rule where it is enabled today).
2. On a light turn `compact_system_prompt == LIGHT_ROLE_LINE`.
3. `CONVERSATION_RULES` has at most 220 words, contains the 13 items above in substance, and every view it names is in
   the knowledge-read allowed views.
4. One real local-route Assistant turn on a temporary data-root copy (`JARVISOS_PROOF_PORT`, never `:8000`) with a
   project question shows a "what I understood" sketch and a purpose question before any calculation, and one generic
   question still gets a direct answer. Transcripts are kept as evidence; this is execution evidence, not a score.

## Required tests

- Prompt-order and light-turn assertions (criteria 1–2) in the existing final-prompt-layer test.
- Word cap and view-name check (criterion 3), offline.

## Definition of done

Test gate green, acceptance criteria met with the live-turn transcripts attached to the PR, STATUS row updated.
