# 428 — PRE-ANSWER-NUMBER-CHECK-1

Status: ready
Depends on: 363, 426

## Goal

Before a Hermes answer is delivered, a deterministic check compares its numbers with the numbers the turn actually
received (the question, its context blocks, and the tool results). When the draft has numbers that came from none of
them, or concludes that data is missing after only refused or failed calls, the model gets one repair pass with the
exact list and can correct the answer from the tool results, retry the call, or mark the number as its own estimate.
No model judges the numbers. The check is kept only if a paired benchmark comparison shows no loss of answer quality.

## Why

Directive L20261204221214-4df4 part B item 4. The reviewed benchmark failures include final numbers that no tool
returned (a textbook constant used instead of the value a knowledge card gave) and "data missing" conclusions after a
refused call. Spec 363 already keeps a per-turn ledger of tool-result numbers, but reading the code shows why it did
not prevent those failures:

1. It only annotates. `compute_number_provenance` runs in `thread_service._submit_hermes_interaction` after the answer
   is final; nothing reaches the model.
2. It accepts laundered numbers. `extract_tool_numeric_evidence` admits `jarvis_python`, and the calculation result is
   the script's printed text. A constant the model types into the script from its own knowledge and prints comes back
   as tool evidence and is marked verified.
3. Numbers given in the question or its context blocks are not evidence, so a correct answer that restates an input
   is marked unverified; that noise would make a repair pass fire on good answers.

## Code facts checked at `f0a89e28`

- `backend/app/modules/agents/hermes/provenance.py::extract_tool_numeric_evidence` builds `NumericEvidence` entries
  from succeeded tool results, `jarvis_python` included; `extract_assistant_numbers` and `match_number` parse and
  match answer numbers; `compute_number_provenance` builds the `hermes.number_provenance` payload.
- `backend/app/modules/agents/hermes/supervisor.py::HermesSupervisor._handle_tool` appends to
  `turn_evidence_ledger` under `evidence_lock`; `HermesSupervisor.turn` resets it and returns it as
  `response["evidence_ledger"]`.
- `backend/app/modules/agents/hermes/calc_run_tool.py::dispatch_calc_run_tool` takes a single `code` argument and
  returns `{"text": ...}` with the printed output.
- `backend/app/modules/agents/hermes/supervisor.py::run_governed_inference` is the per-step loop for relayed model
  calls on all routes; it already re-prompts a step once on local routes when the reply has neither a tool call nor
  `Answer:` (`missing_final_answer`, `CONTINUATION_REQUEST`) and reports guard events through `on_guard`.
- `backend/app/modules/ai/thread_service.py::_submit_hermes_interaction` computes and logs the spec 363 annotation.

## Scope

In scope:
1. **Given numbers.** The numbers in the turn's assembled prompt (question and context blocks) are evidence with
   source `prompt`.
2. **Script constants.** For each `jarvis_python` call, numeric literals in `code` that match neither a given number
   nor a non-calculation tool result are recorded as the model's own constants. Ignore integers with absolute value up
   to 10, powers of ten, and the unit factors 60, 24, 3600, 1000 and 1e-3/1e-6 as written forms of powers of ten.
   Calculation outputs stay evidence, but an answer number that traces only to a calculation which used own constants
   is reported with those constants.
3. **Pre-answer check.** In `run_governed_inference`, when a step's reply is a final answer (no tool call) on a full
   turn, run the check against the turn's ledger through a callback supplied by `HermesSupervisor`. Triggers:
   - answer numbers that are unverified (spec 363 rules, with items 1–2), or trace only to own constants;
   - a "data missing / not available / not found" conclusion (English and Italian phrase list) when every call of the
     relevant read tool in the turn was refused or failed.
   On a trigger, re-prompt once with a short fixed request plus the list (at most 10 numbers, each with its raw text,
   and the refused calls with their error codes). Tools stay offered so the model can retry a call. The second reply
   is final whatever it contains. Guard event `number_repair` through `on_guard`.
4. **Annotation.** The spec 363 annotation runs on the delivered answer with items 1–2, and its payload records
   whether a repair pass ran (`repair_pass: true/false`) and the numbers it listed.
5. **Paired comparison.** Public `bench_cases_v1`, k3, Q2_K_XL, treatment on the merged head; control is the latest
   completed treatment of spec 427 (or 426 if 427 was reverted), same task digest and route. Report per task and area:
   content score, untraced numbers, refused-then-missing conclusions, repair passes fired, mean input tokens, wall time.
   Import the treatment run into the failure register (spec 425).

Out of scope (binding non-goals):
- Rewriting, removing or censoring numbers in the answer; the check only asks the model.
- Any model-based judgement of numbers; tolerance changes beyond spec 363's.
- Light turns (no tools offered), schema migrations, UI changes beyond the existing annotation payload.
- Instruction compression (directive part B item 3).

## Files likely touched

- `backend/app/modules/agents/hermes/provenance.py`
- `backend/app/modules/agents/hermes/supervisor.py`
- `backend/app/modules/ai/thread_service.py`
- `backend/tests/test_pre_answer_number_check_428.py` (new); update spec 363 tests where given numbers change a status.

## Design constraints

- Deterministic and offline: phrase lists and exclusions are constants in code, tested.
- At most one repair pass per turn; it must fit the spec 368 local step budget (the repair message under about 200
  tokens plus the listed items).
- A failure of the check never loses the answer: on any exception the draft is delivered unchanged and a warning logged.
- No secrets or filesystem paths in the repair message or the payload (spec 363 bounds apply).

## Acceptance criteria

1. A draft whose numbers all come from tool results or the prompt is delivered with no repair pass.
2. A draft with an untraced number, or one that traces only to a calculation that used an own constant, gets exactly
   one repair pass listing it; the second reply is delivered.
3. A "data missing" draft after only refused or failed calls of the read tool gets one repair pass listing those
   calls; after a succeeded call of that tool it does not.
4. Light turns and turns without tools never get a repair pass.
5. The annotation payload carries `repair_pass` and the listed items; existing thread responses are unchanged when
   absent.
6. The paired comparison exists for the exact merged head; the check is kept only if the mean content score does not
   fall, untraced numbers and refused-then-missing conclusions do not rise, and mean wall time rises by at most 15%.
   Otherwise it is switched off by default and the result recorded in the register.

## Required tests

- Focused offline tests for criteria 1–5 with a fake runner; spec 363, 368 and 374 tests pass; Ruff on changed files.

## Definition of done

Focused tests and lint pass, exact-head CI green, one severe diff review, and the paired comparison with its register
import reviewed by the coordinator. No UI change.

Editable tool settings: no external solver or tool path is added or changed.
