# 416 — KNOWLEDGE-VIEW-SCOPE-1

Status: in_review
Depends on: 368

## Goal

On a local Hermes turn the model sees, in its prompt, the names of the `jarvis_knowledge_read` views it may pick, and
only the views that fit the turn: a small general set, the set of the active surface, and the sets named by fixed
question words. The same scoped list narrows the tool's `view` enum in the compact schema and in the response
grammar. The spec 368 size guard then measures a per-turn list, so new views can be added without each one eating
into a shared 14,000-character budget.

## Why

Directive `L20261127191802-5834` keeps adding deterministic pieces as `jarvis_knowledge_read` views (27 after
spec 413). Two defects follow, both checked in the code:

- On a `local:` route the prompt gives each tool parameter only its JSON type, so `view` reaches the small model as
  `"string"`. The 27 names exist only in the decoding grammar: the model is forced to a valid name without ever
  being shown the choices. That makes the small model guess, which the directive's goal ("calculates rather than
  guesses") forbids.
- The spec 368 guard in `backend/tests/test_hermes_local_budget_368.py` builds the compact schemas with the full
  enum and was at 13,998 of 14,000 characters on the process surface after spec 413, which had to rename its view to
  fit (finding `L20261202184828-90e8`). The next view breaks it.

Scoping the enum per turn fixes the first and contains the second: fewer, visible choices for the model, and a
per-surface budget that grows only with the views of that surface.

## Code facts checked at `10448b04`

- `backend/app/modules/ai/thread_service.py::_turn_tools` picks at most seven model-visible tools from the surface
  (`process`, `bluecad`, `studio`, `versions` add `<surface>_read`/`<surface>_act`) and fixed question-word groups;
  `jarvis_knowledge_read` is in every turn.
- `backend/app/modules/agents/hermes/broker_mcp.py::_KNOWLEDGE_READ_TOOL` declares the single static `view` enum
  served to the worker for every turn.
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::_ALLOWED_VIEWS` and
  `backend/app/modules/agents/hermes/knowledge_read_tool.py::_VIEW_ALLOWED_KEYS` are the dispatch-side view list and
  per-view argument keys; `backend/app/modules/agents/hermes/knowledge_read_tool.py::dispatch_knowledge_read_tool`
  returns `unknown_view` for a name outside `_ALLOWED_VIEWS`.
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor._handle_relay` receives each relay frame
  (tools, `allowed_tools`, messages), requires a `local:` route, and knows the turn's question as
  `active_turn_prompt`.
- `backend/app/modules/agents/hermes/supervisor.py::_admitted_tools` filters frame tools by `allowed_tools`.
- `backend/app/modules/agents/hermes/supervisor.py::_local_tool_prompt` reduces each parameter to its JSON `type`, so
  enum values never reach the local prompt.
- `backend/app/modules/agents/hermes/supervisor.py::infer_envelope` builds the prompt from `_local_tool_prompt` on
  `local:` routes and from the compact schemas otherwise.
- `backend/app/modules/agents/hermes/supervisor.py::compact_tool_schemas` keeps every `enum`;
  `backend/app/modules/agents/hermes/supervisor.py::tool_response_schema` copies each tool's parameters, enum
  included, into the decoding grammar.

## Scope

In scope:

1. **One view-group table**, owned by `knowledge_read_tool.py` next to `_ALLOWED_VIEWS`, assigning every view to
   one or more named groups. Initial assignment (the implementer may move a view with a one-line reason in the PR):
   - `general` (every turn): `workspaces`, `memory_records`, `literature_sources`, `literature_entries`,
     `project_revisions`, `ai_jobs_recent`, `table_counts`, `engineering_heuristics`, `change_impact`,
     `upstream_levers`;
   - `process`: `calc_runs`, `flowsheet_profiles`, `balance_closure`, `limiting_factors`, `economics_summary`,
     `parameter_elasticity`, `runtime_estimate`, and the site comparison view;
   - `versions`: `design_versions`, `kpi_preferences`, `version_diff`, `version_pareto`, `version_robustness`,
     `version_similarity`, `evidence_distance`, `economics_summary`;
   - `design`: `fmea_checklist`, `regulation_impact`, `parameter_elasticity`, `runtime_estimate`,
     `evidence_distance`, `calc_runs`.
   A test fails when a view in `_ALLOWED_VIEWS` is in no group or a group names an unknown view.
2. **A deterministic per-turn view list**: `general` + the surface's group (`process` and `studio` → `process`,
   `versions` → `versions`, `bluecad` → `design`) + every group whose fixed question words match (for example
   version/pareto/variant → `versions`; balance/flowsheet/profile/limiting → `process`; fmea/regulation/failure →
   `design`). No model call. A turn with no surface and no matching word gets every view, as today.
   The order of the list is stable (the order of `_ALLOWED_VIEWS`).
3. **Applied in the relay**: before `_admitted_tools`/`infer_envelope`, the supervisor replaces the `view` enum of
   `jarvis_knowledge_read` in the frame tools with the turn's list. It derives the surface from the turn's
   `allowed_tools` (`mcp__jarvis__jarvis_<surface>_read`) and the words from `active_turn_prompt`, so no new
   plumbing through `thread_service` is needed. The narrowed enum reaches the compact schemas and the grammar.
4. **Enum values visible on local routes**: `_local_tool_prompt` renders a parameter with an `enum` as its values
   joined by `|` (for example `"solver_kind":"cfd|dynamic|fem|runner"`) instead of its type. Other parameters are
   unchanged.
5. **Budget guard updated**: the spec 368 guard builds the compact schemas with the scoped enum for each surface
   (`none` with a no-match question, `process`, `bluecad`, `studio`, `versions`) and keeps both limits: compact
   payload `< 14000` characters and local first-step prompt `< 6500` characters.

Out of scope (binding non-goals):

- Permission. The scoped list is a prompt and grammar aid, not an authority boundary: `dispatch_knowledge_read_tool`
  still accepts every view in `_ALLOWED_VIEWS`, grants are unchanged, and no view is removed.
- Changing `_turn_tools`, the seven-tool cap, `HERMES_TOOL_ALLOWLIST` or `ADMITTED_TOOLS`.
- New views, renaming views, or changing what any view returns.
- Any frontend change.

## Files likely touched

- `backend/app/modules/agents/hermes/knowledge_read_tool.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/tests/test_hermes_local_budget_368.py`
- a new focused test file `backend/tests/test_knowledge_view_scope_416.py`

## Design constraints

- Deterministic and pure: the view list is a function of (surface, question text) only.
- The `jarvis_knowledge_read` schema in `broker_mcp.py` stays the full list; narrowing happens per frame in the
  supervisor on a copy, never by mutating the module-level tool definitions.
- Frames with `allowed_tools == []` (step cap, light turns) are unaffected.
- Existing tests of individual views keep passing unchanged; `*_conformance.py` tests are not edited.

## Acceptance criteria

1. Every view in `_ALLOWED_VIEWS` belongs to at least one group, and every group name resolves (test).
2. For the `process` surface with a neutral question, the local first-step prompt contains `flowsheet_profiles` and
   `balance_closure` and does not contain `version_pareto`; for the `versions` surface the reverse (test).
3. A no-surface, no-match question gets the full enum, in `_ALLOWED_VIEWS` order (test).
4. The grammar from `tool_response_schema` for a scoped turn has exactly the scoped enum for `view` (test).
5. A model call naming a valid view outside the turn's list still dispatches (test), so scoping cannot break a
   correct call.
6. The spec 368 guard passes for all five surface cases with the scoped enum, and the process case is smaller than
   the unscoped one (measured on `10448b04`: 13,985 unscoped, 13,818 scoped). The enum is not the main consumer:
   `jarvis_process_act` is about 5,650 of those characters, so headroom for new `process_act` operations needs its
   own change; this spec only stops views of other surfaces from counting against a surface.
7. `_local_tool_prompt` shows enum values joined by `|`; a non-enum parameter still shows its type (test).

## Required tests

- Offline unit tests for the group table, the per-turn list (surface and word rules, fallback), the relay narrowing
  on a frame copy, the local prompt rendering, the grammar enum, and the dispatch of an out-of-list view.
- The updated spec 368 size guard over the five surface cases.
- `ruff check` clean; the focused Hermes tests (`test_hermes_local_budget_368.py`, the knowledge-read view tests)
  pass.

## Definition of done

Test gate green (see `AGENTS.md`), acceptance criteria met, spec status updated, summary written. Medium risk:
CI green on the exact head and one severe review of the diff.
