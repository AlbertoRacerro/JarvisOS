# 426 — TOOL-PATH-REPAIR-1

Status: in_review
Depends on: 374, 418, 424, 425

## Goal

When a local or cloud model makes a refused `jarvis_knowledge_read` call, the tool result tells it exactly how to
correct the call: which argument the chosen view needs, which keys it accepts, the valid values or bounds that were
violated, and a one-line example of a valid call for that view. A reply that is tool-call syntax instead of a
user-facing answer is no longer delivered as the final answer. Both changes are kept only if a paired benchmark
comparison on the same public cases shows no loss of answer quality.

## Why

The reviewed benchmark runs show that most of the gap between a model answering alone and the same model inside Jarvis
comes from the tool path, not from model knowledge: refused knowledge calls whose only feedback is a bare
`invalid_arguments` code, after which the model concludes that the data is missing, and one final reply that was raw
tool-call text. The failure register (spec 425) records these rows; this slice is the first repair against them.
Splitting the tool into several smaller tools is deferred: corrective errors fix the observed failure directly and keep
the local first-step schema inside its size guard; a split is planned only if the paired run still shows invalid-call
failures.

## Code facts checked at `1c0f9283`

- `backend/app/modules/agents/hermes/knowledge_read_tool.py::dispatch_knowledge_read_tool` returns `(None, code)` with
  bare codes (`unknown_view`, `invalid_arguments`, `cross_workspace_denied`) for every refused call; the per-view
  accepted keys are `_VIEW_ALLOWED_KEYS` and the limit bounds `_VIEW_LIMIT_BOUNDS`.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::scope_knowledge_views` gives the per-turn view list.
- `backend/app/modules/agents/hermes/supervisor.py::refusal_message` turns a refusal into a short model-facing reason,
  today only for `jarvis.calc_run` (spec 374 item 2) and grant errors.
- `backend/app/modules/agents/hermes/calc_run_tool.py::argument_problem` is the existing pattern: names the wrong
  argument, never echoes a value.
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor._handle_tool` attaches that reason as
  `tool_result["message"]` for every route, local and cloud.
- `backend/app/modules/agents/hermes/supervisor.py::missing_final_answer` and
  `backend/app/modules/agents/hermes/supervisor.py::strip_template_from_reply` are the existing final-reply guards
  (spec 372); the final text is taken from the last response at the end of the step loop.
- `backend/app/modules/agents/hermes/broker_mcp.py::_KNOWLEDGE_READ_TOOL` is the tool schema; its description is one
  short line.

## Scope

In scope:
1. **Corrective refusal for knowledge reads.** Add a knowledge-read `argument_problem`-style function and route
   `refusal_message` to it for `jarvis.knowledge_read`. For each refusal it states, in one or two short lines: for an
   unknown view, the valid views of this turn; for an invalid call, which key is missing, not accepted, of the wrong
   type or out of bounds for that view, the accepted keys of the view, the allowed values where they are a closed set
   (for example `state`, `solver_kind`, the `component:`/`requirement:` prefixes), and one example call shape with
   placeholder values; for a cross-workspace refusal, that the current workspace is used when `workspace_id` is
   omitted. It ends with "retry with corrected arguments; a refused call does not mean the data is missing". The
   dispatch keeps returning the same codes; validation is not loosened.
2. **Tool-call text is not a final answer.** Reproduce the reviewed register row `418-raw-tool-call-final` from its
   saved run first and name the path that let it through. Then, when the reply that would end the turn is tool-call
   syntax (a JSON `tool_calls` object, a recognised tool-call markup, or a call to an admitted tool name) rather than an
   answer, the loop either executes it as a call when tools are still admitted, or gives one bounded finalisation pass
   asking for the answer from the results already obtained. If that pass also fails, the turn ends with an explicit
   failure state rather than the raw text.
3. **Paired comparison.** Run the public `bench_cases_v1` set at k3 on Q2_K_XL with the merged head as treatment; the
   control is the completed run on `dc835720` (no rerun of the control unless the task digest or route changed). Report
   per task and per area: content score, invalid-call count, refused-then-missing conclusions, raw-tool-call finals,
   mean input tokens, wall time. A Haiku in-Jarvis run is added only if the free quota allows it within the zero-cost
   rule.
4. **Register.** Import the treatment run into the register (spec 425). Close a seeded row only after a fresh variant
   of its verification case passes and the coordinator records it.

Out of scope (binding non-goals):
- Splitting `jarvis_knowledge_read` into several tools, adding views, or changing what any view returns.
- The final prompt layer, the instruction rewrite and the pre-answer number check (directive part B items 2–4): each is
  its own spec with its own paired run.
- Loosening argument validation, workspace scoping or grant checks; echoing argument values, ids from other
  workspaces, paths or secrets in a refusal.

## Files likely touched

- `backend/app/modules/agents/hermes/knowledge_read_tool.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- Focused tests next to `backend/tests/test_hermes_local_turn_fixes_374.py`

## Design constraints

- The refusal text is derived from the same `_VIEW_ALLOWED_KEYS`, bounds and closed value sets the dispatch uses, so
  the message cannot drift from the validation. Bounded to a few hundred characters.
- No argument value is echoed; unknown keys are reported by name only when the name is an accepted key of some view,
  otherwise as "an unknown key".
- The finalisation pass adds at most one model call per turn and is visible in the turn's guard events like the
  existing nudges.
- Offline tests use fake providers only.

## Acceptance criteria

1. For every view, a call missing each required argument, with an unaccepted key, with a wrong-type value and with an
   out-of-bounds limit returns a message naming the problem, the view's accepted keys and a valid example; no value from
   the call appears in it. An unknown view lists the turn's views.
2. A fake model that makes one invalid knowledge call and then follows the message completes the task on its retry.
3. A fake final reply consisting of tool-call syntax is not delivered as the answer: it is executed or finalised once,
   and a second failure ends with an explicit failure state.
4. The paired comparison exists for the exact merged head with the numbers above; the change is kept only if the mean
   content score does not fall and the invalid-call and refused-then-missing counts do not rise. Otherwise the failing
   part is reverted and the result recorded in the register.

## Required tests

- Offline focused tests for items 1–3 and for the unchanged refusal codes.
- Ruff on the changed files; the existing Hermes turn-guard tests stay green.

## Definition of done

Focused tests and lint pass, exact-head CI green, one severe diff review, and the paired benchmark comparison with its
register import reviewed by the coordinator. No UI change.

Editable tool settings: no external solver or tool path is added or changed.
