# 499 — Deterministic back-of-envelope x10 check, verified reference table & answer-checker qualification (`ANSWER-VERIFICATION-QUALIFICATION-1`)

Status: ready
Depends on: none
Per il maintainer: verifica automaticamente stima vs calcolo (soglia 10×), confronta i valori fisici di riferimento e qualifica i verificatori con errori noti.

## Goal

After this slice, two early quality commitments from `L20261220140818-0d59` item 2 (`req-08a81e4d`) and `L20261220143659-51f9` item 2 (`req-c15f15a8`) are delivered and proven deterministically:
1. **Back-of-envelope vs real calculation x10 deterministic check (`req-08a81e4d`):** extend `backend/app/modules/agents/hermes/verification.py::verify_answer` with a deterministic parser/checker that detects paired order-of-magnitude / back-of-envelope estimates and calculated/final results for the same quantity (in compatible units, using `unit_registry()`) and emits an event-safe `estimate_vs_calc` warning whenever their ratio is `>= 10` or `<= 0.1`.
2. **Verified reference values table (`req-08a81e4d`):** add a small, source-attributed table of standard textbook physical reference values (e.g., freshwater density, seawater density, water dynamic viscosity at 20 °C, standard atmospheric pressure, standard gravity, water specific heat capacity, air density at 20 °C — generic engineering constants only, zero private project data) that `verify_answer` compares explicitly labelled answer quantities against, emitting an event-safe `reference_value` warning when an answer disagrees by `>= 10×` (or outside the physical reference range).
3. **Seeded-error qualification of every answer checker (`req-c15f15a8`):** add a deterministic qualification harness (`backend/app/modules/agents/hermes/checker_qualification.py` + CLI/bench entrypoint) that seeds known errors into clean baseline answers for every checker (`unit`, `physical_bounds`, `magnitude`, `estimate_vs_calc`, `reference_value`, and `links`), computes per-checker catch rate (recall on seeded errors) and false-positive rate (on clean controls), and marks any checker below its target catch rate as `untrusted` so grading refuses to rely on it.

## Why

Directives `L20261220140818-0d59` item 2 (`req-08a81e4d`) and `L20261220143659-51f9` item 2 (`req-c15f15a8`) place both items early, before alpha physics and bench grading, so design answers catch gross order-of-magnitude errors deterministically and grading never trusts an uncalibrated checker.

## Removes or replaces

Extends existing `backend/app/modules/agents/hermes/verification.py` (already wired into `backend/app/modules/ai/thread_service.py::submit_interaction` on every completed Hermes turn). Adds a focused qualification module and offline test suite. No new route, UI screen, database migration, or dependency is added.

## What you will see

Nessuna modifica visiva all'interfaccia: ogni risposta dell'assistente viene verificata automaticamente anche sul confronto stima-vs-calcolo (soglia 10×) e sui valori fisici di riferimento, e ogni verificatore è qualificato con errori noti iniettati prima di essere ritenuto affidabile nelle valutazioni.

## Code facts checked at `9877ce29`

- `backend/app/modules/agents/hermes/verification.py::verify_answer` (lines 20–98) runs bounded offline checks (`unit`, `physical_bounds`, `magnitude` against same-turn tool outputs) and returns `{"status": ..., "warning_count": ..., "checks": [...]}` with event-safe summaries (`<= 200` chars, no answer fragments or slashes).
- `backend/app/modules/ai/thread_service.py` (lines 587–597) calls `verify_answer(final_text, getattr(worker, "turn_tool_outputs", []))` on every completed Hermes turn and persists the summary on `hermes.verification_pass` events.
- `backend/tests/test_hermes_calibrated_verification_366.py` tests `verify_answer` and its event projection into `ai_thread_interactions`.
- `scripts/benchmarks/agent_eval/standard.py` and `runner.py` run deterministic answer checks during bench grading without a seeded-error catch-rate qualification gate today.

## Capability map entries touched

- `backend/app/modules/agents` (`hermes/verification.py` — existing wired backend capability via `thread_service.py`, plus new `hermes/checker_qualification.py`).

## Scope

In scope:
1. **Back-of-envelope vs calculation x10 check (`verification.py`):**
   - Detect explicit back-of-envelope / order-of-magnitude estimate vs calculated / real value pairs in an answer (English and Italian markers: e.g. `estimate` / `back-of-envelope` / `order of magnitude` / `stima` paired with `calculated` / `real calculation` / `computed` / `calcolo` / `risultato`).
   - Convert compatible units via `unit_registry()` and emit `kind="estimate_vs_calc"` warning when `ratio >= 10` or `ratio <= 0.1`.
   - Zero false positives on clean answers with agreeing estimates (`< 10×`), single numbers without an estimate pair, or incompatible units.
2. **Verified reference values table (`verification.py`):**
   - Small, typed table (`VERIFIED_REFERENCE_VALUES`) of generic textbook physical constants with explicit `value`, `unit`, `tolerance_factor` (default `10.0` or tighter physical bound where appropriate), `aliases`, and `source` citation (e.g., NIST / ISO / Perry's).
   - Compare explicitly labelled quantities in the answer against matching reference entries and emit `kind="reference_value"` warning on violation.
   - Add a lightweight deterministic `links` check (e.g., malformed URL or broken markdown link target syntax) so all four named checker categories (`units`, `links`, `estimates`, `x10`) are covered and qualified.
3. **Checker qualification harness (`backend/app/modules/agents/hermes/checker_qualification.py`):**
   - Seeded-error corpus covering every checker (`unit`, `physical_bounds`, `magnitude`, `estimate_vs_calc`, `reference_value`, `links`) with both seeded-error cases and clean control cases.
   - `qualify_checkers(min_catch_rate=0.9, max_false_positive_rate=0.05)` returning per-checker `catch_rate`, `false_positive_rate`, `caught`, `total_seeded`, `false_positives`, `total_clean`, and `trusted: bool`.
   - Grading helper `trusted_checker_kinds(report)` that excludes any checker with `trusted=False` (refusing to trust below-target checkers).
4. **Tests (`backend/tests/test_answer_verification_qualification_499.py`):**
   - Unit tests for `estimate_vs_calc` (unit conversion, English & Italian labels, `< 10×` pass, `>= 10×` flag, event-safe summary).
   - Unit tests for `reference_value` (clean textbook values pass, 10× wrong water density / gravity / atmospheric pressure flagged, source field present on every reference entry).
   - Qualification tests verifying: (a) all built-in checkers pass qualification (`trusted=True`, catch rate `>= 0.9`, false-positive rate `<= 0.05`), and (b) a deliberately weakened/broken checker fails qualification (`trusted=False`) and is excluded from `trusted_checker_kinds`.

Out of scope (binding non-goals):
- No prompt changes or LLM calls (purely deterministic checks, as required by `req-08a81e4d`).
- No UI changes, new API routes, or database migrations.
- No private project numbers or domain-specific design constants in the reference table.

## Files likely touched

- `backend/app/modules/agents/hermes/verification.py`
- `backend/app/modules/agents/hermes/checker_qualification.py` (new)
- `backend/tests/test_answer_verification_qualification_499.py` (new)
- `backend/tests/test_hermes_calibrated_verification_366.py` (keep passing; no weakening)
- `docs/MODULES.md` (regenerated via `scripts/gen_modules.py`)

## Design constraints

- **Risk: Medium** (pure deterministic verification logic + offline qualification harness; no egress, auth, schema, or supervisor changes).
- **Event safety:** warning summaries remain generic (`<= 200` chars, no raw answer fragments or `/` paths, preserving `test_hermes_calibrated_verification_366.py`).
- **Offline only:** zero network calls, zero paid providers.

## Acceptance criteria

1. `verify_answer` flags `>= 10×` / `<= 0.1×` discrepancies between paired back-of-envelope estimates and calculated values (with unit conversion) under `kind="estimate_vs_calc"`, and passes agreeing pairs without warnings.
2. `VERIFIED_REFERENCE_VALUES` carries source-attributed generic physical constants and `verify_answer` flags `>= 10×` mismatches on explicitly labelled quantities under `kind="reference_value"`.
3. `qualify_checkers()` seeds known errors for `unit`, `physical_bounds`, `magnitude`, `estimate_vs_calc`, `reference_value`, and `links`, reports per-checker catch rate and false-positive rate, marks every built-in checker `trusted=True` at target, and marks a deliberately degraded checker `trusted=False`.
4. Existing `test_hermes_calibrated_verification_366.py`, new `test_answer_verification_qualification_499.py`, `ruff`, `mypy` ratchet, and CI gate scripts pass cleanly.

## Definition of done

All acceptance criteria and tests pass, CI is green on the exact head, coordinator severe review returns GO, `docs/specs/STATUS.md` is updated (`ready` -> `in_review` -> `merged`), and `req-08a81e4d` and `req-c15f15a8` are closed with proof in the commitment register.
