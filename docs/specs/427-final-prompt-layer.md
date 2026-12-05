# 427 — FINAL-PROMPT-LAYER-1

Status: ready
Depends on: 426

## Goal

Every Hermes turn, on local and cloud routes, ends its standing instructions with one short fixed block of rules about
tool results: copy numbers exactly as the tool returns them; when a call is refused, correct the arguments and retry;
a refused or failed call does not mean the data is missing; when the data is really missing, say so and give no
number for it. The block is kept only if a paired benchmark comparison shows no loss of answer quality.

## Why

The reviewed benchmark failures include numbers taken from the model's own knowledge instead of the tool result, and
"data missing" conclusions after a refused call. Spec 426 makes refusals say how to correct the call; this slice puts
the matching rule where the model reads it last. Today the local compact prompt has a general "never invent a number"
sentence in the middle of its methodology, and the cloud route's standing instructions have none of these rules.

## Code facts checked at `cfc5efb1`

- `backend/app/modules/agents/hermes/worker_shim.py::COMPACT_METHODOLOGY` holds the local methodology, including
  "never invent a DOI, URL or number".
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor.turn` builds `compact_system_prompt` from the
  role instructions and `COMPACT_METHODOLOGY` (plus the optional intermediate-prose block); it is applied only on
  `local:` routes through `backend/app/modules/agents/hermes/supervisor.py::compact_system_message`.
- `backend/app/modules/agents/hermes/worker_shim.py::Worker._build_agent` passes the role instructions
  (`backend/app/modules/agents/hermes/roles.py::get_role_instructions`) as the agent's ephemeral system prompt; this is
  what cloud routes read.

## Scope

In scope:
1. One constant `FINAL_TOOL_RESULT_RULES` (at most four short lines, English, no project content) in `worker_shim.py`.
2. Append it as the last block of `compact_system_prompt` for full (non-light) turns, after any optional block, and as
   the last block of the cloud route's standing instructions. Light turns (no tools offered) do not get it.
3. Remove the now-duplicated "never invent a DOI, URL or number" clause from `COMPACT_METHODOLOGY` only if the new
   block covers it; keep the DOI/URL part.
4. Paired comparison: public `bench_cases_v1`, k3, Q2_K_XL, treatment on the merged head; control is the spec 426
   treatment run (same task digest and route), not a new run. Report per task and area: content score, invented or
   untraced numbers, refused-then-missing conclusions, mean input tokens, wall time. Import the treatment run into the
   failure register (spec 425).

Out of scope (binding non-goals):
- Rewriting or compressing other instructions, tool descriptions or recipes (directive part B item 3, its own spec).
- The pre-answer number check (part B item 4).
- Any change to tool behaviour, grants or the light-turn path.

## Files likely touched

- `backend/app/modules/agents/hermes/worker_shim.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- A focused test next to `backend/tests/test_hermes_local_turn_fixes_374.py`; update any test that asserts the exact
  compact prompt text.

## Design constraints

- The block is the same text on both routes and is the final block of the instructions the model receives.
- Keep the added prompt under about 80 tokens; the local first-step budget guard (spec 368) must still pass.
- Offline tests use fake providers only.

## Acceptance criteria

1. A full local turn's system message ends with the block; a light turn's does not.
2. The cloud route's ephemeral system prompt ends with the block.
3. The spec 368 budget tests pass unchanged.
4. The paired comparison exists for the exact merged head; the block is kept only if the mean content score does not
   fall and the untraced-number and refused-then-missing counts do not rise. Otherwise it is reverted and the result
   recorded in the register.

## Required tests

- Focused offline tests for criteria 1–3; Ruff on changed files.

## Definition of done

Focused tests and lint pass, exact-head CI green, one severe diff review, and the paired comparison with its register
import reviewed by the coordinator. No UI change.

Editable tool settings: no external solver or tool path is added or changed.
