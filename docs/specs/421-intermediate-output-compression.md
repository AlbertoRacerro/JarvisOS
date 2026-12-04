# 421 — INTERMEDIATE-OUTPUT-COMPRESSION-1

Status: in_review
Depends on: 418

## Goal

Measure whether shorter intermediate prose improves the local Jarvis agent loop without reducing answer quality. Add one model-independent, opt-in harness instruction for intermediate assistant text, plans, step notes and messages to other agents. Keep the maintainer's prompt, tool payloads and final answer outside that instruction. Leave the mode off by default until the paired A/B evidence meets the acceptance gate.

## Why

Long local turns repeatedly read earlier assistant text. Concise prose may reduce context and prefill time, but the improvement is useful only if complex answers stay as correct as before. The same harness rule must work with later local models without changing model configuration.

## Code facts checked at `278dc594`

- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor._handle_relay` replaces the local system message, injects a saved plan, applies the local message budget, then calls governed inference.
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor.turn` constructs the local system prompt from role instructions and `COMPACT_METHODOLOGY`.
- `backend/app/modules/agents/hermes/message_budget.py::compact_local_messages` trims prior tool results and may compact prior steps; `size_breakdown` counts prompt categories without recording text.
- `backend/app/modules/agents/hermes/worker_shim.py::COMPACT_METHODOLOGY` holds the present method and final answer format.
- `scripts/benchmarks/agent_eval/runner.py::run_eval` writes per-repetition answer, score, wall time and tool counts; `read_job_metrics` reads aggregate local input/output tokens from `ai_jobs`.
- `backend/app/modules/ai/providers/local_llamacpp_adapter.py::LocalLlamaCppAdapter.complete` receives local provider usage, including reasoning tokens when reported.

## Scope

1. **Baseline accounting.** For the same public task sets and model, report per task and step: reported reasoning tokens, intermediate visible output tokens, final output tokens, input tokens reread, and prefill time. Separate measured values from estimates and unavailable fields. Never infer hidden reasoning or prefill from total output or wall time. Record existing context compaction and its lost text count before changing it.
2. **One opt-in harness rule.** Reuse the short, applicable writing rules from [JuliusBrussee/caveman](https://github.com/JuliusBrussee/caveman/blob/41d4d9afb04a62a4ced3285326998b44895493b1/skills/caveman/SKILL.md) with source and Apache-2.0 attribution. Apply them only to generated intermediate prose: text between tool calls, plan titles/findings, step notes, and messages to Hermes or other agents when those surfaces exist. Do not add a new agent channel for this experiment. Scope the rule in the local harness prompt, not model settings. Explicitly preserve full meaning, negations, exact code, commands, paths, units, numbers, citations, tool arguments and tool results. The user's input and final reply retain their current voice. No reasoning effort or reasoning-token limit changes.
3. **Evidence-preserving context.** Both A/B arms use the same bench-only context policy: do not shorten or omit tool results, numerical evidence or citations when preparing later model context. The production context policy stays unchanged. If full evidence exceeds the selected model's context window after reserving output capacity, fail visibly with the offending step and size instead of silently truncating. The existing 6k local target is a performance target, not the model's context limit. This is a bounded change to the local path used by the experiment, not a general context rewrite.
4. **Paired A/B.** Run the same Q2_K_XL build, public inputs, grader and `k >= 3` with mode off/on on the eight hard tasks, all fourteen `new_functions_v1` tasks, and a small public set of long multi-part requests. One local model occupies the GPU at a time. Reuse matching completed control repetitions; rerun only where task prompts, grader or metrics needed for this decision differ. The report includes total and intermediate tokens, per-step prefill and wall time, original and content-only scores, pass^k and standard errors per set. No tuning on the held-out split.
5. **Decision.** Enable by default only when each set's score drop is no larger than its standard error and tokens or time fall. Otherwise leave mode off. Record the decision and reasons in Italian, with a short maintainer pointer.

## Files likely touched

- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/app/modules/agents/hermes/message_budget.py`
- `scripts/benchmarks/agent_eval/runner.py`
- `scripts/benchmarks/agent_eval/new_functions_report.py`
- focused offline tests under `backend/tests/`

## Design constraints

- Keep `route_class="auto"`, grants, provider selection, tool execution, and safe defaults intact.
- The experiment must be selectable only by an explicit bench setting; production stays unchanged until the evidence gate passes.
- Preserve raw tool results in memory and bench context. The proof record may hold only counts, hashes or other secret-safe metadata, never raw payloads. Do not copy private prompts, results or task material into the public repository or a cloud arm.
- Use the upstream writing guidance as prompt text with attribution; do not install its proxy, hooks or dependencies.
- Add no framework, service or third-party dependency.
- Treat unavailable timing or token fields as unavailable. Do not fabricate them or call an estimate a measurement.

## Acceptance criteria

1. Offline tests prove mode-off prompt parity; mode-on changes intermediate prose instructions only, across local roles; the original user prompt and final answer instruction remain unchanged.
2. Offline tests prove that both A/B bench contexts retain exact code, numbers, citations, tool arguments and tool results, including repeated calls, and over-context failure is explicit at the selected model's actual window.
3. The benchmark report distinguishes reported reasoning, visible intermediate, final, reread input, prefill and wall time, with provenance for each metric and `unavailable` where necessary.
4. The three public sets complete paired `k >= 3` runs with matched grader and model build; the Italian report applies the quality and efficiency gate per set. The mode stays off until this evidence exists.

## Required tests

- Focused offline harness tests with fake provider frames, multi-step plan and tool outputs containing exact numeric, path, citation and code strings.
- Offline metric extraction tests using reported reasoning and timing fields, including absent fields.
- Existing agent eval tests and lint; exact-head CI before merge.

## Definition of done

Implementation merged after exact-head CI and a severe coordinator diff review; benchmark evidence recorded in the control ledger, Italian report delivered, and default state set only by the acceptance gate.
