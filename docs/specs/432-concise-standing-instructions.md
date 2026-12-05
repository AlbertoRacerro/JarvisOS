# 432 — CONCISE-STANDING-INSTRUCTIONS-1

Status: ready
Depends on: 427, 428, 429

## Goal

Hermes's standing instructions (role text, methodology, final tool-result block, tool descriptions) say the current
rules in fewer words, on local and cloud routes alike. The rules now include the assumption rule of the benchmark
grading guideline `assumption-grading-v2`: when a reasonable engineering default exists, use it, say why it is
reasonable, give the estimate with its reliability and the datum that would make it rigorous; when none applies, say
which datum is missing and why no default applies, and offer concrete ways forward. Before the rewrite, a measurement
shows where a task's input tokens go, so the rewrite targets the parts that are actually large. The change is kept
only if a paired benchmark shows no loss of answer quality.

## Why

The failure register holds reviewed entries `429-missing-data-options`, `429-water-assumption-rationale` and
`427-final-layer-refusal-bias`: the spec 427 block ends every full turn with "if the data is really missing, say so
and give no number for it", which pushes default-exists cases towards a bare refusal and offers no options. The
standing instructions themselves are short (about 1,000 characters on the local route at `1b76facb`), so most of the
26k input tokens per task come from elsewhere (tool schemas, tool results, rereads); compressing without measuring
first would cut the wrong thing.

## Code facts checked at `1b76facb`

- `backend/app/modules/agents/hermes/worker_shim.py::COMPACT_METHODOLOGY` is the local methodology (422 chars).
- `backend/app/modules/agents/hermes/worker_shim.py::FINAL_TOOL_RESULT_RULES` is the spec 427 final block (249 chars).
- `backend/app/modules/agents/hermes/worker_shim.py::Worker._build_agent` gives cloud routes the role instructions
  plus `FINAL_TOOL_RESULT_RULES` as the ephemeral system prompt.
- `backend/app/modules/agents/hermes/roles.py::get_role_instructions` returns the role text (278 chars for isaac).
- `backend/app/modules/agents/hermes/supervisor.py::compact_system_message` applies the compact prompt on local routes;
  `backend/app/modules/agents/hermes/supervisor.py::compact_tool_schemas` shrinks tool schemas there.
- `backend/app/modules/agents/hermes/broker_mcp.py::_TOOLS` holds 24 tool descriptions (2,805 chars) and input schemas
  (about 20k chars of JSON before compaction).
- `backend/app/modules/agents/hermes/knowledge_read_tool.py::scope_knowledge_views` limits the knowledge views offered
  per surface.
- `backend/tests/test_hermes_local_budget_368.py::test_first_step_uses_real_broker_schemas_size_guard` is the
  first-step size guard.

## Scope

In scope:
1. **Measure first.** A deterministic offline script that, for one saved benchmark run (results with traces), splits
   mean input tokens per task into: standing instructions, tool schemas, user prompt and context, tool results, and
   reread history. Run it on the 427+428 paired run and record the split in the 432 evidence.
2. **Rewrite the instruction text** in plain short English, same rules: role texts, `COMPACT_METHODOLOGY`,
   `FINAL_TOOL_RESULT_RULES`, and the tool and view descriptions where the measurement shows they matter. Replace the
   "give no number" sentence with the assumption rule above (at most about 60 words for the whole final block).
   Once spec 430 is merged, add one clause: search the web for general knowledge (typical values, standard methods)
   instead of answering from memory or refusing.
3. **Paired comparison**: public `bench_cases_v1`, k3, Q2_K_XL; control is the 427+428 run on the same task digest
   and route. Blind v2 grades on the missing-data cases; automatic content score on all. Report per area: content
   score, untraced numbers, refused-then-missing conclusions, mean input tokens, wall time. Import the treatment run
   into the failure register and close the three entries above only if their fresh variants pass.

Out of scope (binding non-goals):
- Tool behaviour, grants, the knowledge-read refusal logic (spec 426), the pre-answer check (spec 428).
- Compressing tool results or intermediate model output (spec 421 covers the latter).
- Hermes framework internals outside Jarvis's code.

## Files likely touched

- `backend/app/modules/agents/hermes/worker_shim.py`, `roles.py`, `broker_mcp.py`, `knowledge_read_tool.py`
- `scripts/benchmarks/agent_eval/` (the measurement script)
- Tests that assert exact instruction text; a focused test for the new final block.

## Design constraints

- Same rules, fewer words: no rule is dropped without a line in the PR body saying why.
- The final block stays the last block on both routes and is absent on light turns (spec 427).
- The spec 368 guard passes; the first-step prompt must not grow.
- Quality first (directive b5fe): keep the rewrite if quality is equal or better, even if tokens do not fall; record
  the token and time change.
- No project content in instructions; offline tests with fake providers.

## Acceptance criteria

1. The measurement script reports the five-part split for a saved run and has an offline test on a fixture.
2. The final block states the assumption rule (default, why reasonable, reliability, route to rigor; else missing
   datum, why no default, options) and no longer says "give no number" unconditionally.
3. Spec 368 and 427 tests pass (texts updated where they assert exact wording).
4. The paired comparison exists for the exact merged head; the change is kept only if blind v2 mean on the
   missing-data cases and the automatic content mean do not fall. Otherwise revert and record the result.

## Required tests

- Focused offline tests for criteria 1–3; Ruff on changed files.

## Definition of done

Focused tests and lint pass, exact-head CI green, one severe diff review, the paired comparison with its register
import reviewed by the coordinator, and a short Italian note to the maintainer. No UI change.

Editable tool settings: no external solver or tool path is added or changed.
