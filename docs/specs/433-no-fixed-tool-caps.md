# 433 — No fixed tool-call caps in Hermes answer loop

Status: ready
Depends on: —

## Goal

Remove arbitrary fixed caps on research tool reads (`DEFAULT_RESEARCH_BUDGET = 8`) and low turn step limits (`DEFAULT_TURN_CAP = 10`) in the Hermes answer loop so a model that is still making progress is never stopped prematurely. Replace fixed budgets with progress-based stall detection and a high runaway safety ceiling, stop unconditional tool-history shrinking on non-local routes when context has room, and keep tool call counts, steps and wall time as descriptive telemetry only.

## Code facts checked at `59cdad04`

- `backend/app/modules/agents/hermes/supervisor.py::DEFAULT_RESEARCH_BUDGET` (8) and `backend/app/modules/agents/hermes/worker_shim.py::DEFAULT_RESEARCH_BUDGET` (8) enforce a hard 8-call cap on non-web research tools via `RESEARCH_BUDGET_NOTICE`, cutting off multi-step memory/navigation lookups on the 9th read.
- `backend/app/modules/agents/hermes/supervisor.py::DEFAULT_TURN_CAP` (10) and `backend/app/modules/agents/hermes/worker_shim.py::DEFAULT_TURN_CAP` (10) withhold all tools and force a final answer after 10 steps even when each step retrieves new data.
- `backend/app/modules/agents/hermes/worker_shim.py::Worker.claim_tool_call` already caches identical `(tool_name, canonical_args)` calls per turn and returns `repeated_call_response` without re-executing them, but does not detect consecutive no-progress / repeated-call stalls.
- `backend/app/modules/agents/hermes/supervisor.py::infer_envelope` unconditionally calls `backend/app/modules/agents/hermes/worker_shim.py::shrink_tool_history` on every non-local route, discarding earlier tool output even when the context window has ample headroom.
- `backend/app/modules/agents/hermes/supervisor.py::turn_deadline` computes the turn wall-clock timeout from `turn_cap * step_seconds + 120` clamped to `[600, 3600]`.

## Scope

1. **Remove the 8-read research budget cap by default.** Set `DEFAULT_RESEARCH_BUDGET = None` (unlimited) in both `supervisor.py` and `worker_shim.py` so `research_budget` defaults to `None`. When `research_budget is None`, neither `Worker.claim_tool_call` nor `supervisor.py` blocks research reads; `turn_research_count` remains tracked for telemetry. Keep explicit positive integer `research_budget` overrides working only when set explicitly by callers/tests, or update legacy cap-enforcement tests to assert unlimited default behavior alongside explicit override behavior.
2. **Replace the 10-step cap with a high runaway ceiling and stall detection.** Raise `DEFAULT_TURN_CAP` from `10` to a high runaway safety ceiling (`RUNAWAY_TURN_CEILING = 64`, `DEFAULT_TURN_CAP = RUNAWAY_TURN_CEILING`) purely against infinite loops, keeping `turn_deadline` bounded cleanly to `[600, 3600]` seconds. Add deterministic no-progress stall detection in `worker_shim.py`: if the model issues 3 consecutive repeated identical tool calls (or 3 consecutive steps whose tool calls are all repeats / produce no new tool result), withhold tools on the next step with a clear stall notice so it concludes or hands off instead of looping. If the runaway ceiling is ever hit, record `runaway_ceiling_hit: true` in turn telemetry/events.
3. **Stop unconditional tool-history shrinking.** Remove the unconditional `shrink_tool_history(messages)` call in `supervisor.py::infer_envelope` for non-local routes; context growth is already managed on demand by `message_budget.py` only when approaching the context limit. Preserve `shrink_tool_history` and `compact_tool_payload` only for genuine context-budget overflow compaction.
4. **Telemetry stays descriptive.** Tool call counts, research call counts, step counts and wall time remain recorded and reported as information only; no automatic refusal or score penalty for using >8 reads or >10 steps.

## Boundaries

- Do not weaken any egress, grant, sensitivity, workspace-isolation or confirmation boundary.
- Do not change external provider routing (`route_class="auto"` stays local-only) or schema/migrations.
- Constrained tool-call grammar, real local embedder, and progressive tool disclosure are separate subsequent specs.

## Acceptance

- A model making 9+ distinct research reads and 11+ progressing steps completes without `RESEARCH_BUDGET_NOTICE` or premature `Turn cap reached.`.
- A model repeating identical tool calls with no new information is stopped cleanly by the no-progress stall detector after 3 consecutive no-progress steps.
- Non-local `infer_envelope` preserves earlier tool results instead of unconditionally shrinking them.
- Focused offline tests in `backend/tests/` prove unlimited default reads, >10 progressing steps, 3-step no-progress stall stop, runaway ceiling telemetry, and preserved non-local tool history; existing Hermes test suite passes with zero regressions.
- Lint (`ruff`), `gen_modules.py`, `check_spec_status.py` and exact-head CI pass. Medium risk: coordinator diff review before merge.
