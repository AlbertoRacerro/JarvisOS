# 425 — BENCH-FAILURE-REGISTER-1

Status: in_review
Depends on: 418, 422

## Goal

Every agent benchmark run records each failed repetition in one durable control-area register as it progresses. The coordinator can review the entries, and the maintainer can read a bounded, read-only register in Jarvis's Runtime screen. Replaying or resuming a run does not duplicate entries or overwrite reviewed decisions.

## Why

A run's aggregate score hides the exact wrong answer a later repair must fix. The reviewed earlier failures are already seeded in the control area; this slice keeps that register current automatically and makes it visible before changing the tool path. It reuses the benchmark's saved repetitions and failure classifier rather than building another scoring system.

## Code facts checked at `f3ceac29`

- `scripts/benchmarks/agent_eval/runner.py::run_eval` writes an atomic `results.json` after each repetition and supports resuming an incomplete run.
- `scripts/benchmarks/agent_eval/runner.py::rep_passed` reads the saved pass verdict.
- `scripts/benchmarks/agent_eval/new_functions_report.py::classify_repetition_failure` gives a provisional deterministic class for a failed repetition; it imports `runner.py`, so callers in the runner must avoid a top-level circular import.
- `backend/app/modules/coding/relay_monitor.py::control_root` resolves the control area.
- `backend/app/modules/coding/runtime_routes.py::control_room` projects control data for the Runtime screen, and `frontend/src/pages/CodingWorkbench.tsx::RuntimeSurface` renders that screen.

## Scope

In scope:
- Keep the seeded `bench-failure-register-v1` JSON file at `<control_root>/bench-failure-register.json` as the single register. A row contains a stable id, failure class, task and arm, bounded example, probable cause, proposed fix, verification case or variant, status (`open`, `fixed_verified`, `wont_fix` with reason), source, and review state. Existing reviewed rows remain valid.
- The normal `agent_eval run` command appends each failed repetition after its result is durably written. Include the run label, task-file digest and repetition number in the row identity. A resume or explicit re-import only adds absent rows. Failures in register writing are visible and leave the benchmark result intact for replay; they are not silently ignored.
- New automatic rows are marked `open` and `pending_review`. The class is provisional; cause, fix and verification case are pending review. Automated ingestion never closes a row, changes a reviewed row, or treats a later passing repetition as proof of repair. A coordinator review can edit those fields in the control file.
- Provide an offline import command for completed `results.json` files, including runs made before this slice. It uses the same idempotent ingestion as the normal run command. Use it for the 418/421/424 results when available.
- A bounded, read-only Runtime panel shows the class, task, arm, example, proposed fix, verification case, status and review state. It shows an explicit unavailable/invalid state for malformed or unreadable data. It does not expose host paths, raw answer bodies, prompts, tool traces, or private case content.

Out of scope:
- The full benchmark case and grading view of directive B8; later work can put the same register beside that view.
- Automatic grading of probable cause or automatic closure of a repair.
- New scoring, a database migration, notifications, or changes to the benchmark task sets.

## Files likely touched

- `scripts/benchmarks/agent_eval/runner.py`
- `scripts/benchmarks/agent_eval/new_functions_report.py` or a small sibling register module
- `scripts/benchmarks/agent_eval/module.toml`
- `backend/app/modules/coding/runtime_routes.py`
- `frontend/src/pages/CodingWorkbench.tsx` and its API types
- Focused backend and frontend tests for the ingestion and read-only view

## Design constraints

- The control register is runtime data outside this public repository. No real benchmark answers or project details enter fixtures, code, docs or commits. Tests use synthetic public rows and isolated temporary control roots.
- Bound stored examples and UI output. Derive examples from the saved final answer only after stripping control characters; do not copy tool traces or prompts. The full saved results remain the source for coordinator review.
- Parse and validate the register before updating; write atomically. Do not replace malformed existing data with an empty register. Make an import idempotent across retries and preserve manually reviewed fields.
- Use the existing classifier only as a provisional diagnosis. If it lacks trace or task context, mark that limitation explicitly rather than claiming a certain cause. A failure's `status` cannot become `fixed_verified` until a fresh variant has been reviewed and recorded by the coordinator.
- The view reads only the canonical control file, within its byte and row limits; reject an escaping symlink. No arbitrary path is accepted from a browser or model.

## Acceptance criteria

1. A two-repetition run with one failure appends one pending-review row with stable source identity; resuming and importing the same results leaves one row and preserves a coordinator's edits.
2. A new distinct failure in the same task adds a second row. Passing repetitions do not delete or close either.
3. An unreadable or malformed register is reported without data loss; a saved `results.json` can be imported after repair.
4. The seeded 418 rows remain readable and unchanged when a new run is ingested.
5. From a clean browser profile at `/`, visible controls reach the Runtime failure panel; the panel presents a synthetic registered failure and its review status without raw answers or host paths.

## Required tests

- Offline focused tests for first ingestion, repeat/resume/import idempotence, preservation of reviewed rows, malformed file and symlink refusal, bounded example and view projection.
- Frontend focused tests and an AI browser walk covering the changed Runtime surface.

## Definition of done

Focused tests and lint pass, exact-head CI green, one severe diff review, browser walk evidence, and a real control-area import of the existing completed public benchmark results reviewed by the coordinator. The register file remains outside Git.
