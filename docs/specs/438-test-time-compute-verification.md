# 438 — TEST-TIME-COMPUTE-1

Status: ready
Depends on: 428, 433, 437

## Goal

Add an opt-in, deterministic test-time compute (multi-attempt self-consistency + Spec 428 number-provenance selection)
layer to `HermesSupervisor.turn` so that on complex calculation and project-memory turns Jarvis can run `N` independent
attempts (`JARVIS_TEST_TIME_ATTEMPTS`, default `1`) and deterministically pick the attempt with the fewest Spec 428
unverified-number/refused-read findings and the highest cross-attempt numeric agreement. No model judges the candidates.
Default remains `1` until paired benchmarks on `long_chain_cases_v1.json` prove a quality gain.

## Why

Maintainer directive `L20261205154007-9976` §4 ("More compute at answer time (maintainer: 'assolutamente'): several
attempts on memory and calculation answers, with the spec 428 number check (and agreement between attempts) choosing the
answer. Time is subordinate.") and §8 ("then the graph evaluation and more test-time compute measured on them").
Local Q2_K_XL models show stochastic variance across repetitions on multi-step engineering chains and project-memory
reads: a single bad tool call or arithmetic slip can ruin one attempt while 2 of 3 attempts get the exact right chain.
Combining multiple independent attempts with Spec 428's deterministic provenance check and numeric self-consistency
converts extra local compute into higher answer accuracy without requiring a larger model or a model-as-judge.

## Code facts checked at `e51958c6`

- `backend/app/modules/agents/hermes/provenance.py::pre_answer_findings` returns deterministic findings for unverified
  answer numbers, numbers traced only to own script constants, and missing-data conclusions after only refused/failed
  reads.
- `backend/app/modules/agents/hermes/provenance.py::extract_assistant_numbers` extracts `(raw_text, float_value)` pairs
  from an assistant answer.
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor.turn` orchestrates a single Hermes turn, resets
  `turn_evidence_ledger` and `turn_tool_outcomes`, invokes the worker relay loop, and returns the turn response dict.
- `backend/app/modules/agents/hermes/supervisor.py::run_governed_inference` executes each relayed inference step through
  `run_ai_task` and already supports Spec 428 `pre_answer_check`.

## Scope

In scope:
1. **Configuration (`test_time_compute.py`).** Add `backend/app/modules/agents/hermes/test_time_compute.py` with:
   - `resolve_test_time_attempts(override: int | None = None) -> int`: reads `override` if provided, else
     `JARVIS_TEST_TIME_ATTEMPTS` env var, defaulting to `1` and clamped to `[1, 5]`. Invalid env values fall back to
     `1`.
   - `score_attempt(index: int, response: dict[str, Any], evidence_ledger: Sequence[Any], tool_outcomes: Sequence[Any]) -> AttemptCandidate`:
     computes `status`, `finding_count` (via `provenance.py::pre_answer_findings`), and `numbers` (via
     `provenance.py::extract_assistant_numbers`).
   - `select_best_attempt(candidates: Sequence[AttemptCandidate]) -> tuple[AttemptCandidate, dict[str, Any]]`:
     computes pairwise numeric agreement across completed candidates (two floats agree when
     `abs(a - b) <= max(1e-9, 0.01 * max(abs(a), abs(b)))`; each candidate's `agreement_score` is the mean fraction of
     its extracted numbers matched in each other completed candidate, or `0.0` if fewer than 2 completed candidates or
     no numbers). Selects the winning candidate deterministically by:
     1. `status == "completed"` preferred over non-completed;
     2. lowest `finding_count` (Spec 428 clean attempts beat attempts with unverified numbers or refused-read claims);
     3. highest `agreement_score` (self-consistency across attempts);
     4. lowest `index` (deterministic tie-break).
     Returns `(winner, summary_dict)` where `summary_dict` contains `attempts_requested`, `attempts_completed`,
     `selected_index`, and per-candidate `{index, status, finding_count, agreement_score, number_count}`.
2. **Supervisor integration (`supervisor.py`).** Add optional `test_time_attempts: int | None = None` to
   `HermesSupervisor.turn`:
   - Resolve `effective_attempts = 1 if light else resolve_test_time_attempts(test_time_attempts)`.
   - When `effective_attempts == 1`, execute the existing single-attempt path unchanged (zero overhead, zero behavior
     change).
   - When `effective_attempts > 1`, run `effective_attempts` independent executions of the single-attempt turn body
     (each starting with fresh `turn_evidence_ledger` and `turn_tool_outcomes` and preserving per-call `run_ai_task`
     accounting), score each with `score_attempt`, select the winner with `select_best_attempt`, restore the winning
     attempt's `turn_evidence_ledger` / `turn_tool_outcomes` on the supervisor, attach `"test_time_compute": summary`
     to the returned response dict, and emit a `hermes.test_time_compute` event (metadata only, no prompt/answer text).
3. **Offline tests (`backend/tests/test_test_time_compute_438.py`).**
   - Env parsing and clamping (`unset` -> 1, invalid -> 1, `0` -> 1, `3` -> 3, `9` -> 5).
   - Selection prefers Spec 428 clean (`finding_count == 0`) over unverified candidate even if unverified candidates agree.
   - Selection prefers majority-agreeing numeric candidate when `finding_count` ties (e.g., 2 attempts compute `65168.9`
     and 1 computes `42000.0` -> picks a `65168.9` candidate with higher `agreement_score`).
   - Deterministic tie-break (earliest index) and graceful handling when one attempt fails (`status != "completed"`).
   - Light turns always force `effective_attempts == 1` even when `JARVIS_TEST_TIME_ATTEMPTS=3`.
   - `HermesSupervisor.turn` multi-attempt wiring test with mocked single-attempt execution confirming the winning
     response, restored ledger, and `test_time_compute` telemetry summary.

Out of scope:
- Changing the default from `1` (decided only after paired `long_chain_cases_v1.json` benchmark evidence).
- LLM-as-a-judge or reranker models over candidate answers.
- Parallelizing attempts against a single local GPU server (sequential execution avoids KV-cache contention on local
  `llama-server`).
- Spec 439+ temporal graph memory evaluation or L4 handoff rubric grading.

## Acceptance criteria

- `JARVIS_TEST_TIME_ATTEMPTS` unset or `1` preserves exact single-attempt behavior with zero extra model calls.
- With `JARVIS_TEST_TIME_ATTEMPTS=3` (or `test_time_attempts=3`) on a non-light turn, `HermesSupervisor.turn` runs 3
  attempts, scores them deterministically via `pre_answer_findings` and pairwise 1% numeric agreement, returns the
  winning attempt's response with `test_time_compute` telemetry, and emits `hermes.test_time_compute`.
- All new unit tests in `backend/tests/test_test_time_compute_438.py` pass offline alongside existing Hermes/provenance
  tests, `ruff check`, and repo CI gates.
